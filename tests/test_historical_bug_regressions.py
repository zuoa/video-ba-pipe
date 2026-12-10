"""Automated regression & randomized property tests for historically fixed critical bugs.

Each test references the historical bug-fix commit hash and encodes the exact
failure mode + generalized property invariants so regressions cannot recur.
"""

from __future__ import annotations

import ast
import math
import os
import random
import re
import types
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Bug #1 (b68a52a): Daily peak occupancy must preserve within-hour highs,
# batch simultaneous timestamps, stay non-negative, and be monotone in cutoff.
# ---------------------------------------------------------------------------
def _oracle_daily_peak(events, day_start: float, end: float):
    """Exact reference computation over raw (occurred_at, direction) events."""
    by_ts = defaultdict(int)
    for ts, direction in events:
        if day_start <= ts < end:
            by_ts[ts] += 1 if direction == "in" else -1
    running = 0
    peak = 0
    for ts in sorted(by_ts):
        running += by_ts[ts]
        if running > peak:
            peak = running
    return peak


def test_bug_b68a52a_peak_occupancy_property_oracle_and_monotonicity(tmp_path):
    from peewee import SqliteDatabase
    from app.core.database_models import PeopleCrossingEvent, VideoSource, Workflow
    from app.core.people_counting import _summarize_peak_occupancy, bucket_start_for

    test_db = SqliteDatabase(str(tmp_path / "peak.db"))
    models = [VideoSource, Workflow, PeopleCrossingEvent]
    old_dbs = {m: m._meta.database for m in models}
    try:
        test_db.bind(models)
        test_db.connect()
        test_db.create_tables(models)

        now = datetime(2026, 6, 15, 12, 0, 0)
        src = VideoSource.create(
            name="c", source_code="c", source_url="rtsp://1",
            source_decode_width=640, source_decode_height=360, source_fps=10, status="RUNNING",
        )
        wf = Workflow.create(name="w", data_json="{}", created_at=now, updated_at=now)

        rng = random.Random(20261210)
        day_start = bucket_start_for(1_700_000_000.0)
        hour = 3600

        for trial in range(25):
            PeopleCrossingEvent.delete().execute()
            n_events = rng.randint(0, 60)
            events = []
            rows = []
            for idx in range(n_events):
                h = rng.randint(0, 4)
                offset = rng.choice([0, 10, 10, 120, 600, 1800, 3599])
                ts = float(day_start + h * hour + offset)
                direction = rng.choice(["in", "out"])
                events.append((ts, direction))
                rows.append({
                    "event_id": f"e_{trial}_{idx}",
                    "workflow": wf.id,
                    "source_id": src.id,
                    "node_id": "n1",
                    "gate_id": "g1",
                    "gate_name": "门1",
                    "direction": direction,
                    "occurred_at": ts,
                    "tracking_session_id": "sess_1",
                    "track_id": idx + 1,
                })
            if rows:
                PeopleCrossingEvent.insert_many(rows).execute()

            prev_peak = 0
            for cutoff_h in range(1, 6):
                end = float(day_start + cutoff_h * hour)
                counts = defaultdict(lambda: {"in_count": 0, "out_count": 0})
                for ts, direction in events:
                    if day_start <= ts < end:
                        b = bucket_start_for(ts)
                        counts[b]["in_count" if direction == "in" else "out_count"] += 1

                result = _summarize_peak_occupancy(
                    PeopleCrossingEvent, [wf.id], day_start, end, counts
                )
                expected = _oracle_daily_peak(events, day_start, end)
                assert result["count"] == expected, f"trial={trial}, cutoff_h={cutoff_h}"
                assert result["count"] >= 0
                assert result["count"] >= prev_peak
                assert result["details_incomplete"] is False
                if result["count"] == 0:
                    assert result["hour_start"] is None
                prev_peak = result["count"]
    finally:
        test_db.close()
        for m, old_db in old_dbs.items():
            m._meta.database = old_db


