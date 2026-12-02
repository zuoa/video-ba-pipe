"""Unit tests for intra-day ReID people-flow deduplication core logic, subset UV accuracy, and privacy purge."""

from __future__ import annotations

from datetime import datetime, time as dt_time
import time

import cv2
import numpy as np
from peewee import SqliteDatabase

from app.core.database_models import (
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    PeopleFlowVisitor,
    PeopleFlowVisitorEmbedding,
    PeopleFlowVisitorWorkflowDaily,
    SystemSetting,
    User,
    VideoSource,
    Workflow,
)
from app.core.people_counting import (
    HOUR_SECONDS,
    REPORT_TIMEZONE,
    cleanup_expired_crossings,
    persist_crossings,
    summarize_people_flow,
)
from app.core.people_flow_dedup import (
    DailyVisitorIndex,
    MAX_PROTOTYPES_PER_VISITOR,
    decode_embedding_fp16,
    encode_embedding_fp16,
    evaluate_crop_quality,
)
from app.core.people_flow_dedup_config import (
    PeopleFlowDedupConfig,
    save_people_flow_dedup_config,
)


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(dim).astype(np.float32)
    return vec / np.linalg.norm(vec)


def _blend(base: np.ndarray, noise: np.ndarray, target_cos: float) -> np.ndarray:
    """Create a unit vector with exact cosine similarity `target_cos` to `base`."""
    orth = noise - float(np.dot(noise, base)) * base
    orth = orth / np.linalg.norm(orth)
    theta = float(np.arccos(np.clip(target_cos, -1.0, 1.0)))
    vec = np.cos(theta) * base + np.sin(theta) * orth
    return (vec / np.linalg.norm(vec)).astype(np.float32)


def test_fp16_embedding_roundtrip_cosine_fidelity():
    vec = _unit_vec(512, seed=42)
    blob = encode_embedding_fp16(vec)
    assert blob is not None
    assert len(blob) == 512 * 2

    restored = decode_embedding_fp16(blob, expected_dim=512)
    assert restored is not None
    assert restored.dtype == np.float32
    cos_sim = float(np.dot(vec, restored))
    assert cos_sim > 0.9999
    assert abs(1.0 - cos_sim) < 1e-3

    # Reject wrong dimension / invalid blobs
    assert decode_embedding_fp16(blob, expected_dim=256) is None
    assert decode_embedding_fp16(b"") is None
    assert encode_embedding_fp16(np.zeros(512, dtype=np.float32)) is None


def test_crop_quality_gating_rejects_small_aspect_and_blurry():
    # Create a sharp textured image
    rng = np.random.default_rng(7)
    sharp = rng.integers(0, 256, size=(300, 300, 3), dtype=np.uint8)

    ok, reason, height = evaluate_crop_quality(sharp, [50, 40, 110, 180], min_crop_height=48)
    assert ok is True
    assert reason is None
    assert height == 140

    # Too short
    ok, reason, _ = evaluate_crop_quality(sharp, [50, 40, 90, 75], min_crop_height=48)
    assert ok is False and reason == "crop_too_small"

    # Bad aspect ratio (extremely wide box: h/w = 50/150 = 0.33 < 0.8)
    ok, reason, _ = evaluate_crop_quality(sharp, [10, 10, 160, 60], min_crop_height=48)
    assert ok is False and reason == "invalid_aspect_ratio"

    # Completely flat / blurry crop (Laplacian variance == 0)
    flat = np.full((300, 300, 3), 128, dtype=np.uint8)
    ok, reason, _ = evaluate_crop_quality(flat, [50, 40, 110, 180], min_crop_height=48)
    assert ok is False and reason == "too_blurry"


