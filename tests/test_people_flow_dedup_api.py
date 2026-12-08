"""Integration tests for PeopleFlowDedupWorker, people-flow dedup REST APIs, and schema migration."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
from typing import Dict, List

import cv2
from flask import Flask
import numpy as np
from peewee import SqliteDatabase

from app.core.database_models import (
    Algorithm,
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    PeopleFlowVisitor,
    PeopleFlowVisitorEmbedding,
    PeopleFlowVisitorWorkflowDaily,
    ReIdModelArtifact,
    ReIdModelBundle,
    SystemSetting,
    User,
    VideoSource,
    Workflow,
)
from app.core.people_counting import (
    HOUR_SECONDS,
    REPORT_TIMEZONE,
    persist_crossings,
)
from app.core.people_flow_dedup import (
    DEDUP_STATUS_MATCHED,
    DEDUP_STATUS_PENDING,
    DEDUP_STATUS_SKIPPED_LOW_QUALITY,
    PeopleFlowDedupWorker,
    encode_embedding_fp16,
)
from app.core.people_flow_dedup_config import (
    PeopleFlowDedupConfig,
    save_people_flow_dedup_config,
)
from app.setup_database import _DATABASE_MODELS, setup_database, verify_database_schema
from app.web.api import people_flow
from app.web.api.auth import generate_token


ALL_MODELS = [
    User,
    VideoSource,
    Algorithm,
    Workflow,
    SystemSetting,
    ReIdModelBundle,
    ReIdModelArtifact,
    PeopleCrossingEvent,
    PeopleCrossingHourly,
    PeopleFlowVisitor,
    PeopleFlowVisitorEmbedding,
    PeopleFlowVisitorWorkflowDaily,
]


def _unit_vec(dim: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.standard_normal(dim).astype(np.float32)
    return vec / np.linalg.norm(vec)


class FakeReIdBackend:
    """Deterministic fake ReID backend matching LocalReIdBackend.infer(frame_rgb, boxes)."""

    def __init__(self, embedding_map: Dict[int, np.ndarray], dimension: int = 128) -> None:
        self.embedding_map = embedding_map
        self.dimension = dimension
        self.calls: int = 0
        self.batch_sizes: List[int] = []

    def infer(self, frame_rgb: np.ndarray, boxes: List[List[float]]) -> Dict[str, object]:
        self.calls += 1
        self.batch_sizes.append(len(boxes))
        key = int(frame_rgb[0, 0, 0])
        vec = self.embedding_map.get(key, _unit_vec(self.dimension, seed=999))
        return {
            "ok": True,
            "details": [{"index": idx, "embedding": vec.copy()} for idx in range(len(boxes))],
        }

    def cleanup(self) -> None:
        pass


def _write_sharp_frame(base_dir: Path, rel_path: str, tag_value: int, *, flat: bool = False) -> str:
    full = base_dir / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    if flat:
        img = np.full((300, 300, 3), 120, dtype=np.uint8)
    else:
        rng = np.random.default_rng(tag_value + 100)
        img = rng.integers(0, 256, size=(300, 300, 3), dtype=np.uint8)
        img[0:8, 0:8, :] = int(tag_value)
    cv2.imwrite(str(full), img, [int(cv2.IMWRITE_JPEG_QUALITY), 98])
    return rel_path


def _create_bundle(tmp_path: Path, contract_id: str = "builtin-osnet-ain-x1.0-msmt17-v1", enabled: bool = True):
    now = datetime.now()
    artifact_file = tmp_path / f"{contract_id}.onnx"
    artifact_file.write_bytes(b"fake-onnx")
    bundle = ReIdModelBundle.create(
        name=f"OSNet {contract_id}",
        version="v1.0",
        contract_id=contract_id,
        embedding_dimension=128,
        enabled=enabled,
        created_at=now,
        updated_at=now,
    )
    ReIdModelArtifact.create(
        bundle=bundle,
        runtime="onnxruntime",
        architecture="any",
        device="any",
        filename=artifact_file.name,
        file_path=str(artifact_file),
        file_size=artifact_file.stat().st_size,
        artifact_sha256="a" * 64,
        validation_status="passed",
        enabled=True,
        created_at=now,
    )
    return bundle


def test_worker_fast_path_fallback_and_quality_gating(tmp_path, monkeypatch):
    database = SqliteDatabase(tmp_path / "worker.db")
    now = datetime.now()
    today_date = datetime.now(REPORT_TIMEZONE).date()
    day_start = int(datetime.combine(today_date, datetime.min.time(), REPORT_TIMEZONE).timestamp())

    vec_p1 = _unit_vec(128, seed=11)
    vec_p2 = _unit_vec(128, seed=22)

    with database.bind_ctx(ALL_MODELS), database.connection_context():
        database.create_tables(ALL_MODELS)
        bundle = _create_bundle(tmp_path)
        save_people_flow_dedup_config(
            PeopleFlowDedupConfig(
                enabled=True,
                model_bundle_id=bundle.id,
                same_camera_threshold=0.72,
                cross_camera_threshold=0.65,
                min_cross_camera_seconds=2.0,
            )
        )

        w1 = Workflow.create(name="东门", workflow_data="{}", created_at=now, updated_at=now)
        w2 = Workflow.create(name="西门", workflow_data="{}", created_at=now, updated_at=now)

        # Write sharp frames for ByteTrack fallback & contract mismatch, and a flat frame for low-quality test
        f_p1 = _write_sharp_frame(tmp_path, "2026-12-02/p1.jpg", tag_value=11)
        f_p2 = _write_sharp_frame(tmp_path, "2026-12-02/p2.jpg", tag_value=22)
        f_blur = _write_sharp_frame(tmp_path, "2026-12-02/blur.jpg", tag_value=33, flat=True)
        bbox_json = json.dumps([0.2, 0.1, 0.5, 0.9])  # 90x240px

        # Event 1: matching pending_embedding contract -> fast path (zero inference!)
        # Event 2: same person on camera 2 via ByteTrack (no pending_embedding) -> fallback inference matches P1!
        # Event 3: person 2 with mismatched pending_embedding_contract -> fallback inference mints P2!
        # Event 4: blurry crop, no pending_embedding -> skipped_low_quality
        persist_crossings(w1.id, 1, "n1", [
            {
                "event_id": "ev_fast",
                "gate_id": "g1",
                "gate_name": "东门",
                "direction": "in",
                "occurred_at": day_start + 100.0,
                "tracking_session_id": "s1",
                "track_id": 1,
                "frame_path": f_p1,
                "crop_bbox": bbox_json,
                "dedup_status": DEDUP_STATUS_PENDING,
                "pending_embedding": encode_embedding_fp16(vec_p1),
                "pending_embedding_contract": bundle.contract_id,
            },
            {
                "event_id": "ev_blur",
                "gate_id": "g1",
                "gate_name": "东门",
                "direction": "in",
                "occurred_at": day_start + 130.0,
                "tracking_session_id": "s1",
                "track_id": 2,
                "frame_path": f_blur,
                "crop_bbox": bbox_json,
                "dedup_status": DEDUP_STATUS_PENDING,
            },
        ])
        persist_crossings(w2.id, 2, "n2", [
            {
                "event_id": "ev_bytetrack",
                "gate_id": "g2",
                "gate_name": "西门",
                "direction": "in",
                "occurred_at": day_start + 115.0,
                "tracking_session_id": "s2",
                "track_id": 10,
                "frame_path": f_p1,
                "crop_bbox": bbox_json,
                "dedup_status": DEDUP_STATUS_PENDING,
            },
            {
                "event_id": "ev_mismatch",
                "gate_id": "g2",
                "gate_name": "西门",
                "direction": "in",
                "occurred_at": day_start + 125.0,
                "tracking_session_id": "s2",
                "track_id": 11,
                "frame_path": f_p2,
                "crop_bbox": bbox_json,
                "dedup_status": DEDUP_STATUS_PENDING,
                "pending_embedding": encode_embedding_fp16(vec_p1),  # wrong model's vector!
                "pending_embedding_contract": "other-incompatible-model",
            },
        ])

        # Force select_reid_artifact to report onnxruntime capability on any host
        monkeypatch.setattr(
            "app.core.reid_inference.runtime_capabilities",
            lambda: {"available_runtimes": ["onnxruntime"], "machine": "x86_64", "is_rockchip": False, "is_jetson": False},
        )

        # Ensure pixel[0,0,0] survives JPEG roundtrip closely by matching nearest bucket
        fake_backend = FakeReIdBackend({}, dimension=128)

        def _infer_by_file(frame_rgb, boxes):
            fake_backend.calls += 1
            fake_backend.batch_sizes.append(len(boxes))
            val = int(frame_rgb[0, 0, 0])
            vec = vec_p1 if abs(val - 11) < abs(val - 22) else vec_p2
            return {
                "ok": True,
                "details": [{"index": idx, "embedding": vec.copy()} for idx in range(len(boxes))],
            }

        fake_backend.infer = _infer_by_file

        worker = PeopleFlowDedupWorker(
            crop_base_dir=str(tmp_path),
            backend_factory=lambda *args, **kwargs: fake_backend,
        )
        processed = worker.process_once()
        assert processed == 4

        ev_fast = PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == "ev_fast")
        ev_bt = PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == "ev_bytetrack")
        ev_mm = PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == "ev_mismatch")
        ev_blur = PeopleCrossingEvent.get(PeopleCrossingEvent.event_id == "ev_blur")

        assert ev_fast.dedup_status == DEDUP_STATUS_MATCHED
        assert ev_bt.dedup_status == DEDUP_STATUS_MATCHED
        assert ev_mm.dedup_status == DEDUP_STATUS_MATCHED
        assert ev_blur.dedup_status == DEDUP_STATUS_SKIPPED_LOW_QUALITY
        assert ev_blur.visitor_id is None

        # ev_fast and ev_bytetrack are the SAME visitor across cameras!
        assert ev_fast.visitor_id is not None
        assert ev_bt.visitor_id == ev_fast.visitor_id
        # ev_mismatch used fallback crop inference (vec_p2), NOT the incompatible pending_embedding (vec_p1)
        assert ev_mm.visitor_id != ev_fast.visitor_id

        # Pending embeddings are immediately cleared after processing
        assert ev_fast.pending_embedding is None
        assert ev_fast.pending_embedding_contract is None
        assert ev_mm.pending_embedding is None
        assert ev_mm.pending_embedding_contract is None

        # Exactly 2 crops were sent to ReID backend (ev_bytetrack and ev_mismatch); ev_fast used fast-path, ev_blur rejected
        assert fake_backend.calls == 2
        assert PeopleFlowVisitor.select().count() == 2


def test_people_flow_dedup_rest_apis_and_recompute(tmp_path, monkeypatch):
    database = SqliteDatabase(tmp_path / "api.db")
    now = datetime.now()
    today_date = datetime.now(REPORT_TIMEZONE).date()
    report_date = today_date - timedelta(days=1)
    day_start = int(datetime.combine(report_date, datetime.min.time(), REPORT_TIMEZONE).timestamp())
    report_day = report_date.isoformat()
    monkeypatch.setattr("app.config.PEOPLE_CROSSING_CROP_PATH", str(tmp_path))

    with database.bind_ctx(ALL_MODELS), database.connection_context():
        database.create_tables(ALL_MODELS)
        admin = User.create(username="admin", role="admin", password_hash="unused", created_at=now)
        member = User.create(username="member", role="user", password_hash="unused", created_at=now)
        bundle = _create_bundle(tmp_path)
        disabled_bundle = _create_bundle(tmp_path, contract_id="disabled-model-v1", enabled=False)

        w1 = Workflow.create(name="北门", workflow_data="{}", created_by=admin.username, created_at=now, updated_at=now)
        w2 = Workflow.create(name="南门", workflow_data="{}", created_by=admin.username, created_at=now, updated_at=now)
        crop_path = _write_sharp_frame(tmp_path, f"{report_day}/e3.jpg", tag_value=11)
        persist_crossings(w1.id, 1, "n1", [
            {
                "event_id": "e0", "gate_id": "g1", "gate_name": "北门", "direction": "out",
                "occurred_at": day_start + 30, "tracking_session_id": "s1", "track_id": 1,
            },
            {
                "event_id": "e1", "gate_id": "g1", "gate_name": "北门", "direction": "in",
                "occurred_at": day_start + 60, "tracking_session_id": "s1", "track_id": 1,
            },
            {
                "event_id": "e2", "gate_id": "g1", "gate_name": "北门", "direction": "in",
                "occurred_at": day_start + 120, "tracking_session_id": "s1", "track_id": 2,
            },
        ])
        persist_crossings(w2.id, 2, "n2", [
            {
                "event_id": "e3", "gate_id": "g2", "gate_name": "南门", "direction": "in",
                "occurred_at": day_start + 180, "tracking_session_id": "s2", "track_id": 3,
                "crop_path": crop_path, "frame_path": crop_path,
            },
        ])

        app = Flask(__name__)
        app.register_blueprint(people_flow.people_flow_bp)
        client = app.test_client()
        admin_headers = {"Authorization": f"Bearer {generate_token(admin.id, admin.username, admin.role)}"}
        member_headers = {"Authorization": f"Bearer {generate_token(member.id, member.username, member.role)}"}

        def get_flow(endpoint, **filters):
            response = client.get(
                f"/api/people-flow/{endpoint}",
                query_string=[("date", report_day), ("workflow_id", w1.id), ("workflow_id", w2.id), *filters.items()],
                headers=admin_headers,
            )
            assert response.status_code == 200
            return response.json

        def raw_summary(payload):
            return {
                "hours": payload["hours"],
                "previous": payload["previous"],
                "gates": [
                    {key: value for key, value in gate.items() if key != "unique_visitors"}
                    for gate in payload["gates"]
                ],
            }

        def raw_event_ids():
            payload = get_flow("events")
            assert payload["total"] == len(payload["events"])
            return [event["event_id"] for event in payload["events"]]

        before_dedup = get_flow("summary")
        assert before_dedup["dedup"]["enabled"] is False
        original_ids = raw_event_ids()
        assert original_ids == ["e3", "e2", "e1", "e0"]

        # 1) Settings permissions & validation
        assert client.put("/api/people-flow/settings", json={"dedup": {"enabled": True}}, headers=member_headers).status_code == 403
        # cross > same rejected
        assert client.put(
            "/api/people-flow/settings",
            json={"dedup": {"same_camera_threshold": 0.65, "cross_camera_threshold": 0.72}},
            headers=admin_headers,
        ).status_code == 400
        # disabled or missing bundle rejected
        assert client.put(
            "/api/people-flow/settings",
            json={"dedup": {"model_bundle_id": disabled_bundle.id}},
            headers=admin_headers,
        ).status_code == 400
        assert client.put(
            "/api/people-flow/settings",
            json={"dedup": {"model_bundle_id": 99999}},
            headers=admin_headers,
        ).status_code == 400

        # Valid update
        res = client.put(
            "/api/people-flow/settings",
            json={
                "title": "展馆客流大屏",
                "dedup": {
                    "enabled": True,
                    "model_bundle_id": bundle.id,
                    "same_camera_threshold": 0.74,
                    "cross_camera_threshold": 0.66,
                    "embedding_retention_days": 2,
                },
            },
            headers=admin_headers,
        )
        assert res.status_code == 200
        assert res.json["title"] == "展馆客流大屏"
        assert res.json["dedup"]["enabled"] is True
        assert res.json["dedup"]["same_camera_threshold"] == 0.74
        assert res.json["dedup"]["embedding_retention_days"] == 2

        # Partial update (title only) must NOT reset dedup config
        res2 = client.put("/api/people-flow/settings", json={"title": "新标题"}, headers=admin_headers)
        assert res2.status_code == 200
        assert res2.json["title"] == "新标题"
        assert res2.json["dedup"]["enabled"] is True
        assert res2.json["dedup"]["same_camera_threshold"] == 0.74

        # 2) Seed processed events and verify /summary and /events?only_unique=true and /events?visitor_id=...
        v1 = PeopleFlowVisitor.create(
            visitor_id="20261202_1111111111111111", day_key=report_day, day_start=day_start, visitor_seq=1,
            model_contract=bundle.contract_id, first_seen_at=day_start + 30, last_seen_at=day_start + 180,
            first_workflow_id=w1.id, first_source_id=1, last_source_id=2, first_event_id="e0",
            crossing_count=3, in_count=2, out_count=1,
        )
        v2 = PeopleFlowVisitor.create(
            visitor_id="20261202_2222222222222222", day_key=report_day, day_start=day_start, visitor_seq=2,
            model_contract=bundle.contract_id, first_seen_at=day_start + 120, last_seen_at=day_start + 120,
            first_workflow_id=w1.id, first_source_id=1, last_source_id=1, first_event_id="e2",
            crossing_count=1, in_count=1, out_count=0,
        )
        for visitor, event_ids in ((v1, ["e0", "e1", "e3"]), (v2, ["e2"])):
            PeopleCrossingEvent.update(
                visitor_id=visitor.visitor_id, dedup_status=DEDUP_STATUS_MATCHED,
            ).where(PeopleCrossingEvent.event_id.in_(event_ids)).execute()

        summary = get_flow("summary")
        assert raw_summary(summary) == raw_summary(before_dedup)
        assert sum(hour["in_count"] for hour in summary["hours"]) == 3
        assert sum(hour["out_count"] for hour in summary["hours"]) == 1
        assert raw_event_ids() == original_ids
        assert summary["dedup"]["unique_visitors"] == 2
        assert summary["dedup"]["repeat_entries"] == 1
        assert summary["dedup"]["coverage_rate"] == 1
        assert summary["dedup"]["hours"][0] == {"start": day_start, "new_visitors": 2, "cumulative_uv": 2}
        gate_uv = {g["gate_name"]: g["unique_visitors"] for g in summary["gates"]}
        assert gate_uv == {"北门": 2, "南门": 1}

        # The page requests first entries, even for a visitor whose first crossing was an exit.
        unique_events = get_flow("events", only_unique="true", direction="in")
        assert unique_events["total"] == 2
        assert {ev["event_id"] for ev in unique_events["events"]} == {"e1", "e2"}
        unique_page = get_flow("events", only_unique="true", direction="in", limit=1, offset=1)
        assert unique_page["total"] == 2
        assert [event["event_id"] for event in unique_page["events"]] == ["e1"]
        newest = unique_events["events"][0]
        older = get_flow(
            "events", only_unique="true", direction="in", limit=1,
            before_at=newest["occurred_at"], before_id=newest["event_id"],
        )
        assert older["total"] == 2
        assert older["events"] == unique_page["events"]

        # Events: visitor_id returns chronological timeline across w1 and w2
        timeline = get_flow("events", visitor_id=v1.visitor_id)
        assert [ev["event_id"] for ev in timeline["events"]] == ["e0", "e1", "e3"]
        assert [ev["visit_seq"] for ev in timeline["events"]] == [1, 1, 2]
        assert timeline["events"][0]["visitor_seq"] == 1
        records_page = get_flow("events", visitor_id=v1.visitor_id, limit=1, offset=2)
        assert records_page["total"] == 3
        assert [event["event_id"] for event in records_page["events"]] == ["e3"]
        assert get_flow("events", visitor_id=v1.visitor_id, offset=3)["events"] == []
        assert client.get(
            "/api/people-flow/events",
            query_string={"date": report_day, "workflow_id": w1.id, "offset": -1},
            headers=admin_headers,
        ).status_code == 400

        persist_crossings(w1.id, 1, "n1", [
            {
                "event_id": event_id, "gate_id": "g1", "gate_name": "北门", "direction": "in",
                "occurred_at": day_start + offset, "tracking_session_id": "s1", "track_id": offset,
                "dedup_status": status,
            }
            for event_id, offset, status in [
                ("e4", 240, DEDUP_STATUS_PENDING),
                ("e5", 300, DEDUP_STATUS_SKIPPED_LOW_QUALITY),
            ]
        ])
        partial_summary = get_flow("summary")
        assert sum(hour["in_count"] for hour in partial_summary["hours"]) == 5
        assert partial_summary["dedup"]["unique_visitors"] == 2
        assert partial_summary["dedup"]["repeat_entries"] == 1
        assert partial_summary["dedup"]["coverage_rate"] == 0.6
        assert partial_summary["dedup"]["pending_count"] == 1
        assert partial_summary["dedup"]["low_quality_count"] == 1
        assert raw_event_ids() == ["e5", "e4", *original_ids]

        # 3) Recompute endpoint permissions, validation, and reset behavior.
        assert client.post(
            "/api/people-flow/dedup/recompute", json={"date": report_day}, headers=member_headers,
        ).status_code == 403
        future_str = (today_date + timedelta(days=1)).isoformat()
        assert client.post("/api/people-flow/dedup/recompute", json={"date": future_str}, headers=admin_headers).status_code == 400
        ancient_str = (today_date - timedelta(days=365)).isoformat()
        assert client.post("/api/people-flow/dedup/recompute", json={"date": ancient_str}, headers=admin_headers).status_code == 400

        recompute = client.post("/api/people-flow/dedup/recompute", json={"date": report_day}, headers=admin_headers)
        assert recompute.status_code == 202
        assert recompute.json["queued_events"] == 6
        assert PeopleFlowVisitor.select().count() == 0
        statuses = {ev.dedup_status for ev in PeopleCrossingEvent.select()}
        assert statuses == {DEDUP_STATUS_PENDING}
        after_reset = get_flow("summary")
        assert after_reset["dedup"]["unique_visitors"] == 0
        assert after_reset["dedup"]["pending_count"] == 5
        assert raw_summary(after_reset) == raw_summary(partial_summary)
        assert raw_event_ids() == ["e5", "e4", *original_ids]
        for media in ("crop", "frame"):
            image = client.get(f"/api/people-flow/events/e3/{media}", headers=admin_headers)
            assert image.status_code == 200
            assert image.data == (tmp_path / crop_path).read_bytes()


def test_legacy_people_crossing_events_schema_migration_is_idempotent(tmp_path, monkeypatch):
    database = SqliteDatabase(tmp_path / "legacy.db")
    with database.connection_context():
        # Create a legacy people_crossing_events table missing the 6 dedup columns
        database.execute_sql(
            """
            CREATE TABLE people_crossing_events (
                event_id VARCHAR(64) PRIMARY KEY,
                workflow_id INTEGER NOT NULL,
                source_id INTEGER NOT NULL,
                node_id VARCHAR(255) NOT NULL,
                gate_id VARCHAR(255) NOT NULL,
                gate_name VARCHAR(255) NOT NULL,
                direction VARCHAR(16) NOT NULL,
                occurred_at REAL NOT NULL,
                tracking_session_id VARCHAR(64) NOT NULL,
                track_id INTEGER NOT NULL,
                crop_path VARCHAR(255),
                frame_path VARCHAR(255),
                crop_bbox VARCHAR(64)
            )
            """
        )

    create_tables = database.create_tables

    def check_index_columns_then_create_tables(models, **options):
        # SQLite can accept a missing quoted column as an index expression.
        # PostgreSQL requires both indexed columns to exist before this call.
        columns = {col.name for col in database.get_columns("people_crossing_events")}
        assert {"dedup_status", "visitor_id"} <= columns
        create_tables(models, **options)

    monkeypatch.setattr("app.setup_database.db", database)
    monkeypatch.setattr(database, "create_tables", check_index_columns_then_create_tables)
    with database.bind_ctx(_DATABASE_MODELS):
        setup_database()
        setup_database()
        verify_database_schema()
        with database.connection_context():
            indexed_columns = {
                tuple(index.columns) for index in database.get_indexes("people_crossing_events")
            }
            assert {("dedup_status", "occurred_at"), ("visitor_id", "occurred_at")} <= indexed_columns