def test_bug_b68a52a_simultaneous_in_out_does_not_inflate_peak(tmp_path):
    from peewee import SqliteDatabase
    from app.core.database_models import PeopleCrossingEvent, VideoSource, Workflow
    from app.core.people_counting import _summarize_peak_occupancy, bucket_start_for

    test_db = SqliteDatabase(str(tmp_path / "peak_sim.db"))
    models = [VideoSource, Workflow, PeopleCrossingEvent]
    old_dbs = {m: m._meta.database for m in models}
    try:
        test_db.bind(models)
        test_db.connect()
        test_db.create_tables(models)

        now = datetime(2026, 6, 15, 12, 0, 0)
        src = VideoSource.create(
            name="c", source_code="c", source_url="rtsp://1",
            source_decode_width=640, source_decode_height=360, source_fps=10, status="RUNNING",
        )
        wf = Workflow.create(name="w", data_json="{}", created_at=now, updated_at=now)
        day_start = bucket_start_for(1_700_000_000.0)
        ts = float(day_start + 300)
        PeopleCrossingEvent.insert_many([
            {"event_id": "s1", "workflow": wf.id, "source_id": src.id, "node_id": "n1", "gate_id": "g1", "gate_name": "门1", "direction": "in", "occurred_at": ts, "tracking_session_id": "sess_1", "track_id": 1},
            {"event_id": "s2", "workflow": wf.id, "source_id": src.id, "node_id": "n1", "gate_id": "g1", "gate_name": "门1", "direction": "out", "occurred_at": ts, "tracking_session_id": "sess_1", "track_id": 2},
        ]).execute()

        counts = {day_start: {"in_count": 1, "out_count": 1}}
        result = _summarize_peak_occupancy(
            PeopleCrossingEvent, [wf.id], day_start, float(day_start + 3600), counts
        )
        assert result["count"] == 0
        assert result["hour_start"] is None
    finally:
        test_db.close()
        for m, old_db in old_dbs.items():
            m._meta.database = old_db


# ---------------------------------------------------------------------------
# Bug #3 (8012ace): Duplicate dict keys in SCRIPT_METADATA['config_schema']
# silently overwrote ByteTrack tuning settings.
# ---------------------------------------------------------------------------
def _find_duplicate_dict_keys(node: ast.AST, path: str = "") -> list[str]:
    duplicates = []
    if isinstance(node, ast.Dict):
        seen = set()
        for key in node.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, (str, int, float, bool)):
                if key.value in seen:
                    duplicates.append(f"{path}:{key.lineno}: duplicate key {key.value!r}")
                seen.add(key.value)
    for child in ast.iter_child_nodes(node):
        duplicates.extend(_find_duplicate_dict_keys(child, path))
    return duplicates


def test_bug_8012ace_no_duplicate_dict_keys_in_script_templates():
    templates_dir = PROJECT_ROOT / "app" / "user_scripts" / "templates"
    template_files = sorted(templates_dir.glob("*.py"))
    assert template_files, "Expected user script templates to exist"
    all_dups = []
    for path in template_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "SCRIPT_METADATA":
                        all_dups.extend(_find_duplicate_dict_keys(stmt.value, str(path.name)))
    assert all_dups == [], f"Duplicate keys found in SCRIPT_METADATA: {all_dups}"