def test_daily_visitor_index_same_track_asymmetric_thresholds_and_temporal_guard():
    cfg = PeopleFlowDedupConfig(
        enabled=True,
        same_camera_threshold=0.72,
        cross_camera_threshold=0.65,
        min_cross_camera_seconds=2.0,
    )
    day_start = int(datetime(2026, 12, 2, 0, 0, tzinfo=REPORT_TIMEZONE).timestamp())
    index = DailyVisitorIndex("2026-12-02", day_start, "osnet-v1", dimension=128)

    v1 = _unit_vec(128, seed=1)
    noise = _unit_vec(128, seed=2)

    # First crossing -> mints visitor #1
    d1 = index.assign(
        event_id="ev1",
        workflow_id=1,
        source_id=10,
        tracking_session_id="sess-a",
        track_id=101,
        direction="in",
        occurred_at=day_start + 100.0,
        embedding=v1,
        crop_height=120,
        from_track_ema=True,
        config=cfg,
    )
    assert d1 is not None and d1.is_new_visitor is True and d1.visitor_seq == 1

    # Same track exits 1s later even without embedding -> bound via same-track fast path
    d2 = index.assign(
        event_id="ev2",
        workflow_id=1,
        source_id=10,
        tracking_session_id="sess-a",
        track_id=101,
        direction="out",
        occurred_at=day_start + 101.0,
        embedding=None,
        crop_height=0,
        from_track_ema=False,
        config=cfg,
    )
    assert d2 is not None
    assert d2.visitor_id == d1.visitor_id
    assert d2.matched_via_track is True
    assert d2.similarity == 1.0

    # Similarity 0.68 on SAME camera (source_id=10) -> below same_camera_threshold (0.72) -> NEW visitor
    v_mid = _blend(v1, noise, target_cos=0.68)
    d3 = index.assign(
        event_id="ev3",
        workflow_id=1,
        source_id=10,
        tracking_session_id="sess-a",
        track_id=102,
        direction="in",
        occurred_at=day_start + 120.0,
        embedding=v_mid,
        crop_height=120,
        from_track_ema=False,
        config=cfg,
    )
    assert d3 is not None and d3.is_new_visitor is True and d3.visitor_seq == 2

    # Similarity 0.68 on DIFFERENT camera (source_id=20) only 0.5s after ev2 -> blocked by temporal guard!
    # Use a fresh visitor v3 so v_mid doesn't compete with d3
    v3 = _unit_vec(128, seed=10)
    noise3 = _unit_vec(128, seed=11)
    d4 = index.assign(
        event_id="ev4",
        workflow_id=1,
        source_id=10,
        tracking_session_id="sess-b",
        track_id=201,
        direction="in",
        occurred_at=day_start + 300.0,
        embedding=v3,
        crop_height=120,
        from_track_ema=True,
        config=cfg,
    )
    assert d4 is not None and d4.is_new_visitor is True

    v3_cross = _blend(v3, noise3, target_cos=0.68)
    # 0.5s later on camera 20 -> blocked by min_cross_camera_seconds=2.0 -> new visitor
    d5_blocked = index.assign(
        event_id="ev5",
        workflow_id=2,
        source_id=20,
        tracking_session_id="sess-c",
        track_id=301,
        direction="in",
        occurred_at=day_start + 300.5,
        embedding=v3_cross,
        crop_height=120,
        from_track_ema=False,
        config=cfg,
    )
    assert d5_blocked is not None and d5_blocked.is_new_visitor is True

    # On camera 30 after 10s -> matches cross-camera (0.68 >= 0.65)
    v3_cross_later = _blend(v3, _unit_vec(128, seed=12), target_cos=0.70)
    d6 = index.assign(
        event_id="ev6",
        workflow_id=3,
        source_id=30,
        tracking_session_id="sess-d",
        track_id=401,
        direction="in",
        occurred_at=day_start + 315.0,
        embedding=v3_cross_later,
        crop_height=120,
        from_track_ema=False,
        config=cfg,
    )
    assert d6 is not None and d6.is_new_visitor is False
    assert d6.visitor_id == d4.visitor_id


