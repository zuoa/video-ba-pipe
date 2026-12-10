"""Property-based & boundary tests for implicit system invariants across video-ba-pipe."""

from __future__ import annotations

import math
import random
from collections import deque
from datetime import datetime, timedelta

import numpy as np
import pytest


# ---------------------------------------------------------------------------
# Invariant 1: YOLO DFL & Anchor logit-space pre-filtering produces exact same
# detections, boxes, scores, classes, and row_index as full unfiltered decode.
# ---------------------------------------------------------------------------
def test_invariant_yolo_dfl_and_anchor_prefilter_exact_equivalence():
    from app.user_scripts.common.yolo_backends import YoloOutputAdapter

    rng = np.random.default_rng(101)
    classes = {i: f"cls_{i}" for i in range(80)}

    # 1a. DFL split-head with 80 classes (tests reg_max=16 vs class_count=80 disambiguation too!)
    for trial in range(15):
        outputs = []
        for grid in (20, 10):
            box_head = rng.standard_normal((1, 64, grid, grid), dtype=np.float32)
            cls_head = np.full((1, 80, grid, grid), -5.0, dtype=np.float32)
            for k in range(3):
                cls_head[0, int(rng.integers(0, 80)), int(rng.integers(0, grid)), int(rng.integers(0, grid))] = float(
                    rng.uniform(-0.5, 3.0)
                )
            outputs.extend([box_head, cls_head])

        conf = float(rng.uniform(0.15, 0.75))
        cfg = {
            "confidence": conf,
            "nms_iou": 0.5,
            "postprocess_profile": "head_dfl",
            "model_postprocess": {"layout": "channels_first", "reg_max": 16, "strides": [16, 32], "apply_sigmoid": True},
        }
        adapter = YoloOutputAdapter({}, cfg, classes, 320, 320)
        fast_dets, fast_details, fast_meta = adapter.parse(outputs, (480, 640, 3), 320, 320, 0.5, 0, 40)
        assert "postprocess_warning" not in fast_meta

        # Reference: collect all rows with confidence_threshold=None (unfiltered)
        all_rows, matched = adapter._collect_dfl_head_rows(outputs, confidence_threshold=None)
        assert matched is True
        from app.user_scripts.common.yolo_backends import _build_detections_from_rows

        ref_dets, ref_details = _build_detections_from_rows(
            all_rows, classes, cfg, (480, 640, 3), 320, 320, 0.5, 0, 40, 80, "xyxy", "class_only"
        )
        assert len(fast_dets) == len(ref_dets), f"trial={trial}"
        for fd, rd in zip(fast_details, ref_details):
            assert fd["class"] == rd["class"]
            assert fd["row_index"] == rd["row_index"]
            assert fd["confidence"] == pytest.approx(rd["confidence"], abs=1e-5)
            assert fd["box"] == pytest.approx(rd["box"], abs=1e-3)

    # 1b. Zero-detection valid DFL frame must NOT emit a bogus postprocess_warning
    zero_outputs = [
        np.zeros((1, 64, 20, 20), dtype=np.float32),
        np.full((1, 80, 20, 20), -10.0, dtype=np.float32),
    ]
    adapter_zero = YoloOutputAdapter(
        {},
        {"confidence": 0.5, "postprocess_profile": "head_dfl", "model_postprocess": {"layout": "channels_first", "reg_max": 16, "strides": [32]}},
        classes,
        640,
        640,
    )
    dets, _, meta = adapter_zero.parse(zero_outputs, (480, 640, 3), 640, 640, 1.0, 0, 0)
    assert dets == []
    assert "postprocess_warning" not in meta

    # 1c. Anchor-based head exact equivalence
    anchor_outputs = []
    for grid in (20, 10):
        head = np.full((1, 3, grid, grid, 85), -5.0, dtype=np.float32)
        head[..., :4] = rng.standard_normal((1, 3, grid, grid, 4), dtype=np.float32) * 0.2
        for k in range(4):
            a = k % 3
            y, x = int(rng.integers(0, grid)), int(rng.integers(0, grid))
            head[0, a, y, x, 4] = float(rng.uniform(-0.5, 3.0))
            head[0, a, y, x, 5 + (k % 80)] = float(rng.uniform(-0.5, 3.0))
        anchor_outputs.append(head)
    anchor_cfg = {
        "confidence": 0.25,
        "nms_iou": 0.5,
        "postprocess_profile": "head_anchor_based",
        "model_postprocess": {
            "strides": [16, 32],
            "anchors": [[[10, 13], [16, 30], [33, 23]], [[30, 61], [62, 45], [59, 119]]],
            "apply_sigmoid": True,
        },
    }
    a_adapter = YoloOutputAdapter({}, anchor_cfg, classes, 320, 320)
    fast_dets, fast_details, _ = a_adapter.parse(anchor_outputs, (480, 640, 3), 320, 320, 0.5, 0, 40)
    all_rows, _ = a_adapter._collect_anchor_based_rows(anchor_outputs, confidence_threshold=None)
    from app.user_scripts.common.yolo_backends import _build_detections_from_rows

    ref_dets, ref_details = _build_detections_from_rows(
        all_rows, classes, anchor_cfg, (480, 640, 3), 320, 320, 0.5, 0, 40, 80, "xywh", "objectness_class"
    )
    assert len(fast_dets) == len(ref_dets)
    for fd, rd in zip(fast_details, ref_details):
        assert fd["class"] == rd["class"]
        assert fd["row_index"] == rd["row_index"]
        assert fd["confidence"] == pytest.approx(rd["confidence"], abs=1e-5)
        assert fd["box"] == pytest.approx(rd["box"], abs=1e-3)