# ---------------------------------------------------------------------------
# Bug #4 (52685a9): Default label template & multi-model merge keying
# ---------------------------------------------------------------------------
def test_bug_52685a9_multimodel_merge_preserves_n_models_sharing_same_label():
    from app.user_scripts.templates.yolo_detector import find_multimodel_groups

    class FakeBox:
        def __init__(self, row):
            self.xyxy = np.array([row[:4]], dtype=np.float32)
            self.conf = np.array([row[4]], dtype=np.float32)
            self.cls = np.array([row[5]], dtype=np.float32)

    # 4 distinct models all using the same default label_name '{class}'
    stages_results = {}
    for model_idx in range(4):
        row = [100.0 + model_idx * 2, 100.0, 220.0 + model_idx * 2, 260.0, 0.8 + 0.02 * model_idx, 0.0]
        stages_results[model_idx] = {
            "result": types.SimpleNamespace(boxes=[FakeBox(row)], names={0: "person"}),
            "model_config": {
                "name": f"model_{model_idx}",
                "label_name": "{class}",
                "label_color": "#FF0000",
            },
        }

    groups = find_multimodel_groups(stages_results, iou_threshold=0.5)
    assert len(groups) == 1
    assert len(groups[0]) == 4


# ---------------------------------------------------------------------------
# Bug #5 (44e261e & d3e0e54): Database migration order & PostgreSQL DDL compat
# ---------------------------------------------------------------------------
def test_bug_44e261e_d3e0e54_no_sqlite_only_datetime_alter_ddl_and_reid_migration(tmp_path):
    setup_src = (PROJECT_ROOT / "app" / "setup_database.py").read_text(encoding="utf-8")
    # Ensure no raw ALTER TABLE ... ADD COLUMN ... DATETIME DDL (breaks PostgreSQL)
    bad_ddl = re.findall(r"ALTER\s+TABLE[^\n]*ADD\s+COLUMN[^\n]*\bDATETIME\b", setup_src, re.IGNORECASE)
    assert bad_ddl == [], f"Found PostgreSQL-incompatible DATETIME ALTER DDL: {bad_ddl}"

    # Verify Alert.Meta.indexes columns exist in Alert fields & legacy Alert migration adds created_by before index
    from peewee import SqliteDatabase
    import app.setup_database as setup_mod
    from app.core.database_models import Alert

    db_file = tmp_path / "legacy_alert.db"
    test_db = SqliteDatabase(str(db_file))
    old_db = setup_mod.db
    old_alert_db = Alert._meta.database
    try:
        test_db.connect()
        # Simulate legacy alert table missing `created_by`
        test_db.execute_sql(
            """
            CREATE TABLE alert (
                id INTEGER PRIMARY KEY,
                video_source_id INTEGER NOT NULL,
                workflow_id INTEGER,
                alert_time DATETIME NOT NULL,
                alert_type VARCHAR(255) NOT NULL,
                alert_level VARCHAR(255) NOT NULL DEFAULT 'info'
            )
            """
        )
        setup_mod.db = test_db
        Alert._meta.database = test_db
        setup_mod._ensure_text_column(Alert._meta.table_name, "created_by", "admin")
        setup_mod._ensure_alert_indexes()
        # Idempotent second call must also succeed cleanly
        setup_mod._ensure_alert_indexes()
        cols = {c.name for c in test_db.get_columns("alert")}
        assert "created_by" in cols
        idx_cols = {tuple(idx.columns) for idx in test_db.get_indexes("alert")}
        assert ("alert_time",) in idx_cols
        assert ("created_by", "alert_time") in idx_cols
    finally:
        setup_mod.db = old_db
        Alert._meta.database = old_alert_db
        test_db.close()


