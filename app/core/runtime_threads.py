"""Process-level thread-pool defaults for multi-process video workers.

Each video source runs in its own Python process alongside decoder workers and
shared inference workers. Leaving OpenBLAS, OpenMP, OpenCV, or CPU ONNX Runtime
at their default "use all CPU cores" settings causes severe user-space
spin-wait and futex contention on edge devices (e.g., 8-core Jetson / RK3588).
"""

from __future__ import annotations

import os
from typing import Any, Dict, MutableMapping, Optional, Tuple


DEFAULT_WORKER_THREAD_ENV: Dict[str, str] = {
    'OPENBLAS_NUM_THREADS': '1',
    'OMP_NUM_THREADS': '1',
    'MKL_NUM_THREADS': '1',
    'NUMEXPR_NUM_THREADS': '1',
    'VECLIB_MAXIMUM_THREADS': '1',
    'BLIS_NUM_THREADS': '1',
    'OPENCV_NUM_THREADS': '1',
}


def _parse_positive_int(value: Any) -> Optional[int]:
    if value in (None, ''):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def apply_worker_thread_defaults(
    env: Optional[MutableMapping[str, str]] = None,
) -> MutableMapping[str, str]:
    """Populate safe default thread limits without overriding explicit settings."""
    target = os.environ if env is None else env
    for key, value in DEFAULT_WORKER_THREAD_ENV.items():
        if not str(target.get(key) or '').strip():
            target[key] = value
    return target


def configure_opencv_threads(default_threads: int = 1) -> Optional[int]:
    """Apply OpenCV thread count limit in the current worker process."""
    threads = _parse_positive_int(os.getenv('OPENCV_NUM_THREADS'))
    if threads is None:
        threads = max(1, int(default_threads))
    try:
        import cv2  # type: ignore

        if hasattr(cv2, 'setNumThreads'):
            cv2.setNumThreads(threads)
        return threads
    except Exception:
        return None


def resolve_ort_thread_counts(
    metadata: Optional[Dict[str, Any]] = None,
    *,
    cpu_only: bool,
) -> Tuple[int, int]:
    """Return bounded (intra_op_num_threads, inter_op_num_threads) for ONNX Runtime."""
    meta = dict(metadata or {})
    cpu_count = os.cpu_count() or 1
    default_intra = min(2, cpu_count) if cpu_only else 1
    intra = (
        _parse_positive_int(meta.get('intra_op_num_threads'))
        or _parse_positive_int(os.getenv('ORT_INTRA_OP_NUM_THREADS'))
        or default_intra
    )
    inter = (
        _parse_positive_int(meta.get('inter_op_num_threads'))
        or _parse_positive_int(os.getenv('ORT_INTER_OP_NUM_THREADS'))
        or 1
    )
    return max(1, intra), max(1, inter)