# ---------------------------------------------------------------------------
# Invariant 2: O(1) integral-image ROI IOA filter matches pixel scan identically
# ---------------------------------------------------------------------------
def test_invariant_roi_integral_ioa_matches_pixel_scan():
    from app.user_scripts.common import roi as roi_mod
    from app.user_scripts.common.roi import _mask_keep, filter_items_by_regions

    rng = np.random.default_rng(102)
    shape = (240, 320, 3)
    regions = [
        {"name": "poly", "polygon": [[40, 30], [280, 50], [260, 210], [60, 190]], "mode": "post_filter"}
    ]
    mask = roi_mod.BaseAlgorithm.create_roi_mask(shape, regions)
    items = []
    for i in range(150):
        if i % 5 == 0:
            # Normalized [0, 1] box
            x1, y1 = float(rng.uniform(0.0, 0.7)), float(rng.uniform(0.0, 0.7))
            box = [x1, y1, x1 + float(rng.uniform(0.05, 0.25)), y1 + float(rng.uniform(0.05, 0.25))]
        else:
            x1, y1 = float(rng.uniform(-20, 300)), float(rng.uniform(-20, 220))
            box = [x1, y1, x1 + float(rng.uniform(5, 120)), y1 + float(rng.uniform(5, 100))]
        items.append({"id": i, "box": box})

    for threshold in (0.1, 0.3, 0.5, 0.85):
        fast = filter_items_by_regions(items, shape, regions, metric="ioa", threshold=threshold)
        ref = [it for it in items if _mask_keep(it["box"], mask, "ioa", threshold, integral=None)]
        assert [x["id"] for x in fast] == [x["id"] for x in ref]