# ---------------------------------------------------------------------------
# Bug #6 (65c52b5): ReID _l2_normalize NaN/Inf/overflow/near-zero & OSNet-AIN
# ---------------------------------------------------------------------------
def test_bug_65c52b5_reid_l2_normalize_rejects_invalid_and_preserves_unit_norm():
    from app.core.reid_inference import ReIdInferenceError, _l2_normalize

    with pytest.raises(ReIdInferenceError, match="NaN/Inf"):
        _l2_normalize(np.array([1.0, float("nan"), 0.0], dtype=np.float32))
    with pytest.raises(ReIdInferenceError, match="NaN/Inf"):
        _l2_normalize(np.array([float("inf"), 1.0], dtype=np.float32))
    with pytest.raises(ReIdInferenceError, match="NaN/Inf"):
        _l2_normalize(np.array([float("-inf"), 1.0], dtype=np.float32))
    # Giant finite float32 vector whose L2 norm overflows float32 to +inf
    with pytest.raises(ReIdInferenceError):
        _l2_normalize(np.array([1e25, 1e25], dtype=np.float32))
    with pytest.raises(ReIdInferenceError):
        _l2_normalize(np.array([1e-20, 0.0], dtype=np.float32))

    # Property test: 200 random finite vectors produce finite unit-norm aligned vectors
    rng = np.random.default_rng(65)
    for _ in range(200):
        vec = rng.standard_normal(512).astype(np.float32) * float(rng.uniform(1e-3, 1e4))
        unit = _l2_normalize(vec)
        assert np.all(np.isfinite(unit))
        assert abs(float(np.linalg.norm(unit)) - 1.0) < 1e-5
        assert float(np.dot(vec / np.linalg.norm(vec), unit)) > 0.9999


def test_bug_65c52b5_relu_maxpool_commutativity_property():
    """Verify mathematical invariant behind OSNet-AIN stem rewrite: max(relu(x)) == relu(max(x))."""
    rng = np.random.default_rng(66)
    for _ in range(100):
        x = rng.standard_normal((16, 4, 4)).astype(np.float32)
        lhs = np.max(np.maximum(x, 0.0), axis=(1, 2))
        rhs = np.maximum(np.max(x, axis=(1, 2)), 0.0)
        np.testing.assert_allclose(lhs, rhs, rtol=0.0, atol=0.0)


# ---------------------------------------------------------------------------
# Bug #8 (6662881): Alert query ISO timestamp normalization & filter hardening
# ---------------------------------------------------------------------------
def test_bug_6662881_parse_iso_datetime_always_naive_and_blocks_owner_injection():
    from app.core.alert_query import parse_alert_filters, parse_iso_datetime

    samples = [
        "2026-06-15T08:30:00Z",
        "2026-06-15T08:30:00z",
        "2026-06-15T16:30:00+08:00",
        "2026-06-15T03:30:00-05:00",
        "2026-06-15 16:30:00",
    ]
    parsed = [parse_iso_datetime(s) for s in samples]
    for dt in parsed:
        assert dt is not None
        assert dt.tzinfo is None  # invariant: always naive local datetime
    # All four timezone-aware representations refer to the exact same instant
    assert parsed[0] == parsed[1] == parsed[2] == parsed[3]
    assert parse_iso_datetime("not-a-date") is None
    assert parse_iso_datetime("") is None

    # Client cannot inject 'owner' filter via query params
    filters = parse_alert_filters({"owner": "victim", "alert_type": "person", "level": "warning"})
    assert "owner" not in filters
    assert filters.get("alert_type") == "person"


# ---------------------------------------------------------------------------
# Bug #9 (65ecb01) & #15 (77b53ff): Ultralytics RGB->BGR in infer_batch &
# real import error surfacing
# ---------------------------------------------------------------------------
def test_bug_65ecb01_ultralytics_infer_batch_converts_rgb_to_bgr_without_mutating():
    from app.user_scripts.common.yolo_backends import UltralyticsBackend

    seen_frames = []

    class FakeEmptyBoxes:
        data = np.empty((0, 6), dtype=np.float32)

    class FakeModel:
        names = {0: "person"}

        def predict(self, source, **kwargs):
            for frame in source:
                seen_frames.append(frame.copy())
            return [types.SimpleNamespace(boxes=FakeEmptyBoxes(), names={0: "person"}) for _ in source]

    backend = object.__new__(UltralyticsBackend)
    backend.model = FakeModel()
    backend.config = {"confidence": 0.25, "nms_iou": 0.7}
    backend.classes = {0: "person"}
    backend.input_width = 640
    backend.input_height = 640

    rgb1 = np.zeros((16, 16, 3), dtype=np.uint8)
    rgb1[:, :, 0] = 200  # R
    rgb1[:, :, 1] = 100  # G
    rgb1[:, :, 2] = 50   # B
    rgb2 = rgb1.copy()
    rgb1_before = rgb1.copy()

    backend.infer_batch([rgb1, rgb2], [backend.config, backend.config])
    assert len(seen_frames) == 2
    # Must have swapped R and B -> BGR = (50, 100, 200)
    assert tuple(seen_frames[0][0, 0]) == (50, 100, 200)
    assert tuple(seen_frames[1][0, 0]) == (50, 100, 200)
    # Caller input frames must never be mutated
    np.testing.assert_array_equal(rgb1, rgb1_before)