def test_daily_visitor_index_multi_prototype_cap_and_ambiguity_guard():
    cfg = PeopleFlowDedupConfig(
        enabled=True,
        same_camera_threshold=0.72,
        cross_camera_threshold=0.65,
        min_cross_camera_seconds=0.0,
    )
    day_start = int(datetime(2026, 12, 2, 0, 0, tzinfo=REPORT_TIMEZONE).timestamp())
    index = DailyVisitorIndex("2026-12-02", day_start, "osnet-v1", dimension=128)

    base = _unit_vec(128, seed=100)
    d0 = index.assign(
        event_id="p0",
        workflow_id=1,
        source_id=1,
        tracking_session_id="s",
        track_id=1,
        direction="in",
        occurred_at=day_start + 10.0,
        embedding=base,
        crop_height=120,
        from_track_ema=True,
        config=cfg,
    )
    assert d0 is not None
    # Feed 6 diverse observations with similarity ~0.82 (above threshold+0.05=0.77 and < 0.90 diversity cap)
    for i in range(6):
        obs = _blend(base, _unit_vec(128, seed=200 + i), target_cos=0.82)
        dec = index.assign(
            event_id=f"p{i+1}",
            workflow_id=1,
            source_id=1,
            tracking_session_id="s",
            track_id=10 + i,
            direction="in",
            occurred_at=day_start + 30.0 + i * 10.0,
            embedding=obs,
            crop_height=120,
            from_track_ema=False,
            config=cfg,
        )
        assert dec is not None and dec.visitor_id == d0.visitor_id

    entry = index.get_visitor(d0.visitor_id)
    assert entry is not None
    assert len(entry.prototype_slots) == MAX_PROTOTYPES_PER_VISITOR

    # Ambiguity margin test: two distinct visitors whose scores to a query differ by < 0.03
    index2 = DailyVisitorIndex("2026-12-02", day_start, "osnet-v1", dimension=128)
    q = _unit_vec(128, seed=500)
    a = _blend(q, _unit_vec(128, seed=501), target_cos=0.81)
    b = _blend(q, _unit_vec(128, seed=502), target_cos=0.80)
    # Verify a and b are distinct (< 0.72) so they register as 2 separate visitors
    assert float(np.dot(a, b)) < 0.72
    da = index2.assign(
        event_id="a1", workflow_id=1, source_id=1, tracking_session_id="s", track_id=1,
        direction="in", occurred_at=day_start + 10.0, embedding=a, crop_height=100,
        from_track_ema=True, config=cfg,
    )
    db = index2.assign(
        event_id="b1", workflow_id=1, source_id=1, tracking_session_id="s", track_id=2,
        direction="in", occurred_at=day_start + 20.0, embedding=b, crop_height=100,
        from_track_ema=True, config=cfg,
    )
    assert da is not None and db is not None and da.visitor_id != db.visitor_id

    dq = index2.assign(
        event_id="q1", workflow_id=1, source_id=1, tracking_session_id="s", track_id=3,
        direction="in", occurred_at=day_start + 30.0, embedding=q, crop_height=120,
        from_track_ema=False, config=cfg,
    )
    assert dq is not None and dq.visitor_id == da.visitor_id
    # Because top1 - top2 (~0.01) < 0.03 ambiguity margin, prototypes/EMA must NOT be updated
    assert dq.updated_slots == {}


