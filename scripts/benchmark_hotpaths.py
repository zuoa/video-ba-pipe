#!/usr/bin/env python3
"""Empirical hot-path benchmark suite for video-ba-pipe.

Measures latency (ms), throughput (ops/s or FPS), and peak Python memory (tracemalloc KB)
across the major CPU/DB hot paths of the pipeline.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _measure(
    name: str,
    fn: Callable[[], Any],
    *,
    warmup: int = 2,
    repeats: int = 10,
    unit: str = "frame",
) -> Dict[str, Any]:
    for _ in range(warmup):
        fn()
    gc.collect()

    tracemalloc.start()
    fn()
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    samples_ms: List[float] = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        t1 = time.perf_counter()
        samples_ms.append((t1 - t0) * 1000.0)

    median_ms = statistics.median(samples_ms)
    mean_ms = statistics.mean(samples_ms)
    p95_ms = sorted(samples_ms)[min(len(samples_ms) - 1, int(len(samples_ms) * 0.95))]
    throughput = 1000.0 / median_ms if median_ms > 0 else float("inf")
    return {
        "name": name,
        "unit": unit,
        "median_ms": round(median_ms, 4),
        "mean_ms": round(mean_ms, 4),
        "p95_ms": round(p95_ms, 4),
        "throughput_per_s": round(throughput, 2),
        "peak_mem_kb": round(peak_bytes / 1024.0, 2),
        "repeats": repeats,
    }


def bench_yolo_dfl_postprocess() -> Dict[str, Any]:
    from app.user_scripts.common.yolo_backends import YoloOutputAdapter

    rng = np.random.default_rng(42)
    outputs = []
    for grid in (80, 40, 20):
        box_head = rng.standard_normal((1, 64, grid, grid), dtype=np.float32)
        cls_head = np.full((1, 80, grid, grid), -6.0, dtype=np.float32)
        # Sprinkle ~12 realistic high-confidence detections across scales
        for idx in range(4):
            y = int((idx * 17 + 3) % grid)
            x = int((idx * 29 + 5) % grid)
            cls_head[0, idx % 80, y, x] = 2.5
        outputs.extend([box_head, cls_head])

    adapter = YoloOutputAdapter(
        model_info={},
        config={
            "confidence": 0.25,
            "nms_iou": 0.45,
            "postprocess_profile": "head_dfl",
            "model_postprocess": {
                "layout": "channels_first",
                "reg_max": 16,
                "strides": [8, 16, 32],
                "apply_sigmoid": True,
            },
        },
        classes={i: f"cls_{i}" for i in range(80)},
        input_width=640,
        input_height=640,
    )

    def run():
        return adapter.parse(
            outputs=outputs,
            frame_shape=(1080, 1920, 3),
            input_width=640,
            input_height=640,
            scale=640.0 / 1920.0,
            pad_x=0,
            pad_y=140,
        )

    return _measure("yolo_dfl_postprocess_640x640_8400cells", run, warmup=2, repeats=10, unit="frame")


def bench_yolo_anchor_postprocess() -> Dict[str, Any]:
    from app.user_scripts.common.yolo_backends import YoloOutputAdapter

    rng = np.random.default_rng(43)
    outputs = []
    for grid in (80, 40, 20):
        head = np.full((1, 3, grid, grid, 85), -6.0, dtype=np.float32)
        head[..., :4] = rng.standard_normal((1, 3, grid, grid, 4), dtype=np.float32) * 0.2
        for idx in range(4):
            a = idx % 3
            y = int((idx * 13 + 2) % grid)
            x = int((idx * 23 + 7) % grid)
            head[0, a, y, x, 4] = 2.5
            head[0, a, y, x, 5 + (idx % 80)] = 2.2
        outputs.append(head)

    adapter = YoloOutputAdapter(
        model_info={},
        config={
            "confidence": 0.25,
            "nms_iou": 0.45,
            "postprocess_profile": "head_anchor_based",
            "model_postprocess": {
                "strides": [8, 16, 32],
                "anchors": [
                    [[10, 13], [16, 30], [33, 23]],
                    [[30, 61], [62, 45], [59, 119]],
                    [[116, 90], [156, 198], [373, 326]],
                ],
                "apply_sigmoid": True,
            },
        },
        classes={i: f"cls_{i}" for i in range(80)},
        input_width=640,
        input_height=640,
    )

    def run():
        return adapter.parse(
            outputs=outputs,
            frame_shape=(1080, 1920, 3),
            input_width=640,
            input_height=640,
            scale=640.0 / 1920.0,
            pad_x=0,
            pad_y=140,
        )

    return _measure("yolo_anchor_postprocess_25200cells", run, warmup=2, repeats=8, unit="frame")


def bench_unicode_visualize() -> Dict[str, Any]:
    from app.core.algorithm import BaseAlgorithm

    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    detections = [
        {
            "box": [60 + (i % 10) * 175, 80 + (i // 10) * 180, 200 + (i % 10) * 175, 240 + (i // 10) * 180],
            "label": f"人员#{i} 徘徊告警",
            "confidence": 0.87,
        }
        for i in range(40)
    ]
    roi_regions = [
        {
            "name": "入口热区",
            "polygon": [[100, 100], [1820, 100], [1820, 980], [100, 980]],
            "mode": "post_filter",
        }
    ]

    def run():
        return BaseAlgorithm.visualize(frame, detections, roi_regions=roi_regions)

    return _measure("unicode_visualize_1080p_40labels", run, warmup=1, repeats=6, unit="frame")


def bench_roi_ioa_filter() -> Dict[str, Any]:
    from app.user_scripts.common.roi import filter_items_by_regions

    rng = np.random.default_rng(44)
    roi_regions = [
        {
            "name": "主区域",
            "polygon": [[200, 150], [1720, 150], [1720, 930], [200, 930]],
            "mode": "post_filter",
        }
    ]
    items = []
    for i in range(200):
        x1 = int(rng.integers(0, 1200))
        y1 = int(rng.integers(0, 600))
        w = int(rng.integers(250, 650))
        h = int(rng.integers(200, 450))
        items.append({"box": [x1, y1, x1 + w, y1 + h], "label": "person", "confidence": 0.8})

    def run():
        return filter_items_by_regions(
            items,
            frame_shape=(1080, 1920, 3),
            roi_regions=roi_regions,
            metric="ioa",
            threshold=0.3,
        )

    return _measure("roi_ioa_filter_1080p_200boxes", run, warmup=2, repeats=15, unit="frame")


def bench_face_gallery_search() -> Dict[str, Any]:
    from app.core.face_gallery import GalleryIndex

    rng = np.random.default_rng(45)
    num_people = 10_000
    templates_per_person = 3
    total = num_people * templates_per_person
    mat = rng.standard_normal((total, 512), dtype=np.float32)
    mat /= np.linalg.norm(mat, axis=1, keepdims=True)
    people = [
        (i // templates_per_person + 1, f"P{i // templates_per_person + 1:05d}", f"人员{i // templates_per_person + 1}")
        for i in range(total)
    ]
    index = GalleryIndex(gallery_id=1, gallery_version=1, matrix=mat, people=people)
    query = rng.standard_normal(512, dtype=np.float32)
    query /= np.linalg.norm(query)

    def run():
        return index.search(query, top_k=5)

    return _measure("face_gallery_search_30k_templates", run, warmup=2, repeats=15, unit="query")


def bench_scrfd_decode() -> Dict[str, Any]:
    from app.core.face_inference import _decode_scrfd_outputs

    rng = np.random.default_rng(46)
    outputs = []
    # Standard SCRFD 640x640: strides 8, 16, 32 with 2 anchors each -> 16,800 anchors
    scores_list, boxes_list, kps_list = [], [], []
    for stride in (8, 16, 32):
        n = (640 // stride) * (640 // stride) * 2
        s = np.full((n, 1), 0.01, dtype=np.float32)
        s[:3, 0] = 0.92
        b = rng.uniform(0.5, 4.0, size=(n, 4)).astype(np.float32)
        k = rng.uniform(-2.0, 2.0, size=(n, 10)).astype(np.float32)
        scores_list.append(s)
        boxes_list.append(b)
        kps_list.append(k)
    outputs = scores_list + boxes_list + kps_list

    import inspect
    supports_conf = "confidence" in inspect.signature(_decode_scrfd_outputs).parameters

    def run():
        if supports_conf:
            return _decode_scrfd_outputs(outputs, 640, 640, confidence=0.5)
        boxes, scores, landmarks = _decode_scrfd_outputs(outputs, 640, 640)
        mask = scores >= 0.5
        return boxes[mask], scores[mask], landmarks[mask]

    return _measure("scrfd_decode_16800_anchors", run, warmup=2, repeats=20, unit="frame")


def bench_tracker_reid_association() -> Dict[str, Any]:
    from collections import deque
    from app.user_scripts.common.tracker import ParsedDetection, Track, associate_by_iou
    from app.user_scripts.common.bot_sort_reid_tracker import (
        BoTSortReIdTracker,
        LostTrack,
        TrackAppearance,
    )

    rng = np.random.default_rng(47)
    num_tracks = 120
    num_dets = 80
    tracks = []
    for i in range(num_tracks):
        x1 = float(rng.uniform(0, 1700))
        y1 = float(rng.uniform(0, 900))
        tracks.append(
            Track(
                track_id=i + 1,
                box=[x1, y1, x1 + 80.0, y1 + 160.0],
                label="person",
                confidence=0.9,
                last_seen_ts=100.0,
            )
        )
    dets = []
    det_features = []
    for i in range(num_dets):
        x1 = float(rng.uniform(0, 1700))
        y1 = float(rng.uniform(0, 900))
        emb = rng.standard_normal(512).astype(np.float32)
        emb /= np.linalg.norm(emb)
        dets.append(
            ParsedDetection(
                box=[x1, y1, x1 + 80.0, y1 + 160.0],
                score=0.9,
                label="person",
                track_id=None,
                payload={"box": [x1, y1, x1 + 80.0, y1 + 160.0], "label": "person", "confidence": 0.9},
            )
        )
        det_features.append(emb)

    tracker = BoTSortReIdTracker(max_tracks=256, reid_memory_seconds=30.0)
    for i in range(180):
        vec = rng.standard_normal(512).astype(np.float32)
        vec /= np.linalg.norm(vec)
        app = TrackAppearance(ema=vec.copy(), gallery=deque([vec.copy() for _ in range(6)], maxlen=8))
        x1 = float(rng.uniform(0, 1700))
        y1 = float(rng.uniform(0, 900))
        tr = Track(
            track_id=1000 + i,
            box=[x1, y1, x1 + 80.0, y1 + 160.0],
            label="person",
            confidence=0.9,
            last_seen_ts=98.0,
        )
        tracker.lost[1000 + i] = LostTrack(track=tr, appearance=app, lost_at=98.0)

    track_boxes = [t.box for t in tracks]
    det_boxes = [d.box for d in dets]
    det_clean = [True] * 40

    def run():
        m1 = associate_by_iou(track_boxes, det_boxes, iou_threshold=0.3, max_center_dist_ratio=2.0)
        # Re-populate lost tracks if any got popped by reactivation (none should match random vectors)
        metrics = {
            "rejected_overlaps": 0,
            "occlusion_recoveries": 0,
            "motion_recoveries": 0,
            "reid_reactivations": 0,
        }
        m2 = tracker._reassociate(
            [],
            dets[:40],
            det_features[:40],
            det_clean,
            timestamp=100.0,
            metrics=metrics,
        )
        return len(m1[0]), len(m2[0])

    return _measure("tracker_iou_and_reid_reassociate_180lost", run, warmup=2, repeats=10, unit="frame")


def bench_window_detector() -> Dict[str, Any]:
    from app.core.window_detector import WindowDetector

    wd = WindowDetector()
    wd.load_trigger_condition(
        source_id=1,
        node_id="alert_1",
        trigger_config={
            "enable": True,
            "window_size": 60.0,
            "mode": "ratio",
            "threshold": 0.3,
        },
    )
    t0 = 1_700_000_000.0
    for i in range(2500):
        wd.add_record(1, "alert_1", timestamp=t0 + i * 0.02, has_detection=(i % 3 == 0))

    step = [0]

    def run():
        base = t0 + 50.0 + step[0] * 2.0
        step[0] += 1
        out = False
        for j in range(100):
            ts = base + j * 0.02
            wd.add_record(1, "alert_1", timestamp=ts, has_detection=(j % 2 == 0))
            out, _ = wd.check_condition(1, "alert_1", current_time=ts)
        return out

    return _measure("window_detector_100frames_2500buf", run, warmup=1, repeats=10, unit="100-frames")


def bench_builtin_iou_check() -> Dict[str, Any]:
    from app.core.builtin_functions import BuiltinFunction

    rng = np.random.default_rng(48)
    det_a = [
        {"box": [float(x), float(y), float(x + 80), float(y + 120)], "label": "person", "confidence": 0.9}
        for x, y in zip(rng.uniform(0, 1500, 150), rng.uniform(0, 900, 150))
    ]
    det_b = [
        {"box": [float(x), float(y), float(x + 80), float(y + 120)], "label": "helmet", "confidence": 0.9}
        for x, y in zip(rng.uniform(0, 1500, 150), rng.uniform(0, 900, 150))
    ]

    def run():
        return BuiltinFunction.iou_check(det_a, det_b, {"threshold": 0.3, "operator": "greater_than"})

    return _measure("builtin_iou_check_150x150", run, warmup=2, repeats=15, unit="frame")


def bench_people_flow_dedup_search() -> Dict[str, Any]:
    from app.core.people_flow_dedup import DailyVisitorIndex, VisitorEntry

    rng = np.random.default_rng(49)
    idx = DailyVisitorIndex(
        day_key="2026-06-15",
        day_start=1_700_000_000,
        model_contract="osnet_x0_25",
        dimension=512,
    )
    n_visitors = 15_000
    vecs = rng.standard_normal((n_visitors, 512)).astype(np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    for i in range(n_visitors):
        vid = f"v_{i}"
        entry = VisitorEntry(
            visitor_id=vid,
            visitor_seq=i + 1,
            ema=vecs[i],
            prototype_slots={1: vecs[i]},
            first_seen_at=1_700_000_000.0 + i,
            last_seen_at=1_700_000_000.0 + i,
            first_source_id=1,
            last_source_id=1,
            first_workflow_id=1,
            crossing_count=1,
            in_count=1,
        )
        idx._register_visitor(entry)

    query = rng.standard_normal(512).astype(np.float32)
    query /= np.linalg.norm(query)

    import inspect
    sig = inspect.signature(idx._compute_candidate_scores)
    supports_min_score = "min_score" in sig.parameters

    def run():
        if supports_min_score:
            return idx._compute_candidate_scores(query, min_score=0.65)
        return idx._compute_candidate_scores(query)

    return _measure("people_flow_dedup_search_15k_visitors", run, warmup=2, repeats=15, unit="query")


def bench_alert_trend_query() -> Dict[str, Any]:
    from peewee import SqliteDatabase
    from app.core.database_models import Alert, VideoSource, Workflow
    from app.core.alert_stats import build_alert_trend, get_alert_period_spec

    # Use a temporary file-backed SQLite database populated with 50,000 alerts
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_path = tmp.name
    tmp.close()
    test_db = SqliteDatabase(tmp_path)
    models = [VideoSource, Workflow, Alert]
    old_dbs = {m: m._meta.database for m in models}
    try:
        test_db.bind(models)
        test_db.connect()
        test_db.create_tables(models)

        now = datetime(2026, 6, 15, 14, 30, 0)
        src1 = VideoSource.create(
            name="cam1",
            source_code="cam1",
            source_url="rtsp://127.0.0.1/1",
            source_decode_width=640,
            source_decode_height=360,
            source_fps=10,
            status="RUNNING",
        )
        src2 = VideoSource.create(
            name="cam2",
            source_code="cam2",
            source_url="rtsp://127.0.0.1/2",
            source_decode_width=640,
            source_decode_height=360,
            source_fps=10,
            status="RUNNING",
        )
        wf = Workflow.create(
            name="wf1",
            data_json="{}",
            created_at=now,
            updated_at=now,
        )

        rows = []
        base = now - timedelta(days=29)
        for i in range(50_000):
            ts = base + timedelta(seconds=i * 50)
            rows.append(
                {
                    "video_source": src1.id if (i % 3) else src2.id,
                    "workflow": wf.id,
                    "alert_time": ts,
                    "alert_type": "person",
                    "alert_level": "warning",
                    "alert_message": f"检测到人员告警 #{i} " + ("detail " * 12),
                    "window_stats": '{"total": 30, "detections": 15, "ratio": 0.5}',
                    "detection_images": '["frame_a.jpg", "frame_b.jpg"]',
                }
            )
        with test_db.atomic():
            for start in range(0, len(rows), 1000):
                Alert.insert_many(rows[start : start + 1000]).execute()

        # Benchmark the exact pattern used in app/web/webapp.py get_alert_trend & get_alert_channel_stats
        from app.core import alert_stats as alert_stats_mod

        has_sql_pushdown = hasattr(alert_stats_mod, "query_alert_trend")

        def run():
            if has_sql_pushdown:
                trend = alert_stats_mod.query_alert_trend(
                    Alert.select(),
                    period="month",
                    now=now,
                    database=test_db,
                )
                ch = alert_stats_mod.query_alert_channel_stats(
                    Alert.select(),
                    period="month",
                    now=now,
                )
                return sum(b["count"] for b in trend["buckets"]), len(ch)
            spec = get_alert_period_spec("month", now=now)
            alerts = list(
                Alert.select().where(
                    (Alert.alert_time >= spec.start) & (Alert.alert_time < spec.end)
                )
            )
            trend = build_alert_trend("month", [a.alert_time for a in alerts], now=now)
            counts: Dict[int, int] = {}
            for a in alerts:
                sid = a.video_source_id
                counts[sid] = counts.get(sid, 0) + 1
            return sum(b["count"] for b in trend["buckets"]), len(counts)

        return _measure("alert_trend_and_channel_stats_50k_rows", run, warmup=1, repeats=6, unit="request")
    finally:
        test_db.close()
        for m, old_db in old_dbs.items():
            m._meta.database = old_db
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


ALL_BENCHMARKS = [
    bench_yolo_dfl_postprocess,
    bench_yolo_anchor_postprocess,
    bench_unicode_visualize,
    bench_roi_ioa_filter,
    bench_face_gallery_search,
    bench_scrfd_decode,
    bench_tracker_reid_association,
    bench_window_detector,
    bench_builtin_iou_check,
    bench_people_flow_dedup_search,
    bench_alert_trend_query,
]


def main():
    parser = argparse.ArgumentParser(description="Benchmark video-ba-pipe hot paths")
    parser.add_argument("--json-out", type=str, default="", help="Write raw JSON results to path")
    parser.add_argument("--compare", type=str, default="", help="Compare against baseline JSON path")
    args = parser.parse_args()

    results = [fn() for fn in ALL_BENCHMARKS]

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(results, indent=2), encoding="utf-8")

    baseline_map: Dict[str, Dict[str, Any]] = {}
    if args.compare and os.path.isfile(args.compare):
        for item in json.loads(Path(args.compare).read_text(encoding="utf-8")):
            baseline_map[item["name"]] = item

    if baseline_map:
        print(f"{'Benchmark':<42} | {'Before (ms)':>11} | {'After (ms)':>10} | {'Speedup':>9} | {'Mem Before':>10} | {'Mem After':>10}")
        print("-" * 108)
        total_before = 0.0
        total_after = 0.0
        for r in results:
            b = baseline_map.get(r["name"])
            if b:
                sp = b["median_ms"] / r["median_ms"] if r["median_ms"] > 0 else float("inf")
                total_before += b["median_ms"]
                total_after += r["median_ms"]
                print(
                    f"{r['name']:<42} | {b['median_ms']:>11.3f} | {r['median_ms']:>10.3f} | {sp:>8.1f}x | {b['peak_mem_kb']:>8.1f}KB | {r['peak_mem_kb']:>8.1f}KB"
                )
        print("-" * 108)
        overall_sp = total_before / total_after if total_after > 0 else float("inf")
        print(f"{'TOTAL COMPOSITE PIPELINE WORKLOAD':<42} | {total_before:>11.3f} | {total_after:>10.3f} | {overall_sp:>8.1f}x |")
    else:
        print(f"{'Benchmark':<42} | {'Median (ms)':>11} | {'P95 (ms)':>10} | {'Ops/s':>10} | {'Peak Mem':>10}")
        print("-" * 96)
        for r in results:
            print(
                f"{r['name']:<42} | {r['median_ms']:>11.3f} | {r['p95_ms']:>10.3f} | {r['throughput_per_s']:>10.1f} | {r['peak_mem_kb']:>8.1f}KB"
            )


if __name__ == "__main__":
    main()
