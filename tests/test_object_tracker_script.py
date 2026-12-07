import importlib.util
from pathlib import Path

import numpy as np

from app.plugins.script_algorithm import ScriptAlgorithm
from tests.test_pixel_format_runtime_regressions import _FakeExecutor, _FakeHookManager


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "app" / "user_scripts" / "templates" / "object_tracker.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("object_tracker_script", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _frame():
    return np.zeros((16, 20, 3), dtype=np.uint8)


def test_script_assigns_track_id_from_upstream():
    script = _load_script()
    state = script.init({"backend": "iou", "min_hits": 1})
    upstream = {
        "algo-1": {
            "detections": [{"box": [1, 2, 8, 9], "confidence": 0.9, "label": "car"}]
        }
    }
    first = script.process(_frame(), {"backend": "iou"}, state=state, upstream_results=upstream, frame_timestamp=1)
    second = script.process(_frame(), {"backend": "iou"}, state=state, upstream_results=upstream, frame_timestamp=2)
    assert first["detections"][0]["track_id"] == second["detections"][0]["track_id"]
    assert first["metadata"]["backend"] == "iou"


def test_script_without_state_returns_empty():
    script = _load_script()
    upstream = {"algo-1": {"detections": [{"box": [0, 0, 10, 10], "confidence": 0.9, "label": "car"}]}}
    result = script.process(_frame(), {"backend": "iou"}, state=None, upstream_results=upstream, frame_timestamp=1)
    assert result["detections"] == []
    assert result["metadata"]["error"] == "tracker_state_missing"


def test_script_mutates_caller_state_dict():
    script = _load_script()
    state = {}
    config = {"backend": "iou", "min_hits": 1}
    upstream = {"algo-1": {"detections": [{"box": [0, 0, 10, 10], "confidence": 0.9, "label": "car"}]}}
    first = script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=1)
    second = script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=2)
    assert "tracker" in state
    assert first["detections"][0]["track_id"] == second["detections"][0]["track_id"]


def test_script_without_upstream_returns_empty():
    script = _load_script()
    state = script.init({"backend": "iou"})
    result = script.process(_frame(), {"backend": "iou"}, state=state, upstream_results=None, frame_timestamp=1)
    assert result["detections"] == []


def test_script_without_timestamp():
    script = _load_script()
    state = script.init({"backend": "bytetrack", "min_hits": 1})
    upstream = {"algo-1": {"detections": [{"box": [0, 0, 10, 20], "confidence": 0.9, "label": "person"}]}}
    result = script.process(_frame(), {"backend": "bytetrack"}, state=state, upstream_results=upstream)
    assert result["detections"][0]["track_id"] >= 1
    assert result["metadata"]["backend"] == "bytetrack"


def test_center_distance_setting_is_available_without_a_counting_event():
    script = _load_script()
    field = script.SCRIPT_METADATA["config_schema"]["max_center_dist_ratio"]
    assert "visible_when" not in field
    assert "default" not in field

    tracking = {"backend": "bytetrack", "event": "none"}
    counting = {"backend": "bytetrack", "event": "line_count"}
    assert script.init(tracking)["tracker"].max_center_dist_ratio == 0.0
    assert script.init(counting)["tracker"].max_center_dist_ratio == 1.5
    assert script.init({**tracking, "max_center_dist_ratio": 1.0})["tracker"].max_center_dist_ratio == 1.0
    assert script.init({**counting, "max_center_dist_ratio": 0.0})["tracker"].max_center_dist_ratio == 0.0


def test_script_reid_backend_injects_embeddings_and_contract():
    script = _load_script()

    class FakeReIdBackend:
        def infer(self, _frame, boxes):
            assert len(boxes) == 1
            return {
                "details": [{"index": 0, "embedding": [1.0, 0.0]}],
                "metadata": {"model_contract": "osnet-test-v1"},
            }

        def cleanup(self):
            return None

    state = {
        "tracker": script.create_tracker("botsort_reid", min_hits=1),
        "backend": "botsort_reid",
        "identity_key": None,
        "event": script.init_event_state({}),
        "reid_backend": FakeReIdBackend(),
        "reid_error": None,
        "reid_contract": None,
        "tracking_session_id": "session-1",
        "camera_motion_frame": None,
    }
    upstream = {
        "detector": {"detections": [
            {"box": [0, 0, 10, 14], "confidence": 0.9, "label": "person"}
        ]}
    }
    result = script.process(
        _frame(), {"backend": "botsort_reid", "reid_min_box_height": 1},
        state=state, upstream_results=upstream, frame_rgb=_frame(), frame_timestamp=1,
    )
    detection = result["detections"][0]
    assert detection["attributes"]["reid_model_contract"] == "osnet-test-v1"
    assert "_reid_embedding" not in detection
    assert result["metadata"]["tracking_session_id"] == "session-1"