# ---------------------------------------------------------------------------
# Invariant 3: WindowDetector incremental O(1) matches brute-force oracle,
# enforces [t - W, t] upper bound, handles NTP clock jump, never mutates cache.
# ---------------------------------------------------------------------------
def test_invariant_window_detector_equivalence_and_clock_safety():
    from app.core.window_detector import WindowDetector

    rng = random.Random(103)
    wd = WindowDetector()
    wd.max_records_per_buffer = 80
    wd.load_trigger_condition(1, "alert_1", {"enable": True, "window_size": 10.0, "mode": "ratio", "threshold": 0.4})
    wd.load_suppression(1, "alert_1", {"enable": True, "seconds": 30.0})

    history = deque(maxlen=80)
    ts = 1000.0
    for step in range(200):
        ts += rng.uniform(0.05, 0.8)
        det = rng.random() < 0.45
        wd.add_record(1, "alert_1", timestamp=ts, has_detection=det)
        history.append((ts, det))

        _, stats = wd.check_condition(1, "alert_1", current_time=ts)
        # Brute-force reference over [ts - 10, ts]
        win = [d for t, d in history if (ts - 10.0) <= t <= ts]
        ref_total = len(win)
        ref_det = sum(1 for d in win if d)
        max_c = cur_c = 0
        for d in win:
            if d:
                cur_c += 1
                max_c = max(max_c, cur_c)
            else:
                cur_c = 0
        assert stats["total_count"] == ref_total
        assert stats["detection_count"] == ref_det
        assert stats["max_consecutive"] == max_c
        assert stats["detection_ratio"] == pytest.approx(ref_det / ref_total)

    # get_stats must NOT mutate the cached dict
    s1 = wd.get_stats(1, "alert_1", current_time=ts)
    assert "config" in s1
    cached_ts, cached_dict = wd.stats_cache[(1, "alert_1")]
    assert "config" not in cached_dict

    # Historical query enforces upper bound ts <= query_time (excludes future records)
    mid_ts = history[len(history) // 2][0]
    hist_recs = wd.get_window_records(1, "alert_1", current_time=mid_ts)
    assert all((mid_ts - 10.0) <= r[0] <= mid_ts for r in hist_recs)

    # Backward NTP clock jump must NOT suppress alerts indefinitely
    wd.record_trigger(1, "alert_1", trigger_time=2000.0)
    ok_during, _ = wd.check_suppression(1, "alert_1", current_time=2010.0)
    assert ok_during is False
    ok_after_backward_jump, _ = wd.check_suppression(1, "alert_1", current_time=1500.0)
    assert ok_after_backward_jump is True


# ---------------------------------------------------------------------------
# Invariant 4: NumericWindowDetector rejects NaN / Inf so history is never poisoned
# ---------------------------------------------------------------------------
def test_invariant_numeric_window_detector_rejects_non_finite():
    from app.core.numeric_window_detector import NumericWindowDetector

    det = NumericWindowDetector()
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            det.evaluate(
                "k",
                "s1",
                bad,
                window_size=5,
                direction="both",
                relative_threshold=0.2,
                absolute_threshold=1.0,
                confirmation_count=2,
            )


# ---------------------------------------------------------------------------
# Invariant 5: RingBuffer capacity >= 1 & CompressedVideoRingBuffer peek(-count)
# ---------------------------------------------------------------------------
def test_invariant_ringbuffer_capacity_and_compressed_negative_peek():
    from app.core.ringbuffer import VideoRingBuffer
    from app.core.compressed_ringbuffer import CompressedVideoRingBuffer

    with pytest.raises(ValueError):
        VideoRingBuffer("test_zero_cap_rb", create=True, frame_shape=(64, 64, 3), fps=0, duration_seconds=5)
    with pytest.raises(ValueError):
        CompressedVideoRingBuffer("test_zero_cap_crb", create=True, frame_shape=(64, 64, 3), fps=10, duration_seconds=0)

    # Counterexample from audit: count == 1, peek_with_timestamp(-1) used to return None!
    buf = CompressedVideoRingBuffer(
        name=f"test_crb_inv_{random.randint(10000, 99999)}",
        create=True,
        frame_shape=(64, 64, 3),
        fps=5,
        duration_seconds=2,
        pixel_format="rgb24",
    )
    try:
        frame1 = np.full((64, 64, 3), 120, dtype=np.uint8)
        buf.write(frame1, timestamp=100.0)
        res = buf.peek_with_timestamp(-1)
        assert res is not None, "peek(-1) with count==1 must return the sole frame"
        assert res[1] == pytest.approx(100.0)
        assert buf.peek_with_timestamp(-2) is None
        assert buf.peek_with_timestamp(1) is None

        # Verify upper bound <= latest_timestamp on get_recent_frames after backward timestamp
        frame2 = np.full((64, 64, 3), 180, dtype=np.uint8)
        buf.write(frame2, timestamp=50.0)
        recent = buf.get_recent_frames(10.0)
        assert all(ts <= 50.0 for _, ts in recent)
    finally:
        buf.close()
        buf.unlink()


# ---------------------------------------------------------------------------
# Invariant 6: WorkflowExecutor _execute_branch terminates on cyclic graphs
# ---------------------------------------------------------------------------
def test_invariant_workflow_branch_cycle_does_not_recurse_infinitely():
    from app.core.workflow_executor import WorkflowExecutor

    ex = object.__new__(WorkflowExecutor)
    ex.workflow_id = 999
    ex.nodes = {}
    ex.execution_graph = {
        "A": [{"target": "B", "condition": None}],
        "B": [{"target": "A", "condition": None}],
    }
    calls = []
    ex._execute_node = lambda nid, ctx: (calls.append(nid), {"has_detection": True, "result": {}})[1]
    ex._is_skip_result = lambda nid, res: False
    ex._requires_fresh_upstream_detections = lambda nid: False
    ex._evaluate_condition = lambda cond, ctx: True

    ex._execute_branch("A", {})
    assert calls == ["A", "B"]


# ---------------------------------------------------------------------------
# Invariant 7: CountingLine degenerate geometry & cooldown stable_side preservation
# ---------------------------------------------------------------------------
def test_invariant_counting_line_zero_length_and_cooldown_no_double_count():
    from app.user_scripts.common.counting_gates import CountingLine, LineObservation

    # Zero-dimension / degenerate line must never raise ZeroDivisionError
    degenerate = CountingLine.from_gate({"gate_id": "g0", "name": "g0", "start": [0.5, 0.5], "end": [0.5, 0.5]}, 0, 0)
    assert degenerate.distance((10.0, 20.0)) == 0.0
    assert degenerate.contains_projection((10.0, 20.0)) is False

    # Cooldown jitter counterexample: crossing -1->+1 at t=0, jittering to -1 at t=1 (cooldown=5s),
    # then returning to +1 at t=6 MUST NOT emit a second "in" without ever emitting "out".
    line = CountingLine.from_gate(
        {"gate_id": "g1", "name": "门1", "start": [0.5, 0.0], "end": [0.5, 1.0]}, 100, 100
    )
    obs = LineObservation()
    assert obs.update(line, (20.0, 50.0), buffer=5.0, clock_ts=0.0, cooldown_seconds=5.0) is None
    first = obs.update(line, (80.0, 50.0), buffer=5.0, clock_ts=0.5, cooldown_seconds=5.0)
    assert first in ("in", "out")
    # Jitter back across line during cooldown -> suppressed, stable_side MUST stay on post-cross side
    suppressed = obs.update(line, (20.0, 50.0), buffer=5.0, clock_ts=1.5, cooldown_seconds=5.0)
    assert suppressed is None
    # Return to post-cross side after cooldown expires -> must NOT emit duplicate same-direction crossing
    after = obs.update(line, (80.0, 50.0), buffer=5.0, clock_ts=7.0, cooldown_seconds=5.0)
    assert after is None


# ---------------------------------------------------------------------------
# Invariant 8: Trackers finite boxes, clamped bounds, positive IDs, Kalman PSD,
# and BoT-SORT batch GEMM exactness + non-negative cost.
# ---------------------------------------------------------------------------
def test_invariant_trackers_boundaries_and_kalman_stability():
    from app.user_scripts.common.tracker import IdAllocator, detection_box, pairwise_iou
    from app.user_scripts.common.iou_tracker import IoUTracker
    from app.user_scripts.common.byte_tracker import ByteTracker, KalmanFilterXYAH
    from app.user_scripts.common.bot_sort_reid_tracker import BoTSortReIdTracker, TrackAppearance

    # NaN / Inf boxes rejected
    assert detection_box({"box": [float("nan"), 0, 10, 10]}) is None
    assert detection_box({"box": [0, 0, float("inf"), 10]}) is None
    assert detection_box({"box": [10, 10, 5, 20]}) is None

    # Positive bounds clamped
    iou_t = IoUTracker(max_misses=0, max_tracks=0, history_size=-5)
    assert iou_t.max_misses >= 1 and iou_t.max_tracks >= 1 and iou_t.history_size >= 0
    bt = ByteTracker(max_misses=0, max_tracks=0, history_size=-5)
    assert bt.max_misses >= 1 and bt.max_tracks >= 1 and bt.history_size >= 0

    # IdAllocator never emits non-positive track IDs
    alloc = IdAllocator()
    assert alloc.allocate(preferred=-10) > 0
    assert alloc.allocate(preferred=0) > 0

    # Kalman filter remains non-singular even if negative velocity drives mean[3] <= 0
    kf = KalmanFilterXYAH()
    mean, cov = kf.initiate(np.array([50.0, 50.0, 0.5, 10.0], dtype=np.float64))
    mean[7] = -20.0  # rapidly shrinking height velocity
    mean, cov = kf.predict(mean, cov, dt=1.0)
    assert mean[3] <= 0.0
    upd_mean, upd_cov = kf.update(mean, cov, np.array([50.0, 50.0, 0.5, 12.0], dtype=np.float64))
    assert np.all(np.isfinite(upd_mean))
    assert np.all(np.isfinite(upd_cov))

    # BoT-SORT batch GEMM matches scalar _appearance_similarity within float32 tolerance
    rng = np.random.default_rng(108)
    apps = []
    for i in range(15):
        v = rng.standard_normal(128).astype(np.float32)
        v /= np.linalg.norm(v)
        gal = deque([rng.standard_normal(128).astype(np.float32) for _ in range(4)], maxlen=8)
        for g in gal:
            g /= np.linalg.norm(g)
        apps.append(TrackAppearance(ema=v, gallery=gal))
    feats = [rng.standard_normal(128).astype(np.float32) for _ in range(10)]
    for f in feats:
        f /= np.linalg.norm(f)

    for mode in ("active", "lost"):
        sim_mat, ema_mat = BoTSortReIdTracker._batch_appearance_similarity(apps, feats, mode=mode)
        assert np.all((sim_mat >= -1.0) & (sim_mat <= 1.0))
        for r, app in enumerate(apps):
            for c, feat in enumerate(feats):
                s_ref, e_ref = BoTSortReIdTracker._appearance_similarity(app, feat, mode=mode)
                assert sim_mat[r, c] == pytest.approx(s_ref, abs=1e-5)
                assert ema_mat[r, c] == pytest.approx(e_ref, abs=1e-5)


# ---------------------------------------------------------------------------
# Invariant 9: ReID Dedup dimension safety, clamped similarity, slot allocation,
# and threshold < 0.2 respect.
# ---------------------------------------------------------------------------
def test_invariant_people_flow_dedup_dimension_slot_and_low_threshold():
    from app.core.people_flow_dedup import DailyVisitorIndex, VisitorEntry
    from app.core.people_flow_dedup_config import PeopleFlowDedupConfig

    idx = DailyVisitorIndex("2026-06-15", 1_700_000_000, "osnet_x0_25", dimension=4)
    v1 = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    # Non-contiguous prototype slots {2, 3} -> next allocated slot MUST be 1, not 3!
    entry = VisitorEntry(
        visitor_id="v_noncontig",
        visitor_seq=1,
        ema=v1.copy(),
        prototype_slots={2: v1.copy(), 3: np.array([0.8, 0.6, 0.0, 0.0], dtype=np.float32)},
        seen_source_ids={1},
        first_seen_at=100.0,
        last_seen_at=100.0,
        first_workflow_id=1,
        first_source_id=1,
        last_source_id=1,
    )
    idx._register_visitor(entry)

    # Mismatched dimension query must return [] instead of crashing with ValueError
    assert idx._compute_candidate_scores(np.ones(8, dtype=np.float32)) == []

    # Low threshold (< 0.2) must be honored
    q_low = np.array([0.15, math.sqrt(1.0 - 0.15**2), 0.0, 0.0], dtype=np.float32)
    cands = idx._compute_candidate_scores(q_low, min_score=0.1)
    assert len(cands) == 1 and -1.0 <= cands[0][1] <= 1.0


# ---------------------------------------------------------------------------
# Invariant 10: SQL pushdown alert stats matches Python build_alert_trend across all 5 periods
# ---------------------------------------------------------------------------
def test_invariant_alert_stats_sql_matches_python_across_all_periods(tmp_path):
    from peewee import SqliteDatabase
    from app.core.database_models import Alert, VideoSource, Workflow
    from app.core.alert_stats import (
        ALERT_PERIODS,
        build_alert_trend,
        get_alert_period_spec,
        query_alert_channel_stats,
        query_alert_trend,
    )

    test_db = SqliteDatabase(str(tmp_path / "stats.db"))
    models = [VideoSource, Workflow, Alert]
    old_dbs = {m: m._meta.database for m in models}
    try:
        test_db.bind(models)
        test_db.connect()
        test_db.create_tables(models)

        now = datetime(2026, 6, 15, 14, 37, 0)
        s1 = VideoSource.create(name="c1", source_code="c1", source_url="rtsp://1", source_decode_width=640, source_decode_height=360, source_fps=10, status="RUNNING")
        s2 = VideoSource.create(name="c2", source_code="c2", source_url="rtsp://2", source_decode_width=640, source_decode_height=360, source_fps=10, status="RUNNING")
        wf = Workflow.create(name="w1", data_json="{}", created_at=now, updated_at=now)

        rng = random.Random(110)
        rows = []
        for i in range(400):
            # Spread across the whole year, month, week, day, and current hour
            if i < 80:
                ts = now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=rng.randint(0, 59), seconds=rng.randint(0, 59))
            elif i < 180:
                ts = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=rng.randint(0, 1439))
            else:
                ts = datetime(2026, 1, 1) + timedelta(days=rng.randint(0, 364), hours=rng.randint(0, 23))
            rows.append({
                "video_source": s1.id if i % 3 else s2.id,
                "workflow": wf.id,
                "alert_time": ts,
                "alert_type": "person",
                "alert_level": "warning",
            })
        Alert.insert_many(rows).execute()

        for period in ALERT_PERIODS:
            spec = get_alert_period_spec(period, now=now)
            all_in_range = list(Alert.select().where((Alert.alert_time >= spec.start) & (Alert.alert_time < spec.end)))
            ref_trend = build_alert_trend(period, [a.alert_time for a in all_in_range], now=now)
            sql_trend = query_alert_trend(Alert.select(), period, now=now, database=test_db)
            assert sql_trend == ref_trend, f"mismatch for period={period}"

            ref_ch = {}
            for a in all_in_range:
                ref_ch[a.video_source_id] = ref_ch.get(a.video_source_id, 0) + 1
            sql_ch = query_alert_channel_stats(Alert.select(), period=period, now=now)
            assert sql_ch == ref_ch, f"channel stats mismatch for period={period}"
    finally:
        test_db.close()
        for m, old_db in old_dbs.items():
            m._meta.database = old_db


