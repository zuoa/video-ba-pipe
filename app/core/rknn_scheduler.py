"""Single-owner RKNN scheduling for the shared-inference service."""

from collections import Counter, OrderedDict
from dataclasses import dataclass, field
import math
from multiprocessing import shared_memory
import os
import threading
import time

import numpy as np

from app import logger
from app.core.shared_inference import (
    _load_model_backend,
    _untrack_attached_shared_memory,
    model_key,
)


@dataclass
class _Model:
    spec: dict
    config: dict
    references: int = 0
    idle_since: float = 0
    backend: object = None
    start_error: str | None = None


@dataclass(eq=False)
class _Request:
    key: str
    payload: dict
    created_at: float
    deadline: float
    timestamp: float | None
    event: threading.Event = field(default_factory=threading.Event)
    response: dict | None = None

    def same_stage(self, other):
        return (
            self.key == other.key
            and self.payload.get("source_generation") == other.payload.get("source_generation")
        )


class RKNNModelScheduler:
    def __init__(self, queue_size, idle_seconds):
        self.queue_size = queue_size
        self.idle_seconds = idle_seconds
        self.condition = threading.Condition()
        self.models = {}
        self.pending = OrderedDict()
        self.active = None
        self.last_camera = None
        self.counters = Counter()
        self.running = True
        self.thread = threading.Thread(target=self._run, name="rknn-scheduler", daemon=True)
        self.thread.start()

    def acquire(self, spec, config):
        key = model_key(spec)
        with self.condition:
            if not self.running:
                return {"ok": False, "error": "service_stopping"}
            model = self.models.setdefault(key, _Model(spec, config))
            if model.start_error is not None:
                return {"ok": False, "error": model.start_error}
            model.references += 1
        return {"ok": True, "model_key": key, "pid": os.getpid()}

    def release(self, key):
        with self.condition:
            model = self.models.get(key)
            if model is None:
                return {"ok": True, "released": False}
            model.references = max(0, model.references - 1)
            if not model.references:
                model.idle_since = time.monotonic()
            return {"ok": True, "released": True, "references": model.references}

    def _discard(self, job, reason):
        self.counters[reason] += 1
        job.response = {
            "ok": False,
            "overloaded": True,
            "rknn_scheduled": True,
            "error": f"rknn_{reason}",
        }
        job.event.set()
        return job.response

    def submit(self, key, request, timeout, startup_timeout):
        camera = request.get("source_id")
        timestamp = request.get("frame_timestamp")
        if camera is None or not isinstance(timestamp, (float, int)) or not math.isfinite(timestamp):
            camera = timestamp = None
        with self.condition:
            if not self.running:
                return {"ok": False, "error": "service_stopping"}
            model = self.models.get(key)
            if model is None:
                return {"ok": False, "error": "model_worker_unavailable"}
            if model.start_error is not None:
                return {"ok": False, "error": model.start_error}
            now = time.monotonic()
            budget = max(0.1, float(timeout))
            if model.backend is None:
                budget += max(0.1, float(startup_timeout))
            job = _Request(key, request, now, now + budget, timestamp)
            jobs = self.pending.get(camera, [])
            if timestamp is not None:
                same_stage = [pending for pending in jobs if job.same_stage(pending)]
                # An older request arriving while a newer frame is in flight
                # should not displace it or the other variants still queued.
                candidates = same_stage
                if self.active is not None and self.active[0] == camera:
                    active_job = self.active[1]
                    if job.same_stage(active_job):
                        candidates = [*same_stage, active_job]
                if any(item.timestamp is not None and item.timestamp > timestamp for item in candidates):
                    return self._discard(job, "superseded")
                for pending in same_stage:
                    if pending.timestamp is not None and pending.timestamp < timestamp:
                        jobs.remove(pending)
                        self._discard(pending, "superseded")
            if sum(pending.key == key for pending in jobs) >= self.queue_size:
                return self._discard(job, "queue_full")
            jobs.append(job)
            self.pending[camera] = jobs
            self.condition.notify()

        job.event.wait(max(0, job.deadline - time.monotonic()))
        with self.condition:
            if job.response is not None:
                return job.response
            jobs = self.pending.get(camera)
            if jobs is not None and job in jobs:
                jobs.remove(job)
                if not jobs:
                    self.pending.pop(camera)
            return self._discard(job, "expired")

    def _next_request(self):
        if len(self.pending) > 1 and next(iter(self.pending)) == self.last_camera:
            self.pending.move_to_end(self.last_camera)
        camera, jobs = self.pending.popitem(last=False)
        job = jobs.pop(0)
        if jobs:
            self.pending[camera] = jobs
        self.last_camera = camera
        self.active = camera, job
        return job

    def _infer(self, model, job):
        started = time.monotonic()
        with self.condition:
            if job.response is not None:
                return job.response
            if started >= job.deadline:
                return self._discard(job, "expired")
        if model.backend is None:
            if model.start_error is not None:
                return {"ok": False, "error": model.start_error}
            try:
                backend = _load_model_backend(model.spec, model.config)
            except Exception as exc:
                with self.condition:
                    model.start_error = f"{type(exc).__name__}: {exc}"
                raise
            with self.condition:
                model.backend = backend
        backend = model.backend

        # Hold the condition through attach. After attach, the mapping is
        # valid even if a timed-out client unlinks its segment.
        with self.condition:
            if job.response is not None:
                return job.response
            if time.monotonic() >= job.deadline:
                return self._discard(job, "expired")
            segment = shared_memory.SharedMemory(name=job.payload["shm_name"])
        try:
            _untrack_attached_shared_memory(segment)
            frame = np.ndarray(
                tuple(job.payload["shape"]), dtype=np.dtype(job.payload["dtype"]),
                buffer=segment.buf,
            )
            config = {**(model.spec.get("backend_config") or {}), **job.payload["config"]}
            backend.config = config
            if getattr(backend, "output_adapter", None) is not None:
                backend.output_adapter.config = config
            detections, details, metadata = backend.infer(frame)
        finally:
            segment.close()
        return {
            "ok": True,
            "detections": detections,
            "details": details,
            "metadata": {
                **metadata,
                "batch_size": 1,
                "shared_backend": backend.name,
                "rknn_scheduler_wait_ms": (started - job.created_at) * 1000,
            },
        }

    def _run(self):
        while True:
            with self.condition:
                queued_models = {job.key for jobs in self.pending.values() for job in jobs}
                now = time.monotonic()
                idle_models = [
                    self.models.pop(key) for key, model in list(self.models.items())
                    if not self.running or (
                        not model.references and key not in queued_models
                        and now - model.idle_since >= self.idle_seconds
                    )
                ]
                running = self.running
                job = self._next_request() if self.pending else None
                if job is None and running and not idle_models:
                    self.condition.wait(timeout=1)
                    continue
            for model in idle_models:
                if model.backend is not None:
                    try:
                        model.backend.cleanup()
                    except Exception:
                        logger.exception("释放 RKNN 共享模型失败")
            if not running:
                return
            if job is None:
                continue
            try:
                response = self._infer(self.models[job.key], job)
            except Exception as exc:
                response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            with self.condition:
                self.active = None
                if job.response is None:
                    if time.monotonic() >= job.deadline:
                        self._discard(job, "expired")
                    else:
                        self.counters["completed" if response["ok"] else "failed"] += 1
                        job.response = response
                        job.event.set()

    def stats(self):
        with self.condition:
            queued = Counter(job.key for jobs in self.pending.values() for job in jobs)
            models = [
                {
                    "model_key": key,
                    "model_id": model.spec.get("model_id"),
                    "model_path": model.spec["model_path"],
                    "pid": os.getpid(),
                    "backend": model.spec.get("backend"),
                    "device": "npu",
                    "ready": model.backend is not None,
                    "alive": self.thread.is_alive(),
                    "start_error": model.start_error,
                    "references": model.references,
                    "queue_depth": queued[key],
                }
                for key, model in self.models.items()
            ]
            return {
                "pid": os.getpid(),
                "models": models,
                "queued": sum(queued.values()),
                "in_flight": self.active is not None,
                **dict(self.counters),
            }

    def close(self):
        with self.condition:
            self.running = False
            jobs = [job for group in self.pending.values() for job in group]
            self.pending.clear()
            if self.active is not None:
                jobs.append(self.active[1])
            for job in jobs:
                if job.response is None:
                    job.response = {"ok": False, "error": "service_stopping"}
                    job.event.set()
            self.condition.notify_all()
        self.thread.join(timeout=3)
