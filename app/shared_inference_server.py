"""Entrypoint for the worker-container local shared inference service."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.runtime_threads import (
    apply_worker_thread_defaults,
    configure_opencv_threads,
)

apply_worker_thread_defaults()

from app.core.shared_inference import run_server


if __name__ == "__main__":
    configure_opencv_threads()
    run_server()