def test_script_reid_backend_degrades_without_model():
    script = _load_script()
    state = {
        "tracker": script.create_tracker("botsort_reid", min_hits=1),
        "backend": "botsort_reid",
        "identity_key": None,
        "event": script.init_event_state({}),
        "reid_backend": None,
        "reid_error": "runtime_unavailable:test",
        "reid_contract": None,
        "tracking_session_id": "session-2",
        "camera_motion_frame": None,
    }
    upstream = {
        "detector": {"detections": [
            {"box": [0, 0, 10, 14], "confidence": 0.9, "label": "person"}
        ]}
    }
    result = script.process(
        _frame(), {"backend": "botsort_reid"}, state=state,
        upstream_results=upstream, frame_rgb=_frame(), frame_timestamp=1,
    )
    assert result["detections"][0]["attributes"]["reid_status"] == "degraded"
    assert result["metadata"]["reid_degraded_reason"] == "runtime_unavailable:test"


def test_script_label_filter():
    script = _load_script()
    config = {"backend": "iou", "label_filter": "car", "min_hits": 1}
    state = script.init(config)
    upstream = {
        "algo-1": {
            "detections": [
                {"box": [0, 0, 10, 10], "confidence": 0.9, "label": "car"},
                {"box": [20, 0, 30, 10], "confidence": 0.9, "label": "person"},
            ]
        }
    }
    result = script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=1)
    assert len(result["detections"]) == 1
    assert result["detections"][0]["label"] == "car"


def test_script_resets_when_source_changes():
    script = _load_script()
    state = script.init({"backend": "iou", "min_hits": 1, "source_id": 1})
    upstream = {"algo-1": {"detections": [{"box": [0, 0, 10, 10], "confidence": 0.9, "label": "car"}]}}
    first = script.process(
        _frame(),
        {"backend": "iou", "source_id": 1},
        state=state,
        upstream_results=upstream,
        frame_width=20,
        frame_height=16,
        frame_timestamp=1,
    )
    second = script.process(
        _frame(),
        {"backend": "iou", "source_id": 2},
        state=state,
        upstream_results=upstream,
        frame_width=20,
        frame_height=16,
        frame_timestamp=2,
    )
    assert first["detections"][0]["track_id"] == 1
    assert second["detections"][0]["track_id"] == 1


def test_script_loiter_event_waits_for_dwell():
    script = _load_script()
    config = {"backend": "iou", "min_hits": 1, "event": "loiter", "min_dwell_seconds": 8}
    state = script.init(config)
    upstream = {
        "algo-1": {"detections": [{"box": [0, 0, 10, 10], "confidence": 0.9, "label": "person"}]}
    }
    early = script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=10)
    for timestamp in (12, 14, 16):
        script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=timestamp)
    ready = script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=18)
    assert early["detections"] == []
    assert len(ready["detections"]) == 1
    assert ready["detections"][0]["track_id"] == 1
    assert ready["detections"][0]["attributes"]["event"] == "loiter"
    assert ready["detections"][0]["attributes"]["dwell_seconds"] == 8
    assert ready["metadata"]["event"] == "loiter"


def test_script_loiter_event_uses_node_displace_limits():
    script = _load_script()
    config = {
        "backend": "iou",
        "min_hits": 1,
        "event": "loiter",
        "min_dwell_seconds": 2.5,
        "min_displace_px": 15,
        "max_displace_px": 80,
    }
    state = script.init(config)
    upstream = {"algo-1": {"detections": [{"box": [0, 0, 10, 10], "confidence": 0.9, "label": "person"}]}}
    result = script.process(_frame(), config, state=state, upstream_results=upstream, frame_timestamp=1)
    assert result["metadata"]["min_dwell_seconds"] == 2.5
    assert result["metadata"]["min_displace_px"] == 15
    assert result["metadata"]["max_displace_px"] == 80


def test_script_region_cross_uses_roi():
    script = _load_script()
    config = {
        "backend": "iou",
        "min_hits": 1,
        "match_iou": 0.1,
        "event": "region_cross",
        "cross_mode": "enter",
        "cross_direction": "left_to_right",
    }
    state = script.init(config)
    roi = [{"polygon": [[10, 0], [20, 0], [20, 16], [10, 16]], "name": "gate"}]
    left = {"algo-1": {"detections": [{"box": [4, 2, 12, 10], "confidence": 0.9, "label": "person"}]}}
    right = {"algo-1": {"detections": [{"box": [10, 2, 18, 10], "confidence": 0.9, "label": "person"}]}}
    script.process(
        _frame(), config, roi_regions=roi, state=state, upstream_results=left,
        frame_width=20, frame_height=16, frame_timestamp=1,
    )
    crossed = script.process(
        _frame(), config, roi_regions=roi, state=state, upstream_results=right,
        frame_width=20, frame_height=16, frame_timestamp=2,
    )
    assert len(crossed["detections"]) == 1
    assert crossed["detections"][0]["attributes"]["cross_mode"] == "enter"


