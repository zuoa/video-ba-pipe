"""
编排按需调试日志模块（文件存储，不入数据库）。

通过 api 与 worker 共享的 LOG_SAVE_PATH/workflow_debug/workflow_<id>/ 目录协调状态与日志：
- state.json: 原子写入的调试会话状态（recording / stopped）
- session.jsonl: 当前或最近一次调试会话的 JSON Lines 运行日志
- .lock: 跨进程状态变更锁

设计要点：
1. 零重启热切换：worker 以 0.5s 缓存周期检查 state.json mtime，无需修改 Workflow.config_version。
2. 零串扰隔离：使用 contextvars.ContextVar（并在 ThreadPoolExecutor 中 copy_context）隔离同进程多编排日志。
3. 零业务侵入：所有调试 I/O 异常均静默吸收，绝不影响正常推理、告警、录像与推送。
4. 边缘设备磁盘保护：默认 30 分钟自动到期 + 单会话 10MB 上限截断。
"""
from __future__ import annotations

import collections
import contextlib
import contextvars
import json
import logging
import os
import shutil
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None

from app.config import (
    WORKFLOW_DEBUG_DEFAULT_MAX_DURATION_SECONDS,
    WORKFLOW_DEBUG_DIR,
    WORKFLOW_DEBUG_MAX_BYTES,
    WORKFLOW_DEBUG_MAX_DURATION_LIMIT_SECONDS,
    WORKFLOW_DEBUG_STATE_POLL_INTERVAL_SECONDS,
)

STATE_FILENAME = 'state.json'
LOG_FILENAME = 'session.jsonl'
LOCK_FILENAME = '.lock'

VALID_LOG_LEVELS = ('DEBUG', 'INFO', 'WARNING', 'ERROR')

_DEBUG_WORKFLOW_ID: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    'workflow_debug_workflow_id', default=None
)
_DEBUG_NODE_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    'workflow_debug_node_id', default=None
)
_DEBUG_FRAME_TS: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    'workflow_debug_frame_ts', default=None
)

_WORKFLOW_LOCKS_GUARD = threading.Lock()
_WORKFLOW_LOCKS: Dict[int, threading.Lock] = {}
_HANDLER_INSTALL_LOCK = threading.Lock()
_INSTALLED_HANDLER: Optional['WorkflowDebugLoggingHandler'] = None


class DebugSessionActiveError(RuntimeError):
    """当前调试会话正在录制中，不允许清空日志。"""


def _format_local_iso(ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(time.time() if ts is None else float(ts)).astimezone()
    return dt.isoformat(timespec='milliseconds')


def _get_workflow_thread_lock(workflow_id: int) -> threading.Lock:
    wid = int(workflow_id)
    with _WORKFLOW_LOCKS_GUARD:
        lock = _WORKFLOW_LOCKS.get(wid)
        if lock is None:
            lock = threading.Lock()
            _WORKFLOW_LOCKS[wid] = lock
        return lock


def get_workflow_debug_dir(workflow_id: int) -> str:
    return os.path.join(WORKFLOW_DEBUG_DIR, f'workflow_{int(workflow_id)}')


def _state_path(workflow_id: int) -> str:
    return os.path.join(get_workflow_debug_dir(workflow_id), STATE_FILENAME)


def _log_path(workflow_id: int) -> str:
    return os.path.join(get_workflow_debug_dir(workflow_id), LOG_FILENAME)


def _lock_path(workflow_id: int) -> str:
    return os.path.join(get_workflow_debug_dir(workflow_id), LOCK_FILENAME)


@contextlib.contextmanager
def _workflow_state_lock(workflow_id: int, create_dir: bool = True) -> Iterator[None]:
    """同时获取进程内线程锁与跨进程文件锁。"""
    tlock = _get_workflow_thread_lock(workflow_id)
    with tlock:
        wdir = get_workflow_debug_dir(workflow_id)
        if create_dir:
            os.makedirs(wdir, exist_ok=True)
        elif not os.path.isdir(wdir):
            yield
            return

        lock_fp = None
        try:
            lock_fp = open(_lock_path(workflow_id), 'a+', encoding='utf-8')
            if fcntl is not None:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if lock_fp is not None:
                try:
                    if fcntl is not None:
                        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    lock_fp.close()
                except OSError:
                    pass


def _read_state_unlocked(workflow_id: int) -> Optional[Dict[str, Any]]:
    path = _state_path(workflow_id)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def _write_state_unlocked(workflow_id: int, state: Dict[str, Any]) -> None:
    wdir = get_workflow_debug_dir(workflow_id)
    os.makedirs(wdir, exist_ok=True)
    target = _state_path(workflow_id)
    tmp_path = f'{target}.tmp.{os.getpid()}.{threading.get_ident()}'
    payload = json.dumps(state, ensure_ascii=False, separators=(',', ':'))
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(payload)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, target)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _safe_file_size(path: str) -> int:
    try:
        return int(os.path.getsize(path))
    except OSError:
        return 0