def test_bug_77b53ff_ultralytics_import_error_surfaces_root_cause(monkeypatch):
    import app.user_scripts.common.yolo_backends as yb

    root_exc = OSError("libcudnn.so.9: cannot open shared object file")
    monkeypatch.setattr(yb, "_load_ultralytics", lambda: None)
    monkeypatch.setattr(yb, "ULTRALYTICS_IMPORT_ERROR", root_exc)
    monkeypatch.setattr(yb, "_SHARED_INFERENCE_CLIENT_MODE", False)

    with pytest.raises(ImportError) as exc_info:
        yb.UltralyticsBackend("dummy.pt", {}, {})
    assert exc_info.value.__cause__ is root_exc
    assert "libcudnn.so.9" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Bug #11 (25719b9): Multi-workflow alert image filenames must include _wf{id}
# so concurrent alerts on the same video_source at the same ms never collide.
# ---------------------------------------------------------------------------
def test_bug_25719b9_alert_image_filenames_include_workflow_id():
    src = (PROJECT_ROOT / "app" / "core" / "workflow_executor.py").read_text(encoding="utf-8")
    # Both main alert image and window_detection image patterns must include _wf{self.workflow_id}
    assert "_wf{self.workflow_id}" in src
    wf_filename_matches = re.findall(r"_wf\{self\.workflow_id\}", src)
    assert len(wf_filename_matches) >= 2


# ---------------------------------------------------------------------------
# Bug #12 (cef6f2d): _sync_single_model_confidence property test
# ---------------------------------------------------------------------------
def test_bug_cef6f2d_confidence_sync_properties():
    from app.core.workflow_executor import WorkflowExecutor

    rng = random.Random(120)
    for _ in range(150):
        node_conf = rng.choice([-2.0, 0.0, 0.15, 0.45, 0.85, 1.0, 2.5, "0.35", "bad", None])
        model_conf = rng.choice([-1.0, 0.0, 0.2, 0.6, 0.9, 1.5, None])
        override = rng.choice([True, False])

        orig_cfg = {
            "confidence": node_conf,
            "confidence_override_enabled": override,
            "models": [{"name": "m1", "confidence": model_conf}],
        }
        snapshot = {
            "confidence": orig_cfg["confidence"],
            "confidence_override_enabled": orig_cfg["confidence_override_enabled"],
            "models": [dict(orig_cfg["models"][0])],
        }
        ex = object.__new__(WorkflowExecutor)
        ex.workflow_id = 1
        synced, eff = ex._sync_single_model_confidence(orig_cfg)
        # Input dict must not be mutated
        assert orig_cfg == snapshot

        if eff is not None:
            assert 0.0 <= eff <= 1.0
            assert synced["confidence"] == eff
            assert synced["models"][0]["confidence"] == eff

        # Specifically verify override=True can lower below model_conf
        if override and isinstance(node_conf, (int, float)) and 0.0 <= node_conf <= 1.0:
            assert eff == pytest.approx(float(node_conf))
        # And override=False preserves legacy max(node_conf, model_conf)
        if (
            not override
            and isinstance(node_conf, (int, float))
            and isinstance(model_conf, (int, float))
            and 0.0 <= node_conf <= 1.0
            and 0.0 <= model_conf <= 1.0
        ):
            assert eff == pytest.approx(max(float(node_conf), float(model_conf)))