def test_subset_uv_exactness_rollup_fallback_and_privacy_purge(tmp_path):
    models = [
        User,
        VideoSource,
        Workflow,
        SystemSetting,
        PeopleCrossingEvent,
        PeopleCrossingHourly,
        PeopleFlowVisitor,
        PeopleFlowVisitorEmbedding,
        PeopleFlowVisitorWorkflowDaily,
    ]
    database = SqliteDatabase(tmp_path / "dedup_subset.db")
    now = datetime.now()
    day_start = int(datetime(2026, 12, 1, 0, 0, tzinfo=REPORT_TIMEZONE).timestamp())
    day_end = day_start + 24 * HOUR_SECONDS

    with database.bind_ctx(models), database.connection_context():
        database.create_tables(models)
        save_people_flow_dedup_config(PeopleFlowDedupConfig(enabled=True, embedding_retention_days=1))

        w1 = Workflow.create(name="东门", workflow_data="{}", created_at=now, updated_at=now)
        w2 = Workflow.create(name="西门", workflow_data="{}", created_at=now, updated_at=now)

        # Visitor V1 enters W1 at 09:10, then enters W2 at 10:15 (repeat globally, first in W2)
        # Visitor V2 enters W2 at 11:20
        t_09 = day_start + 9 * HOUR_SECONDS + 600
        t_10 = day_start + 10 * HOUR_SECONDS + 900
        t_11 = day_start + 11 * HOUR_SECONDS + 1200

        v1_id = "20261201_aaaaaaaaaaaaaaaa"
        v2_id = "20261201_bbbbbbbbbbbbbbbb"
        v1 = PeopleFlowVisitor.create(
            visitor_id=v1_id, day_key="2026-12-01", day_start=day_start, visitor_seq=1,
            model_contract="osnet-v1", first_seen_at=t_09, last_seen_at=t_10,
            first_workflow_id=w1.id, first_source_id=1, last_source_id=2,
            first_event_id="e1", crossing_count=2, in_count=2, out_count=0,
        )
        v2 = PeopleFlowVisitor.create(
            visitor_id=v2_id, day_key="2026-12-01", day_start=day_start, visitor_seq=2,
            model_contract="osnet-v1", first_seen_at=t_11, last_seen_at=t_11,
            first_workflow_id=w2.id, first_source_id=2, last_source_id=2,
            first_event_id="e3", crossing_count=1, in_count=1, out_count=0,
        )

        # Store embeddings (FP16) so we can verify DB reload and privacy purge
        vec1 = _unit_vec(128, seed=1)
        vec2 = _unit_vec(128, seed=2)
        PeopleFlowVisitorEmbedding.create(
            visitor=v1, day_start=day_start, slot_index=0, model_contract="osnet-v1",
            dimension=128, embedding_fp16=encode_embedding_fp16(vec1), source_id=1, updated_at=t_09,
        )
        PeopleFlowVisitorEmbedding.create(
            visitor=v2, day_start=day_start, slot_index=0, model_contract="osnet-v1",
            dimension=128, embedding_fp16=encode_embedding_fp16(vec2), source_id=2, updated_at=t_11,
        )

        persist_crossings(w1.id, 1, "n1", [{
            "event_id": "e1", "gate_id": "g1", "gate_name": "东门1", "direction": "in",
            "occurred_at": t_09, "tracking_session_id": "s1", "track_id": 1,
            "visitor_id": v1_id, "dedup_status": "matched", "dedup_similarity": 1.0,
            "dedup_model_contract": "osnet-v1", "pending_embedding": encode_embedding_fp16(vec1),
        }])
        persist_crossings(w2.id, 2, "n2", [
            {
                "event_id": "e2", "gate_id": "g2", "gate_name": "西门1", "direction": "in",
                "occurred_at": t_10, "tracking_session_id": "s2", "track_id": 2,
                "visitor_id": v1_id, "dedup_status": "matched", "dedup_similarity": 0.88,
                "dedup_model_contract": "osnet-v1",
            },
            {
                "event_id": "e3", "gate_id": "g2", "gate_name": "西门1", "direction": "in",
                "occurred_at": t_11, "tracking_session_id": "s2", "track_id": 3,
                "visitor_id": v2_id, "dedup_status": "matched", "dedup_similarity": 1.0,
                "dedup_model_contract": "osnet-v1",
            },
        ])

        # Populate long-term per-(day, workflow, visitor) rollup
        PeopleFlowVisitorWorkflowDaily.create(
            day_start=day_start, workflow=w1.id, visitor_id=v1_id,
            first_in_at=t_09, first_in_bucket=day_start + 9 * HOUR_SECONDS, in_count=1, out_count=0,
        )
        PeopleFlowVisitorWorkflowDaily.create(
            day_start=day_start, workflow=w2.id, visitor_id=v1_id,
            first_in_at=t_10, first_in_bucket=day_start + 10 * HOUR_SECONDS, in_count=1, out_count=0,
        )
        PeopleFlowVisitorWorkflowDaily.create(
            day_start=day_start, workflow=w2.id, visitor_id=v2_id,
            first_in_at=t_11, first_in_bucket=day_start + 11 * HOUR_SECONDS, in_count=1, out_count=0,
        )

        # Verify DB reload into fresh DailyVisitorIndex (restart resilience)
        reloaded = DailyVisitorIndex("2026-12-01", day_start, "osnet-v1", dimension=128)
        reloaded.load_from_db()
        assert reloaded.visitor_count == 2
        assert reloaded.lookup_track(w1.id, "s1", 1) == v1_id
        assert reloaded.lookup_track(w2.id, "s2", 3) == v2_id

        # 1) Query [W1, W2] from raw events: UV=2, repeat=1, 09:00=+1, 10:00=+0, 11:00=+1
        sum_both = summarize_people_flow([w1.id, w2.id], day_start, day_end)
        assert sum_both["dedup"]["unique_visitors"] == 2
        assert sum_both["dedup"]["deduped_in_count"] == 3
        assert sum_both["dedup"]["repeat_entries"] == 1
        hours_both = {h["start"]: h["new_visitors"] for h in sum_both["dedup"]["hours"]}
        assert hours_both[day_start + 9 * HOUR_SECONDS] == 1
        assert hours_both[day_start + 10 * HOUR_SECONDS] == 0
        assert hours_both[day_start + 11 * HOUR_SECONDS] == 1

        # 2) Query [W2] subset only: V1's first appearance in W2 is at 10:00 -> UV=2, repeat=0!
        sum_w2 = summarize_people_flow([w2.id], day_start, day_end)
        assert sum_w2["dedup"]["unique_visitors"] == 2
        assert sum_w2["dedup"]["deduped_in_count"] == 2
        assert sum_w2["dedup"]["repeat_entries"] == 0
        hours_w2 = {h["start"]: h["new_visitors"] for h in sum_w2["dedup"]["hours"]}
        assert hours_w2[day_start + 9 * HOUR_SECONDS] == 0
        assert hours_w2[day_start + 10 * HOUR_SECONDS] == 1
        assert hours_w2[day_start + 11 * HOUR_SECONDS] == 1

        # 3) Privacy purge 2 days later: embeddings & old pending_embedding wiped; rollup untouched
        two_days_later = day_end + 2 * 24 * HOUR_SECONDS
        cleanup_expired_crossings(retention_days=90, now=two_days_later, crop_base_dir=str(tmp_path))
        assert PeopleFlowVisitorEmbedding.select().count() == 0
        assert PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == "e1").pending_embedding is None
        assert PeopleFlowVisitorWorkflowDaily.select().count() == 3

        # 4) After 95 days, raw events & visitor rows expire -> summary falls back to rollup seamlessly!
        ninety_five_days_later = day_end + 95 * 24 * HOUR_SECONDS
        cleanup_expired_crossings(retention_days=90, now=ninety_five_days_later, crop_base_dir=str(tmp_path))
        assert PeopleCrossingEvent.select().count() == 0
        assert PeopleFlowVisitor.select().count() == 0
        assert PeopleFlowVisitorWorkflowDaily.select().count() == 3

        sum_both_rollup = summarize_people_flow([w1.id, w2.id], day_start, day_end)
        assert sum_both_rollup["dedup"]["unique_visitors"] == 2
        assert sum_both_rollup["dedup"]["repeat_entries"] == 1
        hours_both_rollup = {h["start"]: h["new_visitors"] for h in sum_both_rollup["dedup"]["hours"]}
        assert hours_both_rollup[day_start + 9 * HOUR_SECONDS] == 1
        assert hours_both_rollup[day_start + 10 * HOUR_SECONDS] == 0
        assert hours_both_rollup[day_start + 11 * HOUR_SECONDS] == 1

        sum_w2_rollup = summarize_people_flow([w2.id], day_start, day_end)
        assert sum_w2_rollup["dedup"]["unique_visitors"] == 2
        assert sum_w2_rollup["dedup"]["repeat_entries"] == 0
        hours_w2_rollup = {h["start"]: h["new_visitors"] for h in sum_w2_rollup["dedup"]["hours"]}
        assert hours_w2_rollup[day_start + 10 * HOUR_SECONDS] == 1
        assert hours_w2_rollup[day_start + 11 * HOUR_SECONDS] == 1