def _idle_summary() -> Dict[str, Any]:
    return {
        'status': 'idle',
        'session_id': None,
        'started_at': None,
        'started_ts': None,
        'stopped_at': None,
        'stopped_ts': None,
        'stop_reason': None,
        'expires_at': None,
        'expires_ts': None,
        'max_duration_seconds': WORKFLOW_DEBUG_DEFAULT_MAX_DURATION_SECONDS,
        'max_bytes': WORKFLOW_DEBUG_MAX_BYTES,
        'duration_seconds': 0,
        'file_size': 0,
        'truncated': False,
        'has_logs': False,
        'started_by': None,
    }


def _state_to_summary(workflow_id: int, state: Optional[Dict[str, Any]], now: Optional[float] = None) -> Dict[str, Any]:
    if not state:
        return _idle_summary()

    now_ts = time.time() if now is None else float(now)
    status = state.get('status')
    if status not in ('recording', 'stopped'):
        return _idle_summary()

    started_ts = state.get('started_ts')
    stopped_ts = state.get('stopped_ts')
    if isinstance(started_ts, (int, float)):
        end_ts = stopped_ts if (status == 'stopped' and isinstance(stopped_ts, (int, float))) else now_ts
        duration_seconds = max(0, int(end_ts - float(started_ts)))
    else:
        duration_seconds = 0

    file_size = _safe_file_size(_log_path(workflow_id))
    return {
        'status': status,
        'session_id': state.get('session_id'),
        'started_at': state.get('started_at'),
        'started_ts': started_ts,
        'stopped_at': state.get('stopped_at'),
        'stopped_ts': stopped_ts,
        'stop_reason': state.get('stop_reason'),
        'expires_at': state.get('expires_at'),
        'expires_ts': state.get('expires_ts'),
        'max_duration_seconds': int(
            state.get('max_duration_seconds') or WORKFLOW_DEBUG_DEFAULT_MAX_DURATION_SECONDS
        ),
        'max_bytes': int(state.get('max_bytes') or WORKFLOW_DEBUG_MAX_BYTES),
        'duration_seconds': duration_seconds,
        'file_size': file_size,
        'truncated': bool(state.get('truncated')),
        'has_logs': file_size > 0,
        'started_by': state.get('started_by'),
    }


def _clamp_duration(max_duration_seconds: Optional[int]) -> int:
    if max_duration_seconds is None:
        return WORKFLOW_DEBUG_DEFAULT_MAX_DURATION_SECONDS
    try:
        val = int(max_duration_seconds)
    except (TypeError, ValueError):
        return WORKFLOW_DEBUG_DEFAULT_MAX_DURATION_SECONDS
    return max(60, min(WORKFLOW_DEBUG_MAX_DURATION_LIMIT_SECONDS, val))