def test_script_algorithm_passes_frame_timestamp():
    captured = {}

    def process_func(frame, frame_timestamp=None, **kwargs):
        captured["frame_timestamp"] = frame_timestamp
        return {"detections": []}

    algo = ScriptAlgorithm.__new__(ScriptAlgorithm)
    algo.config = {"source_id": 0}
    algo.process_func = process_func
    algo.executor = _FakeExecutor()
    algo.hook_manager = _FakeHookManager()
    algo.algorithm_id = None
    algo.script_state = None
    algo.script_path = "inline.py"
    algo._empty_detection_count = 0
    algo._last_empty_detection_log_at = 0.0
    algo.resolved_config = algo.config

    frame = np.zeros((8, 10, 3), dtype=np.uint8)
    algo.process(frame, frame_timestamp=123.5)
    assert captured["frame_timestamp"] == 123.5


def test_old_script_signature_ignores_frame_timestamp():
    captured = {}

    def process_func(frame, pixel_format=None, **kwargs):
        captured["kwargs"] = kwargs
        return {"detections": []}

    algo = ScriptAlgorithm.__new__(ScriptAlgorithm)
    algo.config = {"source_id": 0}
    algo.process_func = process_func
    algo.executor = _FakeExecutor()
    algo.hook_manager = _FakeHookManager()
    algo.algorithm_id = None
    algo.script_state = None
    algo.script_path = "inline.py"
    algo._empty_detection_count = 0
    algo._last_empty_detection_log_at = 0.0
    algo.resolved_config = algo.config

    frame = np.zeros((8, 10, 3), dtype=np.uint8)
    result = algo.process(frame, frame_timestamp=99)
    assert result["detections"] == []
    assert "frame_timestamp" not in captured["kwargs"]


def test_script_reid_skips_low_score_and_respects_label_filter_and_emits_telemetry():
    script = _load_script()
    seen_boxes = []

    class FakeReIdBackend:
        def infer(self, _frame, boxes):
            seen_boxes.append(list(boxes))
            return {
                "details": [{"index": 0, "embedding": [1.0, 0.0]}],
                "metadata": {"model_contract": "osnet-v2", "inference_time_ms": 6.5},
            }

        def cleanup(self):
            return None

    state = {
        "tracker": script.create_tracker(
            "botsort_reid", min_hits=1, track_high_thresh=0.5, label_filter=["pedestrian"],
        ),
        "backend": "botsort_reid",
        "identity_key": None,
        "event": script.init_event_state({}),
        "reid_backend": FakeReIdBackend(),
        "reid_error": None,
        "reid_contract": None,
        "tracking_session_id": "session-telemetry",
        "camera_motion_frame": None,
    }
    upstream = {
        "detector": {"detections": [
            {"box": [0, 0, 20, 60], "confidence": 0.9, "label": "pedestrian"},
            {"box": [30, 0, 50, 60], "confidence": 0.25, "label": "pedestrian"},
            {"box": [60, 0, 80, 60], "confidence": 0.95, "label": "car"},
        ]}
    }
    result = script.process(
        _frame(),
        {"backend": "botsort_reid", "label_filter": "pedestrian", "track_high_thresh": 0.5},
        state=state,
        upstream_results=upstream,
        frame_rgb=_frame(),
        frame_timestamp=1.0,
    )
    # Only the high-score pedestrian box should be sent to ReID inference.
    assert seen_boxes == [[[0, 0, 20, 60]]]
    telemetry = result["metadata"]["reid_telemetry"]
    assert telemetry["reid_candidates"] == 1
    assert telemetry["reid_extracted"] == 1
    assert telemetry["reid_inference_ms"] == 6.5
    assert telemetry["degraded"] is False
    assert telemetry["new_tracks"] == 1
    assert "_reid_embedding" not in result["detections"][0]


def test_script_reid_retries_transient_init_failure_with_backoff(monkeypatch):
    script = _load_script()
    attempts = {"count": 0}

    class FakeReIdBackend:
        def infer(self, _frame, boxes):
            return {
                "details": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(boxes))],
                "metadata": {"model_contract": "osnet-recovered"},
            }

        def cleanup(self):
            return None

    def fake_init_reid(_config):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return None, "runtime_unavailable:ConnectionRefusedError:starting", None, None
        return FakeReIdBackend(), None, "osnet-recovered", 0.78

    monkeypatch.setattr(script, "_init_reid_backend", fake_init_reid)
    config = {"backend": "botsort_reid", "reid_model_bundle_id": 7, "min_hits": 1}
    state = script.init(config)
    assert state["reid_backend"] is None
    assert attempts["count"] == 1

    upstream = {"det": {"detections": [{"box": [0, 0, 20, 60], "confidence": 0.9, "label": "person"}]}}
    # Before backoff expires, stays degraded without retrying.
    first = script.process(_frame(), config, state=state, upstream_results=upstream, frame_rgb=_frame(), frame_timestamp=1.0)
    assert first["metadata"]["reid_degraded_reason"] is not None
    assert attempts["count"] == 1

    # Simulate backoff elapsed -> retries and recovers automatically.
    state["reid_next_retry_ts"] = 0.0
    second = script.process(_frame(), config, state=state, upstream_results=upstream, frame_rgb=_frame(), frame_timestamp=2.0)
    assert attempts["count"] == 2
    assert second["metadata"]["reid_degraded_reason"] is None
    assert second["metadata"]["reid_model_contract"] == "osnet-recovered"
    assert state["tracker"].appearance_threshold == 0.78