# ---------------------------------------------------------------------------
# Bug #13 (770ed07): RabbitMQ config must fail CLOSED (enabled=False) on
# missing row, corrupt JSON, or DB error — even if env RABBITMQ_ENABLED=true.
# ---------------------------------------------------------------------------
def test_bug_770ed07_rabbitmq_config_fails_closed(monkeypatch):
    import app.core.rabbitmq_config as rmq_mod

    monkeypatch.setenv("RABBITMQ_ENABLED", "true")

    # 1. Missing DB row
    monkeypatch.setattr(rmq_mod.SystemSetting, "get_or_none", staticmethod(lambda *a, **kw: None))
    assert rmq_mod.get_rabbitmq_config().enabled is False

    # 2. Corrupt JSON in DB
    bad_row = types.SimpleNamespace(value="{not valid json")
    monkeypatch.setattr(rmq_mod.SystemSetting, "get_or_none", staticmethod(lambda *a, **kw: bad_row))
    assert rmq_mod.get_rabbitmq_config().enabled is False

    # 3. DB operational error
    def _boom(*a, **kw):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(rmq_mod.SystemSetting, "get_or_none", staticmethod(_boom))
    assert rmq_mod.get_rabbitmq_config().enabled is False


# ---------------------------------------------------------------------------
# Bug #14 (9268fe6 & 44fc47b): Jetson silent stall watchdog & streamer
# 5-second error log throttling.
# ---------------------------------------------------------------------------
def test_bug_9268fe6_jetson_decode_watchdog_stall_and_fatal(monkeypatch):
    import app.core.decoder.jetson as jetson_mod

    now = [100.0]
    monkeypatch.setattr(jetson_mod.time, "monotonic", lambda: now[0])

    decoder = object.__new__(jetson_mod.JetsonGStreamerDecoder)
    decoder._running = True
    decoder.appsrc = object()
    decoder.source_code = "cam_test"
    decoder.bytes_processed = 1000
    decoder.frames_decoded = 0
    decoder.frames_dropped = 0
    decoder.errors = 0
    decoder.status = jetson_mod.DecoderStatus.DECODING
    decoder._watchdog_bytes_baseline = 0
    decoder._watchdog_frames_baseline = 0
    decoder._stall_started_at = None
    decoder._consecutive_stall_restarts = 0
    decoder._pipeline_error = None
    decoder._pipeline_error_recoverable = True
    decoder._fatal_error = None
    restarts = []

    def _fake_restart():
        if decoder._fatal_error is not None:
            return False
        restarts.append(1)
        decoder._pipeline_error = None
        return True

    decoder._try_restart_pipeline = _fake_restart

    # First check starts stall timer when bytes advance without frames
    decoder._check_decode_watchdog()
    assert restarts == []
    assert decoder._stall_started_at == 100.0

    # Before 10s: no restart
    now[0] = 109.5
    decoder.bytes_processed = 2000
    decoder._check_decode_watchdog()
    assert restarts == []

    # Progress resets stall timer and consecutive restarts
    decoder.frames_decoded = 1
    decoder._check_decode_watchdog()
    assert decoder._stall_started_at is None
    assert decoder._consecutive_stall_restarts == 0

    # If bytes stop advancing (upstream silent), watchdog must NOT blame decoder
    now[0] = 150.0
    decoder._check_decode_watchdog()
    assert restarts == []

    # 3 consecutive stalls of >=10s each -> fatal_error raised on 3rd
    for cycle in range(2):
        now[0] += 1.0
        decoder.bytes_processed += 1000
        decoder._check_decode_watchdog()  # starts timer
        now[0] += 10.5
        decoder.bytes_processed += 1000
        decoder._check_decode_watchdog()  # triggers restart
    assert len(restarts) == 2
    assert decoder._consecutive_stall_restarts == 2
    assert decoder.fatal_error is None

    now[0] += 1.0
    decoder.bytes_processed += 1000
    decoder._check_decode_watchdog()  # starts 3rd stall timer
    now[0] += 10.5
    decoder.bytes_processed += 1000
    with pytest.raises(RuntimeError):
        decoder._check_decode_watchdog()
    assert decoder.fatal_error is not None