def start_debug_session(
    workflow_id: int,
    started_by: Optional[str] = None,
    max_duration_seconds: Optional[int] = None,
    max_bytes: Optional[int] = None,
) -> Tuple[Dict[str, Any], bool]:
    """开启调试会话；若已在有效录制中则幂等返回 (summary, already_active=True)。"""
    wid = int(workflow_id)
    now = time.time()
    duration = _clamp_duration(max_duration_seconds)
    byte_cap = int(max_bytes) if (max_bytes is not None and int(max_bytes) > 0) else WORKFLOW_DEBUG_MAX_BYTES

    with _workflow_state_lock(wid, create_dir=True):
        existing = _read_state_unlocked(wid)
        if existing and existing.get('status') == 'recording':
            expires_ts = existing.get('expires_ts')
            if isinstance(expires_ts, (int, float)) and now < float(expires_ts):
                return _state_to_summary(wid, existing, now=now), True

        # 新会话开始前清理旧日志文件
        log_file = _log_path(wid)
        try:
            with open(log_file, 'w', encoding='utf-8'):
                pass
        except OSError:
            pass

        session_id = f"{datetime.fromtimestamp(now).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        expires_ts = now + duration
        state = {
            'workflow_id': wid,
            'session_id': session_id,
            'status': 'recording',
            'started_at': _format_local_iso(now),
            'started_ts': now,
            'stopped_at': None,
            'stopped_ts': None,
            'stop_reason': None,
            'expires_at': _format_local_iso(expires_ts),
            'expires_ts': expires_ts,
            'max_duration_seconds': duration,
            'max_bytes': byte_cap,
            'started_by': started_by,
            'truncated': False,
        }
        _write_state_unlocked(wid, state)
        summary = _state_to_summary(wid, state, now=now)

    _DEBUG_MANAGER.invalidate(wid)
    return summary, False


def stop_debug_session(
    workflow_id: int,
    reason: str = 'manual',
    expected_session_id: Optional[str] = None,
    truncated: Optional[bool] = None,
    _close_handle: bool = True,
) -> Dict[str, Any]:
    """停止调试会话并保留已录制的日志文件。"""
    wid = int(workflow_id)
    now = time.time()

    with _workflow_state_lock(wid, create_dir=False):
        state = _read_state_unlocked(wid)
        if not state:
            return _idle_summary()
        if state.get('status') != 'recording':
            return _state_to_summary(wid, state, now=now)
        if expected_session_id is not None and state.get('session_id') != expected_session_id:
            return _state_to_summary(wid, state, now=now)

        expires_ts = state.get('expires_ts')
        if reason == 'expired' and isinstance(expires_ts, (int, float)):
            stopped_ts = min(now, float(expires_ts))
        else:
            stopped_ts = now

        state['status'] = 'stopped'
        state['stopped_ts'] = stopped_ts
        state['stopped_at'] = _format_local_iso(stopped_ts)
        state['stop_reason'] = reason
        if truncated is not None:
            state['truncated'] = bool(truncated)
        _write_state_unlocked(wid, state)
        summary = _state_to_summary(wid, state, now=now)

    if _close_handle:
        _DEBUG_MANAGER.close_handle(wid)
    return summary


def get_workflow_debug_summary(workflow_id: int) -> Dict[str, Any]:
    """获取单个编排的轻量调试会话摘要，并在超时时惰性标记为 expired。"""
    wid = int(workflow_id)
    state = _read_state_unlocked(wid)
    if not state:
        return _idle_summary()

    now = time.time()
    if state.get('status') == 'recording':
        expires_ts = state.get('expires_ts')
        if isinstance(expires_ts, (int, float)) and now >= float(expires_ts):
            return stop_debug_session(
                wid,
                reason='expired',
                expected_session_id=state.get('session_id'),
            )
    return _state_to_summary(wid, state, now=now)


