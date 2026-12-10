"""
时间窗口检测器 - 纯内存实现
用于在时间窗口内统计检测结果，避免单次误报

支持的抑制模式：
1. simple: 简单时间抑制（X秒内只触发1次）
2. window: 时间窗口检测（窗口内检测比例/连续次数达到阈值）
"""
import math
import threading
import time
from collections import deque
from typing import Dict, Tuple, Optional

from app import logger


class _IncrementalWindowState:
    """O(1)-amortized sliding window tracker for monotonic timestamp streams."""

    __slots__ = (
        'window_size',
        'entries',
        'runs',
        'seq',
        'last_ts',
        'last_query_ts',
        'total_count',
        'detection_count',
        'max_consecutive',
        'valid',
    )

    def __init__(self, window_size: float = 0.0):
        self.window_size = float(window_size)
        self.entries: deque = deque()  # (ts, detected, seq)
        self.runs: deque = deque()  # [start_seq, end_seq]
        self.seq = 0
        self.last_ts = float('-inf')
        self.last_query_ts = float('-inf')
        self.total_count = 0
        self.detection_count = 0
        self.max_consecutive = 0
        self.valid = True

    def invalidate(self):
        self.valid = False
        self.entries.clear()
        self.runs.clear()
        self.total_count = 0
        self.detection_count = 0
        self.max_consecutive = 0

    def _pop_oldest(self):
        _, old_det, old_seq = self.entries.popleft()
        self.total_count -= 1
        if old_det:
            self.detection_count -= 1
            if self.runs and self.runs[0][0] == old_seq:
                old_len = self.runs[0][1] - self.runs[0][0] + 1
                if self.runs[0][0] == self.runs[0][1]:
                    self.runs.popleft()
                else:
                    self.runs[0][0] += 1
                if self.max_consecutive == old_len:
                    self.max_consecutive = -1

    def append(self, ts: float, detected: bool, evicted_count: int = 0):
        if not self.valid:
            return
        if ts < self.last_ts:
            self.invalidate()
            return
        while evicted_count > 0 and self.entries:
            self._pop_oldest()
            evicted_count -= 1
        seq = self.seq
        self.seq = seq + 1
        self.last_ts = ts
        self.entries.append((ts, detected, seq))
        self.total_count += 1
        if detected:
            self.detection_count += 1
            if self.runs and self.runs[-1][1] == seq - 1:
                self.runs[-1][1] = seq
                run_len = self.runs[-1][1] - self.runs[-1][0] + 1
            else:
                self.runs.append([seq, seq])
                run_len = 1
            if self.max_consecutive >= 0 and run_len > self.max_consecutive:
                self.max_consecutive = run_len

    def query(self, current_time: float, window_size: float) -> Optional[dict]:
        if not self.valid or window_size != self.window_size:
            return None
        if current_time < self.last_query_ts or current_time < self.last_ts:
            return None
        self.last_query_ts = current_time
        window_start = current_time - window_size
        while self.entries and self.entries[0][0] < window_start:
            self._pop_oldest()
        if self.total_count == 0:
            return None
        if self.max_consecutive < 0:
            self.max_consecutive = max(
                (r[1] - r[0] + 1 for r in self.runs),
                default=0,
            )
        return {
            'total_count': self.total_count,
            'detection_count': self.detection_count,
            'detection_ratio': self.detection_count / self.total_count,
            'max_consecutive': self.max_consecutive,
            'window_start': window_start,
            'window_end': current_time,
            'window_size': window_size,
        }