def test_bug_44fc47b_streamer_dispatch_packet_throttles_error_logs(monkeypatch):
    import app.core.streamer as streamer_mod

    now = [10.0]
    monkeypatch.setattr(streamer_mod.time, "monotonic", lambda: now[0])
    error_logs = []
    monkeypatch.setattr(streamer_mod.logger, "error", lambda msg, *a, **kw: error_logs.append(str(msg)))

    class DummyStreamer(streamer_mod.BaseStreamer):
        def _build_command(self):
            return ["echo"]

        def start(self, packet_handler):
            pass

        def stop(self):
            pass

    s = DummyStreamer("rtsp://example/stream", "h264")

    def failing_handler(_pkt):
        raise ValueError("bad nal unit")

    s._handlers.append(failing_handler)

    # 50 failing packets within 1 second -> only 1 error logged
    for i in range(50):
        now[0] = 10.0 + i * 0.01
        s._distribute_packet(b"\x00\x00\x01")
    assert len(error_logs) == 1

    # After 5+ seconds, next error logs with suppressed count
    now[0] = 16.0
    s._distribute_packet(b"\x00\x00\x01")
    assert len(error_logs) == 2
    assert "49" in error_logs[1]


# ---------------------------------------------------------------------------
# Bug #15 (647fbab & 60c4cf4): InferenceAdmissionController & OomCircuitBreaker
# ---------------------------------------------------------------------------
def test_bug_647fbab_60c4cf4_inference_budget_and_oom_breaker_invariants():
    from app.core.inference_budget import InferenceAdmissionController, MemorySnapshot, OomCircuitBreaker

    ctrl = InferenceAdmissionController(
        enabled=True,
        reserve_mb=512,
        reserve_percent=10.0,
        default_new_model_mb=256,
        margin_percent=15.0,
        memory_reader=lambda: MemorySnapshot(total_mb=8192.0, available_mb=4096.0, swap_used_mb=0.0),
    )
    # Non-integer logical model IDs like "face-bundle:1" must never crash
    ctrl.update_observed_model_pss("face-bundle:1", 256.0)
    ctrl.update_observed_model_pss(None, 256.0)
    ctrl.update_observed_model_pss(10, -5.0)
    ctrl.update_observed_model_pss(10, 128.0)
    ctrl.update_observed_model_pss(10, 64.0)  # must be monotone non-decreasing
    assert ctrl.observed_model_pss_mb[10] == 128.0

    # OOM circuit breaker backoff monotonicity, circuit open, & stable reset
    clock = [100.0]
    breaker = OomCircuitBreaker(
        enabled=True,
        failure_threshold=3,
        open_seconds=60.0,
        stable_reset_seconds=120.0,
        backoff_cap_seconds=120.0,
        time_func=lambda: clock[0],
    )
    s1 = breaker.record_oom(1)
    b1 = s1.next_retry_at - clock[0]
    clock[0] = 120.0
    s2 = breaker.record_oom(1)
    b2 = s2.next_retry_at - clock[0]
    clock[0] = 160.0
    s3 = breaker.record_oom(1)
    assert b1 <= b2
    assert s3.circuit_open_until > clock[0]
    ok, reason, _ = breaker.can_start(1)
    assert ok is False
    # After stable_reset_seconds elapsed, circuit resets cleanly
    clock[0] = 300.0
    ok2, reason2, _ = breaker.can_start(1)
    assert ok2 is True and reason2 == "stable_reset"