def get_workflow_debug_summaries(workflow_ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
    """批量获取多个编排的调试摘要（仅扫描一次目录，避免对未调试编排产生大量 stat）。"""
    ids = [int(wid) for wid in workflow_ids]
    result = {wid: _idle_summary() for wid in ids}
    if not ids or not os.path.isdir(WORKFLOW_DEBUG_DIR):
        return result

    existing_ids = set()
    try:
        with os.scandir(WORKFLOW_DEBUG_DIR) as entries:
            for entry in entries:
                if not entry.is_dir():
                    continue
                name = entry.name
                if not name.startswith('workflow_'):
                    continue
                suffix = name[len('workflow_'):]
                if suffix.isdigit():
                    existing_ids.add(int(suffix))
    except OSError:
        return result

    for wid in ids:
        if wid in existing_ids:
            result[wid] = get_workflow_debug_summary(wid)
    return result


def clear_debug_session(workflow_id: int) -> Dict[str, Any]:
    """清空已停止的调试会话与日志文件。"""
    wid = int(workflow_id)
    # 先触发一次惰性过期检查，允许清空已过期的会话
    get_workflow_debug_summary(wid)

    with _workflow_state_lock(wid, create_dir=False):
        state = _read_state_unlocked(wid)
        if state and state.get('status') == 'recording':
            expires_ts = state.get('expires_ts')
            if not isinstance(expires_ts, (int, float)) or time.time() < float(expires_ts):
                raise DebugSessionActiveError('调试模式正在运行中，请先停止调试再清空日志')

        for path in (_log_path(wid), _state_path(wid)):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass

    _DEBUG_MANAGER.close_handle(wid)
    return _idle_summary()


def delete_debug_artifacts(workflow_id: int) -> None:
    """删除编排时清理其整个调试目录。"""
    wid = int(workflow_id)
    _DEBUG_MANAGER.close_handle(wid)
    wdir = get_workflow_debug_dir(wid)
    if not os.path.isdir(wdir):
        return
    try:
        with _workflow_state_lock(wid, create_dir=False):
            pass
    except OSError:
        pass
    shutil.rmtree(wdir, ignore_errors=True)


def _normalize_level(level: Optional[str]) -> Optional[str]:
    if not level:
        return None
    upper = str(level).strip().upper()
    if upper in ('', 'ALL'):
        return None
    if upper == 'WARN':
        return 'WARNING'
    if upper == 'CRITICAL':
        return 'ERROR'
    return upper


def read_workflow_debug_logs(
    workflow_id: int,
    level: Optional[str] = None,
    node_id: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 500,
    offset: int = 0,
    tail: bool = True,
) -> Dict[str, Any]:
    """流式读取并过滤调试日志 JSONL 文件。"""
    wid = int(workflow_id)
    summary = get_workflow_debug_summary(wid)
    level_filter = _normalize_level(level)
    node_filter = (node_id or '').strip() or None
    query_filter = (query or '').strip().lower() or None
    limit_clamped = max(1, min(2000, int(limit or 500)))
    offset_clamped = max(0, int(offset or 0))

    level_counts = {lvl: 0 for lvl in VALID_LOG_LEVELS}
    available_nodes_map: Dict[str, None] = {}
    total_entries = 0
    matched_entries = 0

    tail_buf: Optional[collections.deque] = (
        collections.deque(maxlen=limit_clamped + offset_clamped) if tail else None
    )
    head_entries: List[Dict[str, Any]] = []

    log_file = _log_path(wid)
    if os.path.isfile(log_file):
        try:
            with open(log_file, 'r', encoding='utf-8', errors='replace') as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        # 异常终止可能留下半行尾部，直接跳过
                        continue
                    if not isinstance(entry, dict):
                        continue

                    total_entries += 1
                    entry_level = _normalize_level(entry.get('level')) or 'INFO'
                    if entry_level in level_counts:
                        level_counts[entry_level] += 1

                    entry_node = entry.get('node_id')
                    if isinstance(entry_node, str) and entry_node:
                        available_nodes_map[entry_node] = None

                    if level_filter and entry_level != level_filter:
                        continue
                    if node_filter and entry_node != node_filter:
                        continue
                    if query_filter:
                        haystack = ' '.join(
                            str(part)
                            for part in (
                                entry.get('message') or '',
                                entry_node or '',
                                entry.get('logger') or '',
                                entry.get('event') or '',
                            )
                        ).lower()
                        if query_filter not in haystack:
                            continue

                    matched_entries += 1
                    if tail_buf is not None:
                        tail_buf.append(entry)
                    else:
                        if matched_entries > offset_clamped and len(head_entries) < limit_clamped:
                            head_entries.append(entry)
        except OSError:
            pass

    if tail_buf is not None:
        buf_list = list(tail_buf)
        if offset_clamped > 0:
            entries = buf_list[:-offset_clamped] if offset_clamped < len(buf_list) else []
        else:
            entries = buf_list
        if len(entries) > limit_clamped:
            entries = entries[-limit_clamped:]
    else:
        entries = head_entries

    has_more = matched_entries > (offset_clamped + len(entries))

    return {
        'debug_session': summary,
        'entries': entries,
        'total_entries': total_entries,
        'matched_entries': matched_entries,
        'returned_entries': len(entries),
        'has_more': has_more,
        'available_nodes': list(available_nodes_map.keys()),
        'level_counts': level_counts,
    }


def format_debug_entry_text(entry: Dict[str, Any]) -> str:
    ts = entry.get('ts') or ''
    level = (entry.get('level') or 'INFO').upper()
    node_id = entry.get('node_id')
    logger_name = entry.get('logger') or ''
    message = entry.get('message') or ''
    parts = [ts, f'[{level}]']
    if node_id:
        parts.append(f'[node={node_id}]')
    if logger_name:
        parts.append(f'[{logger_name}]')
    parts.append(str(message))
    return ' '.join(part for part in parts if part)


def iter_workflow_debug_log_lines(
    workflow_id: int,
    workflow_name: str = '',
) -> Iterator[str]:
    """流式导出纯文本 .log 内容。"""
    wid = int(workflow_id)
    summary = get_workflow_debug_summary(wid)
    header_lines = [
        f'# Workflow Debug Log: {workflow_name or f"Workflow #{wid}"} (ID: {wid})',
        f'# Session: {summary.get("session_id") or "-"} | Status: {summary.get("status")}',
        f'# Started: {summary.get("started_at") or "-"} | Stopped: {summary.get("stopped_at") or "-"} | Reason: {summary.get("stop_reason") or "-"}',
        f'# File Size: {summary.get("file_size", 0)} bytes | Truncated: {summary.get("truncated", False)}',
        '-' * 80,
    ]
    for line in header_lines:
        yield line + '\n'

    log_file = _log_path(wid)
    if not os.path.isfile(log_file):
        return
    try:
        with open(log_file, 'r', encoding='utf-8', errors='replace') as f:
            for raw_line in f:
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    entry = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if isinstance(entry, dict):
                    yield format_debug_entry_text(entry) + '\n'
    except OSError:
        return


class _CachedWorkflowDebugState:
    __slots__ = (
        'checked_at',
        'state_mtime_ns',
        'active',
        'session_id',
        'expires_ts',
        'max_bytes',
        'file_handle',
        'bytes_written',
        'seq',
        'attached_session_id',
        'lock',
    )

    def __init__(self) -> None:
        self.checked_at: float = 0.0
        self.state_mtime_ns: Optional[int] = None
        self.active: bool = False
        self.session_id: Optional[str] = None
        self.expires_ts: float = 0.0
        self.max_bytes: int = WORKFLOW_DEBUG_MAX_BYTES
        self.file_handle = None
        self.bytes_written: int = 0
        self.seq: int = 0
        self.attached_session_id: Optional[str] = None
        self.lock = threading.RLock()


class WorkflowDebugManager:
    """Worker 进程内单实例，低开销缓存每个编排的调试状态并写入 JSONL 日志。"""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._entries: Dict[int, _CachedWorkflowDebugState] = {}
        self._tls = threading.local()

    def _get_entry(self, workflow_id: int) -> _CachedWorkflowDebugState:
        wid = int(workflow_id)
        entry = self._entries.get(wid)
        if entry is not None:
            return entry
        with self._guard:
            entry = self._entries.get(wid)
            if entry is None:
                entry = _CachedWorkflowDebugState()
                self._entries[wid] = entry
            return entry

    def _close_entry_handle_locked(self, entry: _CachedWorkflowDebugState) -> None:
        fh = entry.file_handle
        entry.file_handle = None
        if fh is not None:
            try:
                fh.flush()
            except OSError:
                pass
            try:
                fh.close()
            except OSError:
                pass

    def invalidate(self, workflow_id: int) -> None:
        wid = int(workflow_id)
        entry = self._entries.get(wid)
        if entry is None:
            return
        with entry.lock:
            entry.checked_at = 0.0
            entry.state_mtime_ns = None

    def close_handle(self, workflow_id: int) -> None:
        wid = int(workflow_id)
        entry = self._entries.get(wid)
        if entry is None:
            return
        with entry.lock:
            self._close_entry_handle_locked(entry)
            entry.active = False
            entry.checked_at = 0.0
            entry.state_mtime_ns = None
            entry.session_id = None
            entry.attached_session_id = None

    def reset_cache(self) -> None:
        with self._guard:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            with entry.lock:
                self._close_entry_handle_locked(entry)

    def _refresh_locked(self, workflow_id: int, entry: _CachedWorkflowDebugState, force: bool = False) -> bool:
        now_mono = time.monotonic()
        if not force and (now_mono - entry.checked_at) < WORKFLOW_DEBUG_STATE_POLL_INTERVAL_SECONDS:
            if entry.active and entry.expires_ts > 0 and time.time() >= entry.expires_ts:
                self._expire_locked(workflow_id, entry)
            return entry.active

        entry.checked_at = now_mono
        sp = _state_path(workflow_id)
        try:
            st = os.stat(sp)
            mtime_ns = st.st_mtime_ns
        except FileNotFoundError:
            if entry.active or entry.file_handle is not None:
                self._close_entry_handle_locked(entry)
            entry.active = False
            entry.state_mtime_ns = None
            entry.session_id = None
            entry.attached_session_id = None
            return False
        except OSError:
            return entry.active

        if mtime_ns != entry.state_mtime_ns:
            state = _read_state_unlocked(workflow_id)
            entry.state_mtime_ns = mtime_ns
            if not state or state.get('status') != 'recording':
                self._close_entry_handle_locked(entry)
                entry.active = False
                entry.session_id = state.get('session_id') if state else None
                entry.attached_session_id = None
                return False

            new_session_id = state.get('session_id')
            if new_session_id != entry.session_id:
                self._close_entry_handle_locked(entry)
                entry.session_id = new_session_id
                entry.attached_session_id = None
                entry.seq = 0
                entry.bytes_written = 0

            entry.expires_ts = float(state.get('expires_ts') or 0.0)
            entry.max_bytes = int(state.get('max_bytes') or WORKFLOW_DEBUG_MAX_BYTES)
            entry.active = True

        if entry.active and entry.expires_ts > 0 and time.time() >= entry.expires_ts:
            self._expire_locked(workflow_id, entry)

        return entry.active

    def _expire_locked(self, workflow_id: int, entry: _CachedWorkflowDebugState) -> None:
        session_id = entry.session_id
        self._close_entry_handle_locked(entry)
        entry.active = False
        entry.attached_session_id = None
        entry.state_mtime_ns = None
        if session_id:
            try:
                stop_debug_session(
                    workflow_id,
                    reason='expired',
                    expected_session_id=session_id,
                    _close_handle=False,
                )
            except Exception:
                pass

    def is_debugging(self, workflow_id: int) -> bool:
        try:
            entry = self._get_entry(workflow_id)
            now_mono = time.monotonic()
            if (now_mono - entry.checked_at) < WORKFLOW_DEBUG_STATE_POLL_INTERVAL_SECONDS:
                if not entry.active:
                    return False
                if entry.expires_ts > 0 and time.time() >= entry.expires_ts:
                    with entry.lock:
                        return self._refresh_locked(workflow_id, entry, force=True)
                return True
            with entry.lock:
                return self._refresh_locked(workflow_id, entry, force=False)
        except Exception:
            return False

    def _ensure_handle_locked(self, workflow_id: int, entry: _CachedWorkflowDebugState) -> bool:
        if entry.file_handle is not None:
            return True
        if not os.path.isfile(_state_path(workflow_id)):
            entry.active = False
            return False
        log_file = _log_path(workflow_id)
        fh = open(log_file, 'a', encoding='utf-8')
        try:
            entry.bytes_written = int(os.fstat(fh.fileno()).st_size)
        except OSError:
            entry.bytes_written = 0
        entry.file_handle = fh

        if entry.attached_session_id != entry.session_id:
            entry.attached_session_id = entry.session_id
            attach_msg = f'调试日志采集已挂载 (Pid: {os.getpid()})'
            self._write_line_locked(
                workflow_id,
                entry,
                level='INFO',
                message=attach_msg,
                logger_name='workflow_debug',
                node_id=None,
                event='debug_attached',
                frame_ts=None,
                extra={'pid': os.getpid()},
                force_flush=True,
                allow_cap_stop=False,
            )
        return True

    def _write_line_locked(
        self,
        workflow_id: int,
        entry: _CachedWorkflowDebugState,
        *,
        level: str,
        message: str,
        logger_name: str,
        node_id: Optional[str],
        event: str,
        frame_ts: Optional[float],
        extra: Optional[Dict[str, Any]] = None,
        force_flush: bool = False,
        allow_cap_stop: bool = True,
    ) -> None:
        fh = entry.file_handle
        if fh is None:
            return

        now = time.time()
        entry.seq += 1
        record: Dict[str, Any] = {
            'seq': entry.seq,
            'ts': _format_local_iso(now),
            'ts_epoch': round(now, 3),
            'level': level,
            'logger': logger_name,
            'thread': threading.current_thread().name,
            'node_id': node_id,
            'event': event,
            'frame_ts': round(float(frame_ts), 3) if isinstance(frame_ts, (int, float)) else None,
            'message': message,
        }
        if extra:
            record['extra'] = extra

        line = json.dumps(record, ensure_ascii=False, default=str) + '\n'
        encoded_len = len(line.encode('utf-8'))

        if allow_cap_stop and entry.max_bytes > 0 and (entry.bytes_written + encoded_len) > entry.max_bytes:
            trunc_record = {
                'seq': entry.seq,
                'ts': _format_local_iso(now),
                'ts_epoch': round(now, 3),
                'level': 'WARNING',
                'logger': 'workflow_debug',
                'thread': threading.current_thread().name,
                'node_id': None,
                'event': 'debug_truncated',
                'frame_ts': None,
                'message': f'调试日志达到容量上限 ({entry.max_bytes} 字节)，已自动停止录制',
            }
            try:
                fh.write(json.dumps(trunc_record, ensure_ascii=False) + '\n')
                fh.flush()
            except OSError:
                pass
            session_id = entry.session_id
            self._close_entry_handle_locked(entry)
            entry.active = False
            entry.attached_session_id = None
            entry.state_mtime_ns = None
            if session_id:
                try:
                    stop_debug_session(
                        workflow_id,
                        reason='max_size',
                        expected_session_id=session_id,
                        truncated=True,
                        _close_handle=False,
                    )
                except Exception:
                    pass
            return

        fh.write(line)
        entry.bytes_written += encoded_len
        if force_flush or level in ('WARNING', 'ERROR'):
            fh.flush()

    def append_entry(
        self,
        workflow_id: int,
        level: str,
        message: str,
        *,
        logger_name: str = 'workflow_executor',
        node_id: Optional[str] = None,
        event: str = 'log',
        frame_ts: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        if getattr(self._tls, 'in_debug_write', False):
            return
        self._tls.in_debug_write = True
        try:
            entry = self._get_entry(workflow_id)
            norm_level = _normalize_level(level) or 'INFO'
            resolved_node_id = node_id if node_id is not None else _DEBUG_NODE_ID.get()
            resolved_frame_ts = frame_ts if frame_ts is not None else _DEBUG_FRAME_TS.get()
            with entry.lock:
                if not self._refresh_locked(workflow_id, entry, force=False):
                    return
                if not self._ensure_handle_locked(workflow_id, entry):
                    return
                self._write_line_locked(
                    workflow_id,
                    entry,
                    level=norm_level,
                    message=message,
                    logger_name=logger_name,
                    node_id=resolved_node_id,
                    event=event,
                    frame_ts=resolved_frame_ts,
                    extra=extra,
                )
        except Exception:
            # 调试日志写入绝不能中断业务执行
            pass
        finally:
            self._tls.in_debug_write = False

    def flush(self, workflow_id: int) -> None:
        try:
            entry = self._entries.get(int(workflow_id))
            if entry is None:
                return
            with entry.lock:
                if entry.file_handle is not None:
                    entry.file_handle.flush()
        except Exception:
            pass


_DEBUG_MANAGER = WorkflowDebugManager()


def is_workflow_debugging(workflow_id: int) -> bool:
    return _DEBUG_MANAGER.is_debugging(workflow_id)


def record_workflow_debug_event(
    workflow_id: int,
    level: str,
    message: str,
    *,
    logger_name: str = 'workflow_executor',
    node_id: Optional[str] = None,
    event: str = 'event',
    frame_ts: Optional[float] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    _DEBUG_MANAGER.append_entry(
        workflow_id,
        level,
        message,
        logger_name=logger_name,
        node_id=node_id,
        event=event,
        frame_ts=frame_ts,
        extra=extra,
    )


def flush_workflow_debug(workflow_id: int) -> None:
    _DEBUG_MANAGER.flush(workflow_id)


def close_workflow_debug_handle(workflow_id: int) -> None:
    _DEBUG_MANAGER.close_handle(workflow_id)


def reset_debug_manager_cache() -> None:
    _DEBUG_MANAGER.reset_cache()


def get_current_debug_workflow_id() -> Optional[int]:
    return _DEBUG_WORKFLOW_ID.get()


@contextlib.contextmanager
def workflow_debug_context(
    workflow_id: int,
    frame_ts: Optional[float] = None,
) -> Iterator[None]:
    """在当前执行上下文绑定正在调试的 workflow_id，便于捕获 logging 输出。"""
    wid_token = _DEBUG_WORKFLOW_ID.set(int(workflow_id))
    ts_token = _DEBUG_FRAME_TS.set(frame_ts)
    try:
        yield
    finally:
        _DEBUG_FRAME_TS.reset(ts_token)
        _DEBUG_WORKFLOW_ID.reset(wid_token)


@contextlib.contextmanager
def workflow_debug_node_context(node_id: Optional[str]) -> Iterator[None]:
    """在当前执行上下文绑定正在执行的节点 ID。"""
    token = _DEBUG_NODE_ID.set(node_id)
    try:
        yield
    finally:
        _DEBUG_NODE_ID.reset(token)


class WorkflowDebugLoggingHandler(logging.Handler):
    """捕获绑定了 workflow_debug_context 的线程/任务发出的所有 Python 日志。"""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)

    def emit(self, record: logging.LogRecord) -> None:
        workflow_id = _DEBUG_WORKFLOW_ID.get()
        if workflow_id is None:
            return
        try:
            message = record.getMessage()
            if record.exc_info:
                exc_text = self.formatException(record.exc_info)
                if exc_text:
                    message = f'{message}\n{exc_text}' if message else exc_text
            _DEBUG_MANAGER.append_entry(
                workflow_id,
                record.levelname,
                message,
                logger_name=record.name,
                node_id=_DEBUG_NODE_ID.get(),
                event='log',
                frame_ts=_DEBUG_FRAME_TS.get(),
            )
        except Exception:
            pass


def install_workflow_debug_log_handler(
    logger_names: Tuple[str, ...] = ('workflow_executor', 'aj'),
) -> WorkflowDebugLoggingHandler:
    """幂等安装 WorkflowDebugLoggingHandler 到指定 logger。"""
    global _INSTALLED_HANDLER
    with _HANDLER_INSTALL_LOCK:
        if _INSTALLED_HANDLER is None:
            _INSTALLED_HANDLER = WorkflowDebugLoggingHandler()
        handler = _INSTALLED_HANDLER
        for name in logger_names:
            target_logger = logging.getLogger(name)
            if handler not in target_logger.handlers:
                target_logger.addHandler(handler)
        return handler