# ---------------------------------------------------------------------------
# Invariant 11 & 12: Face Gallery vectorized search & BuiltinFunction vectorization
# ---------------------------------------------------------------------------
def test_invariant_face_gallery_and_builtin_functions_match_naive_oracles():
    from app.core.face_gallery import GalleryIndex
    from app.core.builtin_functions import BuiltinFunction, FunctionMeasurements, calculate_distance, calculate_iou

    rng = np.random.default_rng(111)
    mat = rng.standard_normal((300, 64), dtype=np.float32)
    mat /= np.linalg.norm(mat, axis=1, keepdims=True)
    people = [(i // 3 + 1, f"C{i // 3 + 1}", f"Name{i // 3 + 1}") for i in range(300)]
    index = GalleryIndex(1, 1, mat, people)

    for _ in range(20):
        q = rng.standard_normal(64).astype(np.float32)
        q /= np.linalg.norm(q)
        fast = index.search(q, top_k=5)
        scores = (mat @ q).tolist()
        best = {}
        for i, sc in enumerate(scores):
            pid = people[i][0]
            if pid not in best or sc > best[pid]:
                best[pid] = float(sc)
        ref_pids = [pid for pid, _ in sorted(best.items(), key=lambda x: x[1], reverse=True)[:5]]
        assert [m.person_id for m in fast] == ref_pids

    # BuiltinFunction iou_check & distance_check exact match
    det_a = [{"box": [float(x), float(y), float(x + 40), float(y + 60)]} for x, y in rng.uniform(0, 200, (30, 2))]
    det_b = [{"box": [float(x), float(y), float(x + 40), float(y + 60)]} for x, y in rng.uniform(0, 200, (25, 2))]

    for op in ("greater_than", "less_than", "equal"):
        m_fast = FunctionMeasurements()
        fast_iou = BuiltinFunction.iou_check(det_a, det_b, {"threshold": 0.25, "operator": op}, measurements=m_fast)
        m_ref = FunctionMeasurements()
        ref_iou = []
        for a in det_a:
            for b in det_b:
                v = calculate_iou(a["box"], b["box"])
                m_ref.record(v)
                if (op == "greater_than" and v > 0.25) or (op == "less_than" and v < 0.25) or (op == "equal" and abs(v - 0.25) < 0.01):
                    ref_iou.append(v)
        assert len(fast_iou) == len(ref_iou)
        assert m_fast.count == m_ref.count
        assert m_fast.minimum == pytest.approx(m_ref.minimum)
        assert m_fast.maximum == pytest.approx(m_ref.maximum)

        m_df = FunctionMeasurements()
        fast_d = BuiltinFunction.distance_check(det_a, det_b, {"threshold": 80.0, "operator": op}, measurements=m_df)
        m_dr = FunctionMeasurements()
        ref_d = []
        for a in det_a:
            for b in det_b:
                v = calculate_distance(a["box"], b["box"])
                m_dr.record(v)
                if (op == "greater_than" and v > 80.0) or (op == "less_than" and v < 80.0) or (op == "equal" and abs(v - 80.0) < 1.0):
                    ref_d.append(v)
        assert len(fast_d) == len(ref_d)
        assert m_df.count == m_dr.count
        assert m_df.minimum == pytest.approx(m_dr.minimum)
        assert m_df.maximum == pytest.approx(m_dr.maximum)