class WindowDetector:
    """纯内存时间窗口检测器"""

    SUPPRESSION_LOG_INTERVAL_SECONDS = 10.0

    def __init__(self):
        self._lock = threading.RLock()
        # 检测记录缓冲区: {(source_id, node_id): deque([(timestamp, has_detection, image_path), ...])}
        self.buffers: Dict[Tuple[int, str], deque] = {}
        self._inc_states: Dict[Tuple[int, str], _IncrementalWindowState] = {}

        # 触发条件配置: {(source_id, node_id): trigger_config_dict}
        self.configs: Dict[Tuple[int, str], dict] = {}

        # 告警抑制配置: {(source_id, node_id): suppression_config_dict}
        self.suppression_configs: Dict[Tuple[int, str], dict] = {}

        # 最后触发时间（用于抑制）: {(source_id, node_id): last_trigger_time}
        self.last_trigger_times: Dict[Tuple[int, str], float] = {}
        self.last_suppression_log_times: Dict[Tuple[int, str], float] = {}

        # 统计缓存（避免重复计算）: {(source_id, node_id): (cache_time, stats)}
        self.stats_cache: Dict[Tuple[int, str], Tuple[float, dict]] = {}
        self.cache_ttl = 0.5  # 缓存有效期0.5秒

        # 清理任务
        self.cleanup_interval = 60  # 60秒清理一次
        self.last_cleanup = time.time()

        # 内存限制
        self.max_records_per_buffer = 3000  # 每个缓冲区最多3000条记录

    def load_trigger_condition(self, source_id: int, node_id: str, trigger_config: dict):
        """
        加载触发条件配置（窗口检测）

        Args:
            source_id: 视频源ID
            node_id: 节点ID（Alert 节点）
            trigger_config: 触发条件配置，包含:
                - enable: 是否启用窗口检测
                - window_size: 时间窗口大小（秒）
                - mode: 检测模式 ('ratio', 'consecutive', 'count')
                - threshold: 检测阈值
        """
        key = (source_id, node_id)

        if not trigger_config or not trigger_config.get('enable', False):
            # 未启用窗口检测，使用默认通过配置
            normalized_config = {
                'enable': False,
                'type': 'trigger_condition',
                'mode': 'ratio',
                'window_size': 30,
                'threshold': 0.3,
            }
            log_message = (
                f"[WindowDetector] 节点 {node_id} "
                f"未启用窗口检测，默认通过所有检测"
            )
        else:
            normalized_config = {
                'enable': True,
                'type': 'trigger_condition',
                'mode': trigger_config.get('mode', 'ratio'),
                'window_size': trigger_config.get('window_size', 30),
                'threshold': trigger_config.get('threshold', 0.3),
            }
            log_message = (
                f"[WindowDetector] 加载触发条件配置 Source={source_id}, "
                f"Node={node_id}: {normalized_config}"
            )

        with self._lock:
            if self.configs.get(key) == normalized_config:
                return
            self.configs[key] = normalized_config
            self._inc_states.pop(key, None)
            self.stats_cache.pop(key, None)
        logger.info(log_message)

    def load_suppression(self, source_id: int, node_id: str, suppression_config: dict):
        """
        加载告警抑制配置（触发后冷却期）

        Args:
            source_id: 视频源ID
            node_id: 节点ID（Alert 节点）
            suppression_config: 抑制配置，包含:
                - enable: 是否启用抑制
                - seconds: 抑制时长（秒）
        """
        key = (source_id, node_id)

        if not suppression_config or not suppression_config.get('enable', False):
            # 未启用抑制，删除抑制配置
            if key in self.suppression_configs:
                del self.suppression_configs[key]
                self.last_suppression_log_times.pop(key, None)
                logger.info(f"[WindowDetector] 节点 {node_id} 禁用告警抑制")
        else:
            normalized_config = {
                'enable': True,
                'seconds': suppression_config.get('seconds', 60),
            }
            if self.suppression_configs.get(key) == normalized_config:
                return
            self.suppression_configs[key] = normalized_config
            self.last_suppression_log_times.pop(key, None)
            logger.info(
                f"[WindowDetector] 加载告警抑制配置 Source={source_id}, "
                f"Node={node_id}: {normalized_config}"
            )

    def add_record(self, source_id: int, node_id: str, timestamp: float, has_detection: bool, image_path: str = None):
        """
        添加检测记录（轻量级操作）

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            timestamp: 帧时间戳
            has_detection: 是否检测到目标
            image_path: 检测图片路径（仅在检测到目标时提供）
        """
        key = (source_id, node_id)

        with self._lock:
            # 初始化缓冲区
            buf = self.buffers.get(key)
            if buf is None:
                buf = deque(maxlen=self.max_records_per_buffer)
                self.buffers[key] = buf

            was_full = buf.maxlen is not None and len(buf) >= buf.maxlen
            # 添加记录（包含图片路径）
            record = (timestamp, bool(has_detection), image_path)
            buf.append(record)

            inc = self._inc_states.get(key)
            if inc is not None:
                evicted = 1 if (was_full and len(inc.entries) >= buf.maxlen) else 0
                inc.append(timestamp, bool(has_detection), evicted_count=evicted)

            # 清除该节点的缓存
            self.stats_cache.pop(key, None)

            # 定期清理
            self._periodic_cleanup()

    def check_condition(self, source_id: int, node_id: str, current_time: float) -> Tuple[bool, Optional[dict]]:
        """
        检查是否满足触发条件（窗口检测）

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            current_time: 当前时间戳

        Returns:
            (是否通过, 窗口统计信息)
        """
        key = (source_id, node_id)

        # 未配置时，默认通过（不进行窗口检测）
        if key not in self.configs:
            logger.warning(f"[WindowDetector] 节点 {node_id} 未配置触发条件，默认通过")
            return True, None

        config = self.configs[key]

        # 未启用窗口检测，直接返回True
        if not config.get('enable', False):
            return True, None

        # 获取窗口统计
        stats = self._get_window_stats(key, current_time, config)

        # 根据模式判断
        mode = config['mode']
        threshold = config['threshold']

        if mode == 'count':
            passed = stats['detection_count'] >= threshold
        elif mode == 'ratio':
            passed = stats['detection_ratio'] >= threshold
        elif mode == 'consecutive':
            passed = stats['max_consecutive'] >= threshold
        else:
            logger.warning(f"[WindowDetector] 未知的窗口模式: {mode}，默认不通过")
            passed = False

        return passed, stats

    def check_suppression(self, source_id: int, node_id: str, current_time: float) -> Tuple[bool, Optional[dict]]:
        """
        检查是否在抑制期内（触发后冷却期）

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            current_time: 当前时间戳

        Returns:
            (是否不在抑制期, 抑制状态信息)
        """
        key = (source_id, node_id)

        # 未配置抑制，默认不抑制
        if key not in self.suppression_configs:
            return True, None

        suppression = self.suppression_configs[key]

        # 未启用抑制，直接通过
        if not suppression.get('enable', False):
            return True, None

        # 检查是否在抑制期内（对 NTP 时钟回拨免疫：仅 0 <= elapsed < cooldown 时抑制）
        last_trigger = self.last_trigger_times.get(key, 0)
        cooldown_seconds = suppression['seconds']
        time_since_trigger = current_time - last_trigger

        if 0.0 <= time_since_trigger < cooldown_seconds:
            # 在抑制期内
            last_log_time = self.last_suppression_log_times.get(key, float('-inf'))
            if current_time - last_log_time >= self.SUPPRESSION_LOG_INTERVAL_SECONDS:
                self.last_suppression_log_times[key] = current_time
                logger.info(
                    f"[WindowDetector] 告警抑制中 Source={source_id}, Node={node_id}, "
                    f"已过{time_since_trigger:.2f}秒，"
                    f"还需{cooldown_seconds - time_since_trigger:.2f}秒"
                )
            return False, {
                'suppressed': True,
                'cooldown_remaining': cooldown_seconds - time_since_trigger,
                'last_trigger_time': last_trigger
            }

        # 不在抑制期内，通过
        return True, None

    def record_trigger(self, source_id: int, node_id: str, trigger_time: float):
        """
        记录告警触发时间（用于抑制计算）

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            trigger_time: 触发时间戳
        """
        key = (source_id, node_id)
        self.last_trigger_times[key] = trigger_time
        self.last_suppression_log_times.pop(key, None)

        # 获取抑制配置用于日志
        if key in self.suppression_configs:
            cooldown = self.suppression_configs[key]['seconds']
            logger.info(f"[WindowDetector] 记录告警触发 Source={source_id}, Node={node_id}，开始{cooldown}秒抑制期")
        else:
            logger.info(f"[WindowDetector] 记录告警触发 Source={source_id}, Node={node_id}，未配置抑制")

    def _get_window_stats(self, key: Tuple[int, str], current_time: float, config: dict) -> dict:
        """获取窗口统计（带缓存，支持时钟回拨安全检查）"""
        with self._lock:
            if key in self.stats_cache:
                cache_time, cached_stats = self.stats_cache[key]
                elapsed = current_time - cache_time
                if 0.0 <= elapsed < self.cache_ttl:
                    return cached_stats

            stats = self._calculate_stats(key, current_time, config)
            self.stats_cache[key] = (current_time, stats)
            return stats

    def _rebuild_incremental_state(self, key: Tuple[int, str], current_time: float, window_size: float) -> _IncrementalWindowState:
        records = self.buffers.get(key)
        state = _IncrementalWindowState(window_size)
        if not records:
            state.last_query_ts = current_time
            return state
        window_start = current_time - window_size
        prev_ts = float('-inf')
        for ts, detected, _ in records:
            if ts < prev_ts:
                state.invalidate()
                return state
            prev_ts = ts
            if ts > current_time:
                state.invalidate()
                return state
            if ts >= window_start:
                state.append(ts, bool(detected))
            else:
                state.last_ts = ts
        state.last_query_ts = current_time
        return state

    def _calculate_stats(self, key: Tuple[int, str], current_time: float, config: dict) -> dict:
        """计算窗口统计（单调流 O(1) 均摊，乱序/回溯查询自动回退全量精确扫描）"""
        records = self.buffers.get(key)
        if not records:
            return self._empty_stats()

        window_size = float(config['window_size'])
        if not math.isfinite(window_size) or window_size <= 0:
            return self._empty_stats()

        inc = self._inc_states.get(key)
        if inc is not None and inc.valid and inc.window_size == window_size:
            fast = inc.query(current_time, window_size)
            if fast is not None:
                return fast
            if inc.total_count == 0 and current_time >= inc.last_ts and current_time >= inc.last_query_ts:
                return self._empty_stats()

        # First query or window_size changed: try seeding incremental state for subsequent O(1) calls.
        if inc is None or inc.window_size != window_size:
            rebuilt = self._rebuild_incremental_state(key, current_time, window_size)
            if rebuilt.valid:
                self._inc_states[key] = rebuilt
                if rebuilt.total_count == 0:
                    return self._empty_stats()
                if rebuilt.max_consecutive < 0:
                    rebuilt.max_consecutive = max((r[1] - r[0] + 1 for r in rebuilt.runs), default=0)
                return {
                    'total_count': rebuilt.total_count,
                    'detection_count': rebuilt.detection_count,
                    'detection_ratio': rebuilt.detection_count / rebuilt.total_count,
                    'max_consecutive': rebuilt.max_consecutive,
                    'window_start': current_time - window_size,
                    'window_end': current_time,
                    'window_size': window_size,
                }

        # Exact single-pass fallback for out-of-order timestamps or historical queries.
        window_start = current_time - window_size
        total_count = 0
        detection_count = 0
        max_consecutive = 0
        current_consecutive = 0

        for ts, detected, _ in records:
            if window_start <= ts <= current_time:
                total_count += 1
                if detected:
                    detection_count += 1
                    current_consecutive += 1
                    if current_consecutive > max_consecutive:
                        max_consecutive = current_consecutive
                else:
                    current_consecutive = 0

        if total_count == 0:
            return self._empty_stats()

        return {
            'total_count': total_count,
            'detection_count': detection_count,
            'detection_ratio': detection_count / total_count,
            'max_consecutive': max_consecutive,
            'window_start': window_start,
            'window_end': current_time,
            'window_size': window_size,
        }
    
    def _calc_max_consecutive(self, records: list) -> int:
        """计算最大连续检测次数"""
        max_count = 0
        current_count = 0
        
        for _, detected, _ in records:
            if detected:
                current_count += 1
                max_count = max(max_count, current_count)
            else:
                current_count = 0
        
        return max_count
    
    def _periodic_cleanup(self):
        """定期清理过期数据"""
        current_time = time.time()
        if current_time - self.last_cleanup < self.cleanup_interval:
            return
        
        # 清理过期的统计缓存
        expired_keys = [
            key for key, (cache_time, _) in self.stats_cache.items()
            if current_time - cache_time > 60  # 缓存超过60秒清理
        ]
        for key in expired_keys:
            del self.stats_cache[key]
        
        if expired_keys:
            logger.debug(f"[WindowDetector] 清理了 {len(expired_keys)} 个过期统计缓存")
        
        self.last_cleanup = current_time
    
    def get_stats(self, source_id: int, node_id: str, current_time: Optional[float] = None) -> dict:
        """
        获取当前窗口统计（用于监控面板）

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            current_time: 当前时间戳，None则使用当前时间

        Returns:
            窗口统计信息
        """
        if current_time is None:
            current_time = time.time()

        key = (source_id, node_id)

        # 未配置时返回空统计
        if key not in self.configs:
            return self._empty_stats()

        config = self.configs[key]
        stats = self._get_window_stats(key, current_time, config)

        # 返回新副本，避免原地修改 stats_cache 中的缓存对象
        result = dict(stats)
        result['config'] = config
        return result

    def clear_buffer(self, source_id: int, node_id: str):
        """清空指定的缓冲区"""
        key = (source_id, node_id)
        with self._lock:
            if key in self.buffers:
                self.buffers[key].clear()
                logger.info(f"[WindowDetector] 清空缓冲区 Source={source_id}, Node={node_id}")
            self._inc_states.pop(key, None)
            if key in self.stats_cache:
                del self.stats_cache[key]
            if key in self.configs:
                del self.configs[key]
            if key in self.suppression_configs:
                del self.suppression_configs[key]
                logger.info(f"[WindowDetector] 清空抑制配置 Source={source_id}, Node={node_id}")
            if key in self.last_trigger_times:
                del self.last_trigger_times[key]
                logger.info(f"[WindowDetector] 清空触发时间记录 Source={source_id}, Node={node_id}")
            self.last_suppression_log_times.pop(key, None)
    
    def get_memory_usage(self) -> dict:
        """获取内存使用情况"""
        buffer_count = len(self.buffers)
        total_records = sum(len(buf) for buf in self.buffers.values())
        
        # 估算内存使用（每条记录约9字节）
        estimated_memory_bytes = total_records * 9
        estimated_memory_mb = estimated_memory_bytes / (1024 * 1024)
        
        return {
            'buffer_count': buffer_count,
            'total_records': total_records,
            'estimated_memory_mb': round(estimated_memory_mb, 2),
            'cache_count': len(self.stats_cache)
        }
    
    def get_window_records(self, source_id: int, node_id: str, current_time: float) -> list:
        """
        获取窗口内的所有检测记录

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            current_time: 当前时间戳

        Returns:
            窗口内的检测记录列表 [(timestamp, has_detection, image_path), ...]
        """
        key = (source_id, node_id)

        if key not in self.buffers:
            return []

        # 确保配置已加载
        if key not in self.configs:
            return []

        config = self.configs[key]
        window_size = config['window_size']
        window_start = current_time - window_size

        records = self.buffers[key]

        # 过滤窗口内的记录（包含上下界 [window_start, current_time]）
        window_records = [
            (ts, detected, img_path) for ts, detected, img_path in records
            if window_start <= ts <= current_time
        ]

        return window_records

    def get_detection_records(self, source_id: int, node_id: str, current_time: float) -> list:
        """
        获取窗口内检测到目标的记录（用于保存图片）

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            current_time: 当前时间戳

        Returns:
            检测到目标的记录列表 [(timestamp, has_detection, image_path), ...]
        """
        window_records = self.get_window_records(source_id, node_id, current_time)

        # 只返回检测到目标的记录
        detection_records = [
            (ts, detected, img_path) for ts, detected, img_path in window_records
            if detected
        ]

        return detection_records

    def update_last_image_path(self, source_id: int, node_id: str, image_path: str):
        """
        更新最后一条记录的图片路径

        用于在检测到目标后，更新该帧的图片路径

        Args:
            source_id: 视频源ID
            node_id: 节点ID
            image_path: 检测图片路径
        """
        key = (source_id, node_id)

        if key not in self.buffers or len(self.buffers[key]) == 0:
            return

        # 更新最后一条记录的图片路径
        buffer = self.buffers[key]
        timestamp, has_detection, _ = buffer[-1]
        buffer[-1] = (timestamp, has_detection, image_path)

        # 清除该节点的缓存
        if key in self.stats_cache:
            del self.stats_cache[key]

    def _empty_stats(self) -> dict:
        """返回空统计"""
        return {
            'total_count': 0,
            'detection_count': 0,
            'detection_ratio': 0.0,
            'max_consecutive': 0,
            'window_start': 0,
            'window_end': 0,
            'window_size': 0
        }


# 全局单例
_window_detector_instance = None


def get_window_detector() -> WindowDetector:
    """获取全局WindowDetector实例（单例模式）"""
    global _window_detector_instance
    if _window_detector_instance is None:
        _window_detector_instance = WindowDetector()
        logger.info("[WindowDetector] 初始化全局实例")
    return _window_detector_instance
