import os
import struct
import time
from contextlib import contextmanager
from multiprocessing import shared_memory
from multiprocessing.context import BaseContext
from threading import Lock
from typing import List, Optional, Tuple

import numpy as np

from app import logger
from app.config import RESOURCE_PROFILING_ENABLED, RESOURCE_PROFILE_LOG_INTERVAL_SECONDS
from app.core.cv2_compat import cv2, require_cv2
from app.core.frame_utils import (
    ensure_frame_array,
    get_storage_shape,
    infer_frame_dimensions,
    normalize_pixel_format,
    nv12_to_bgr,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None


class CompressedVideoRingBuffer:
    """
    基于共享内存的压缩视频环形缓冲区。

    用固定大小 slot 保存 JPEG 编码后的单帧，显著降低录制链路的内存占用。
    对外暴露与 VideoRingBuffer 基本一致的读取接口，返回 RGB 帧和时间戳。
    """

    METADATA_FORMAT = '<QQQ?dd'
    TIMESTAMP_FORMAT = '<d'
    LENGTH_FORMAT = '<I'

    def __init__(
        self,
        name: str,
        frame_shape: Optional[Tuple[int, ...]] = None,
        fps: int = 10,
        duration_seconds: int = 10,
        create: bool = True,
        max_frame_bytes: int = 1024 * 1024,
        jpeg_quality: int = 85,
        mp_context: Optional[BaseContext] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        pixel_format: str = 'nv12',
    ):
        self.name = name
        self.pixel_format = normalize_pixel_format(pixel_format)
        self.width, self.height = self._resolve_dimensions(frame_shape, width, height, self.pixel_format)
        self.frame_shape = get_storage_shape(self.width, self.height, self.pixel_format)
        self.fps = int(fps)
        self.capacity = self.fps * int(duration_seconds)
        if self.capacity < 1:
            raise ValueError(
                f"CompressedVideoRingBuffer capacity must be >= 1, got fps={fps}, duration_seconds={duration_seconds}"
            )
        self.max_frame_bytes = max_frame_bytes
        self.jpeg_quality = jpeg_quality

        self.metadata_size = struct.calcsize(self.METADATA_FORMAT)
        self.timestamp_size = struct.calcsize(self.TIMESTAMP_FORMAT) * self.capacity
        self.length_size = struct.calcsize(self.LENGTH_FORMAT) * self.capacity
        self.total_size = (
            self.metadata_size
            + self.timestamp_size
            + self.length_size
            + self.max_frame_bytes * self.capacity
        )

        if create:
            try:
                existing = shared_memory.SharedMemory(name=name)
                existing.close()
                existing.unlink()
            except FileNotFoundError:
                pass

            self.shm = shared_memory.SharedMemory(name=name, create=True, size=self.total_size)
            self._write_metadata(0, 0, 0, False, 0.0, 0)
        else:
            self.shm = shared_memory.SharedMemory(name=name)

        if mp_context:
            self._lock = mp_context.Lock()
        else:
            self._lock = Lock()

        lock_dir = '/tmp/video_ba_pipe_locks'
        os.makedirs(lock_dir, exist_ok=True)
        safe_lock_name = self.name.replace('/', '_')
        self._lock_file_path = os.path.join(lock_dir, f'{safe_lock_name}.lock')
        self._lock_file = open(self._lock_file_path, 'a+b')
        self._profile_next_log_at = time.monotonic() + RESOURCE_PROFILE_LOG_INTERVAL_SECONDS
        self._profile_encode_count = 0
        self._profile_convert_total_ms = 0.0
        self._profile_encode_total_ms = 0.0
        self._profile_total_payload_bytes = 0

    @staticmethod
    def _resolve_dimensions(
        frame_shape: Optional[Tuple[int, ...]],
        width: Optional[int],
        height: Optional[int],
        pixel_format: str,
    ) -> Tuple[int, int]:
        if width is not None and height is not None:
            return int(width), int(height)

        if frame_shape is None:
            raise ValueError("width/height or frame_shape must be provided")

        shape = tuple(int(value) for value in frame_shape)
        if len(shape) == 3:
            return int(shape[1]), int(shape[0])

        if len(shape) == 2 and pixel_format in {'nv12', 'nv21', 'yuv420p'}:
            return infer_frame_dimensions(np.empty(shape, dtype=np.uint8), pixel_format=pixel_format)

        raise ValueError(f"Cannot infer dimensions from frame_shape={frame_shape}, pixel_format={pixel_format}")

    @contextmanager
    def _guard(self):
        with self._lock:
            if fcntl is not None:
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_UN)

    def _write_metadata(
        self,
        write_idx: int,
        read_idx: int,
        count: int,
        locked: bool,
        last_write_time: float = 0.0,
        consecutive_errors: int = 0,
    ):
        struct.pack_into(
            self.METADATA_FORMAT,
            self.shm.buf,
            0,
            write_idx,
            read_idx,
            count,
            locked,
            last_write_time,
            consecutive_errors,
        )

    def _read_metadata(self) -> Tuple[int, int, int, bool, float, int]:
        return struct.unpack_from(self.METADATA_FORMAT, self.shm.buf, 0)

    def _get_timestamp_offset(self, index: int) -> int:
        return self.metadata_size + (index % self.capacity) * 8

    def _get_length_offset(self, index: int) -> int:
        return self.metadata_size + self.timestamp_size + (index % self.capacity) * 4

    def _get_frame_offset(self, index: int) -> int:
        return (
            self.metadata_size
            + self.timestamp_size
            + self.length_size
            + (index % self.capacity) * self.max_frame_bytes
        )

    def _write_timestamp(self, index: int, timestamp: float):
        struct.pack_into(self.TIMESTAMP_FORMAT, self.shm.buf, self._get_timestamp_offset(index), timestamp)

    def _read_timestamp(self, index: int) -> float:
        return struct.unpack_from(self.TIMESTAMP_FORMAT, self.shm.buf, self._get_timestamp_offset(index))[0]

    def _write_length(self, index: int, length: int):
        struct.pack_into(self.LENGTH_FORMAT, self.shm.buf, self._get_length_offset(index), length)

    def _read_length(self, index: int) -> int:
        return struct.unpack_from(self.LENGTH_FORMAT, self.shm.buf, self._get_length_offset(index))[0]

    def _encode_frame(self, frame: np.ndarray) -> bytes:
        require_cv2()
        convert_started_at = time.perf_counter()
        frame_array = ensure_frame_array(frame, self.width, self.height, self.pixel_format)
        if self.pixel_format == 'nv12':
            bgr_frame = nv12_to_bgr(frame_array, self.width, self.height)
        elif self.pixel_format == 'rgb24':
            bgr_frame = cv2.cvtColor(frame_array, cv2.COLOR_RGB2BGR)
        elif self.pixel_format == 'bgr24':
            bgr_frame = frame_array
        else:
            raise ValueError(f'Unsupported compressed input pixel format: {self.pixel_format}')

        convert_ms = (time.perf_counter() - convert_started_at) * 1000
        encode_started_at = time.perf_counter()
        ok, encoded = cv2.imencode(
            '.jpg',
            bgr_frame,
            [int(cv2.IMWRITE_JPEG_QUALITY), int(self.jpeg_quality)],
        )
        encode_ms = (time.perf_counter() - encode_started_at) * 1000
        if not ok:
            raise RuntimeError('JPEG 编码失败')

        payload = encoded.tobytes()
        if len(payload) > self.max_frame_bytes:
            raise ValueError(
                f"Encoded frame size {len(payload)} exceeds max_frame_bytes={self.max_frame_bytes}"
            )
        self._record_encode_profile(convert_ms, encode_ms, len(payload))
        return payload

    def _record_encode_profile(self, convert_ms: float, encode_ms: float, payload_bytes: int):
        if not RESOURCE_PROFILING_ENABLED:
            return

        self._profile_encode_count += 1
        self._profile_convert_total_ms += convert_ms
        self._profile_encode_total_ms += encode_ms
        self._profile_total_payload_bytes += payload_bytes

        now = time.monotonic()
        if now < self._profile_next_log_at:
            return

        count = self._profile_encode_count
        avg_convert_ms = self._profile_convert_total_ms / count if count else 0.0
        avg_encode_ms = self._profile_encode_total_ms / count if count else 0.0
        avg_payload_kb = self._profile_total_payload_bytes / count / 1024 if count else 0.0
        logger.info(
            f"[CompressedRingBuffer:{self.name}] encode profile: "
            f"count={count}, avg_convert_ms={avg_convert_ms:.2f}, "
            f"avg_jpeg_ms={avg_encode_ms:.2f}, avg_payload_kb={avg_payload_kb:.1f}"
        )
        self._profile_next_log_at = now + RESOURCE_PROFILE_LOG_INTERVAL_SECONDS
        self._profile_encode_count = 0
        self._profile_convert_total_ms = 0.0
        self._profile_encode_total_ms = 0.0
        self._profile_total_payload_bytes = 0

    def _decode_frame(self, payload: bytes) -> np.ndarray:
        require_cv2()
        arr = np.frombuffer(payload, dtype=np.uint8)
        frame_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if frame_bgr is None:
            raise RuntimeError('JPEG 解码失败')
        return cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)

    def write(self, frame: np.ndarray, timestamp: Optional[float] = None) -> bool:
        if timestamp is None:
            timestamp = time.time()

        payload = self._encode_frame(frame)

        with self._guard():
            write_idx, read_idx, count, locked, last_write, errors = self._read_metadata()
            new_write_idx = (write_idx + 1) % self.capacity

            if count >= self.capacity:
                read_idx = (read_idx + 1) % self.capacity
                count = self.capacity - 1

            frame_offset = self._get_frame_offset(write_idx)
            slot = memoryview(self.shm.buf)[frame_offset:frame_offset + self.max_frame_bytes]
            slot[:len(payload)] = payload
            self._write_length(write_idx, len(payload))
            self._write_timestamp(write_idx, timestamp)
            self._write_metadata(new_write_idx, read_idx, count + 1, locked, timestamp, 0)
            return True

    def _read_payload_at(self, index: int) -> bytes:
        length = self._read_length(index)
        if length <= 0:
            raise RuntimeError(f'Compressed frame slot {index} is empty')
        offset = self._get_frame_offset(index)
        return bytes(self.shm.buf[offset:offset + length])

    def _read_frame_at(self, index: int) -> np.ndarray:
        return self._decode_frame(self._read_payload_at(index))

    def peek_with_timestamp(self, index: int = 0) -> Optional[Tuple[np.ndarray, float]]:
        with self._guard():
            write_idx, read_idx, count, _, _, _ = self._read_metadata()
            if count == 0 or index >= count or index < -count:
                return None

            actual_idx = (write_idx + index) % self.capacity if index < 0 else (read_idx + index) % self.capacity
            timestamp = self._read_timestamp(actual_idx)
            payload = self._read_payload_at(actual_idx)
        return self._decode_frame(payload), timestamp

    def peek(self, index: int = 0) -> Optional[np.ndarray]:
        result = self.peek_with_timestamp(index)
        if result is None:
            return None
        return result[0]

    def get_recent_frames(self, seconds: float) -> List[Tuple[np.ndarray, float]]:
        payloads: List[Tuple[bytes, float]] = []
        with self._guard():
            write_idx, read_idx, count, _, _, _ = self._read_metadata()
            if count == 0:
                return []

            latest_idx = (write_idx - 1) % self.capacity
            latest_timestamp = self._read_timestamp(latest_idx)
            cutoff_time = latest_timestamp - seconds

            for i in range(count):
                actual_idx = (read_idx + i) % self.capacity
                timestamp = self._read_timestamp(actual_idx)
                if cutoff_time <= timestamp <= latest_timestamp:
                    payloads.append((self._read_payload_at(actual_idx), timestamp))
        return [(self._decode_frame(payload), timestamp) for payload, timestamp in payloads]

    def get_frames_in_time_range(self, start_time: float, end_time: float) -> List[Tuple[np.ndarray, float]]:
        return list(self.iter_frames_in_time_range(start_time, end_time))

    def iter_frames_in_time_range(self, start_time: float, end_time: float):
        payloads: List[Tuple[bytes, float]] = []
        with self._guard():
            _, read_idx, count, _, _, _ = self._read_metadata()
            if count == 0:
                return iter(())

            for i in range(count):
                actual_idx = (read_idx + i) % self.capacity
                timestamp = self._read_timestamp(actual_idx)
                if start_time <= timestamp <= end_time:
                    length = self._read_length(actual_idx)
                    if length <= 0:
                        continue
                    offset = self._get_frame_offset(actual_idx)
                    payloads.append((bytes(self.shm.buf[offset:offset + length]), timestamp))

        def _generator():
            for payload, timestamp in payloads:
                yield self._decode_frame(payload), timestamp

        return _generator()

    def get_stats(self) -> dict:
        with self._guard():
            write_idx, read_idx, count, locked, last_write, errors = self._read_metadata()
            return {
                'capacity': self.capacity,
                'count': count,
                'write_index': write_idx,
                'read_index': read_idx,
                'usage_percent': (count / self.capacity) * 100 if self.capacity else 0,
                'free_slots': self.capacity - count,
                'is_full': count >= self.capacity,
                'is_empty': count == 0,
                'last_write_time': last_write,
                'consecutive_errors': errors,
                'max_frame_bytes': self.max_frame_bytes,
                'jpeg_quality': self.jpeg_quality,
                'width': self.width,
                'height': self.height,
                'pixel_format': self.pixel_format,
            }

    def update_last_write_time(self, timestamp: float = None):
        if timestamp is None:
            timestamp = time.time()
        with self._guard():
            write_idx, read_idx, count, locked, _, errors = self._read_metadata()
            self._write_metadata(write_idx, read_idx, count, locked, timestamp, errors)

    def increment_error_count(self):
        with self._guard():
            write_idx, read_idx, count, locked, last_write, errors = self._read_metadata()
            self._write_metadata(write_idx, read_idx, count, locked, last_write, errors + 1)

    def get_health_status(self) -> dict:
        stats = self.get_stats()
        current_time = time.time()
        last_write = stats['last_write_time']
        if last_write == 0:
            time_since_last_frame = 0
        else:
            time_since_last_frame = current_time - last_write

        frame_count = stats['count']
        is_healthy = True if frame_count == 0 else time_since_last_frame < 30
        return {
            'last_write_time': last_write,
            'time_since_last_frame': time_since_last_frame,
            'consecutive_errors': stats['consecutive_errors'],
            'frame_count': frame_count,
            'is_healthy': is_healthy,
        }

    def close(self):
        try:
            self._lock_file.close()
        except Exception:
            pass
        self.shm.close()

    def unlink(self):
        self.shm.unlink()
