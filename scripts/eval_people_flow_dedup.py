#!/usr/bin/env python3
"""Offline threshold calibration and evaluation script for people-flow ReID deduplication.

Input dataset format (JSONL or CSV), one crossing event per row:
  Required columns/keys:
    - person_id: ground-truth person identifier (str/int)
    - source_id: camera/source id (int, default 1)
    - occurred_at: unix timestamp in seconds (float)
  Feature input (one of the following):
    - embedding: list of floats (JSON array in JSONL or JSON string in CSV)
    - image_path: path to person crop or full frame (optional `bbox`: [x1, y1, x2, y2] pixels or normalized)
      When image_path is provided without embedding, specify `--model-bundle-id` (or auto-select from DB).

Example:
  python3 scripts/eval_people_flow_dedup.py \\
      --dataset /path/to/labeled_crossings.jsonl \\
      --same-grid 0.66,0.70,0.72,0.75,0.78 \\
      --cross-grid 0.58,0.62,0.65,0.68,0.72
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.people_flow_dedup import (  # noqa: E402
    DailyVisitorIndex,
    evaluate_crop_quality,
    resolve_dedup_bundle,
)
from app.core.people_flow_dedup_config import PeopleFlowDedupConfig  # noqa: E402
from app.core.reid_inference import LocalReIdBackend  # noqa: E402


def _parse_float_grid(raw: str) -> List[float]:
    values = []
    for token in raw.split(","):
        token = token.strip()
        if token:
            values.append(round(float(token), 4))
    return sorted(set(values))


def _load_records(dataset_path: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if dataset_path.suffix.lower() == ".csv":
        with dataset_path.open("r", encoding="utf-8", newline="") as handle:
            for idx, row in enumerate(csv.DictReader(handle)):
                item: Dict[str, Any] = {
                    "event_id": row.get("event_id") or f"ev_{idx}",
                    "person_id": str(row["person_id"]).strip(),
                    "workflow_id": int(row.get("workflow_id") or 1),
                    "source_id": int(row.get("source_id") or 1),
                    "tracking_session_id": str(row.get("tracking_session_id") or ""),
                    "track_id": int(row["track_id"]) if row.get("track_id") not in (None, "") else idx + 1,
                    "direction": (row.get("direction") or "in").strip().lower(),
                    "occurred_at": float(row.get("occurred_at") or idx * 10.0),
                    "image_path": row.get("image_path") or "",
                }
                if row.get("bbox"):
                    item["bbox"] = json.loads(row["bbox"])
                if row.get("embedding"):
                    item["embedding"] = json.loads(row["embedding"])
                records.append(item)
    else:
        with dataset_path.open("r", encoding="utf-8") as handle:
            for idx, line in enumerate(handle):
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                records.append({
                    "event_id": str(row.get("event_id") or f"ev_{idx}"),
                    "person_id": str(row["person_id"]).strip(),
                    "workflow_id": int(row.get("workflow_id") or 1),
                    "source_id": int(row.get("source_id") or 1),
                    "tracking_session_id": str(row.get("tracking_session_id") or ""),
                    "track_id": int(row["track_id"]) if row.get("track_id") is not None else idx + 1,
                    "direction": str(row.get("direction") or "in").strip().lower(),
                    "occurred_at": float(row.get("occurred_at") or idx * 10.0),
                    "image_path": str(row.get("image_path") or ""),
                    "bbox": row.get("bbox"),
                    "embedding": row.get("embedding"),
                })
    records.sort(key=lambda item: (item["occurred_at"], item["event_id"]))
    return records


def _attach_embeddings(
    records: List[Dict[str, Any]],
    *,
    model_bundle_id: Optional[int],
    reid_backend: str,
    min_crop_height: int,
) -> Tuple[List[Dict[str, Any]], int]:
    need_extract = any(rec.get("embedding") is None for rec in records)
    backend = None
    dimension = 512
    if need_extract:
        cfg = PeopleFlowDedupConfig(
            enabled=True,
            model_bundle_id=model_bundle_id,
            reid_backend=reid_backend,
            min_crop_height=min_crop_height,
        )
        bundle, runtime_name, _artifact, _caps = resolve_dedup_bundle(cfg)
        dimension = int(bundle.embedding_dimension or 512)
        backend = LocalReIdBackend(
            bundle=bundle,
            backend=runtime_name,
            config={"reid_min_box_height": min_crop_height},
        )
        print(f"Loaded ReID model bundle: {bundle.name} ({bundle.contract_id}, backend={runtime_name})")

    prepared: List[Dict[str, Any]] = []
    try:
        for rec in records:
            item = dict(rec)
            if item.get("embedding") is not None:
                vec = np.asarray(item["embedding"], dtype=np.float32).reshape(-1)
                norm = float(np.linalg.norm(vec))
                item["vec"] = (vec / norm) if norm > 1e-12 else None
                item["crop_height"] = int(item.get("crop_height") or 128)
                if item["vec"] is not None:
                    dimension = int(item["vec"].size)
            elif item.get("image_path") and backend is not None:
                img = cv2.imread(str(item["image_path"]))
                if img is None:
                    item["vec"] = None
                    item["crop_height"] = 0
                else:
                    h, w = int(img.shape[0]), int(img.shape[1])
                    bbox = item.get("bbox")
                    if bbox and len(bbox) == 4:
                        coords = [float(v) for v in bbox]
                        if max(coords) <= 1.05:
                            px_box = [coords[0] * w, coords[1] * h, coords[2] * w, coords[3] * h]
                        else:
                            px_box = coords
                    else:
                        px_box = [0.0, 0.0, float(w), float(h)]
                    ok, _reason, box_h = evaluate_crop_quality(img, px_box, min_crop_height=min_crop_height)
                    item["crop_height"] = box_h
                    if ok:
                        frame_rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
                        res = backend.infer(frame_rgb, [px_box])
                        details = res.get("details") if isinstance(res, dict) else None
                        raw_vec = details[0].get("embedding") if details and isinstance(details[0], dict) else None
                        if raw_vec is not None:
                            arr = np.asarray(raw_vec, dtype=np.float32).reshape(-1)
                            norm = float(np.linalg.norm(arr))
                            item["vec"] = (arr / norm) if norm > 1e-12 else None
                        else:
                            item["vec"] = None
                    else:
                        item["vec"] = None
            else:
                item["vec"] = None
                item["crop_height"] = 0
            prepared.append(item)
    finally:
        if backend is not None:
            backend.cleanup()
    return prepared, dimension


def evaluate_threshold_pair(
    records: Sequence[Dict[str, Any]],
    *,
    dimension: int,
    same_threshold: float,
    cross_threshold: float,
    min_crop_height: int,
    min_cross_camera_seconds: float,
) -> Dict[str, float]:
    cfg = PeopleFlowDedupConfig(
        enabled=True,
        same_camera_threshold=same_threshold,
        cross_camera_threshold=cross_threshold,
        min_crop_height=min_crop_height,
        min_cross_camera_seconds=min_cross_camera_seconds,
    )
    index = DailyVisitorIndex("eval", 0, "eval-contract", dimension=dimension)

    assigned_pairs: List[Tuple[str, str]] = []  # (ground_truth_person_id, predicted_visitor_id)
    skipped = 0
    for rec in records:
        vec = rec.get("vec")
        if vec is None:
            skipped += 1
            continue
        decision = index.assign(
            event_id=rec["event_id"],
            workflow_id=rec["workflow_id"],
            source_id=rec["source_id"],
            tracking_session_id=rec["tracking_session_id"],
            track_id=rec["track_id"],
            direction=rec["direction"],
            occurred_at=rec["occurred_at"],
            embedding=vec,
            crop_height=rec.get("crop_height", 128),
            from_track_ema=False,
            config=cfg,
        )
        if decision is None:
            skipped += 1
            continue
        assigned_pairs.append((rec["person_id"], decision.visitor_id))

    true_uv = len({gt for gt, _ in assigned_pairs})
    pred_uv = len({pred for _, pred in assigned_pairs})
    uv_abs_err = abs(pred_uv - true_uv) / float(true_uv) if true_uv > 0 else 0.0

    # Pairwise false-merge (different gt in same cluster) and false-split (same gt in different clusters)
    same_gt_total = 0
    false_splits = 0
    diff_gt_total = 0
    false_merges = 0
    n = len(assigned_pairs)
    for i in range(n):
        gt_i, pred_i = assigned_pairs[i]
        for j in range(i + 1, n):
            gt_j, pred_j = assigned_pairs[j]
            if gt_i == gt_j:
                same_gt_total += 1
                if pred_i != pred_j:
                    false_splits += 1
            else:
                diff_gt_total += 1
                if pred_i == pred_j:
                    false_merges += 1

    false_split_rate = false_splits / float(same_gt_total) if same_gt_total > 0 else 0.0
    false_merge_rate = false_merges / float(diff_gt_total) if diff_gt_total > 0 else 0.0
    # Composite objective prioritizes low UV error and penalizes false merges heavily
    objective = uv_abs_err + 1.5 * false_merge_rate + 0.5 * false_split_rate

    return {
        "same_threshold": same_threshold,
        "cross_threshold": cross_threshold,
        "true_uv": float(true_uv),
        "pred_uv": float(pred_uv),
        "uv_error_pct": uv_abs_err * 100.0,
        "false_merge_pct": false_merge_rate * 100.0,
        "false_split_pct": false_split_rate * 100.0,
        "skipped": float(skipped),
        "objective": objective,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Calibrate people-flow ReID dedup thresholds offline.")
    parser.add_argument("--dataset", required=True, type=Path, help="Path to labeled JSONL or CSV file")
    parser.add_argument("--model-bundle-id", type=int, default=None, help="Optional ReID bundle ID for image extraction")
    parser.add_argument("--reid-backend", default="auto", help="ReID runtime backend (auto/onnxruntime/tensorrt/rknn)")
    parser.add_argument("--same-grid", default="0.68,0.70,0.72,0.74,0.76,0.78", help="Comma-separated same-camera thresholds")
    parser.add_argument("--cross-grid", default="0.60,0.63,0.65,0.68,0.70,0.72", help="Comma-separated cross-camera thresholds")
    parser.add_argument("--min-crop-height", type=int, default=48)
    parser.add_argument("--min-cross-camera-seconds", type=float, default=2.0)
    args = parser.parse_args(argv)

    records = _load_records(args.dataset)
    if not records:
        print("Dataset is empty.", file=sys.stderr)
        return 1

    prepared, dimension = _attach_embeddings(
        records,
        model_bundle_id=args.model_bundle_id,
        reid_backend=args.reid_backend,
        min_crop_height=args.min_crop_height,
    )

    same_values = _parse_float_grid(args.same_grid)
    cross_values = _parse_float_grid(args.cross_grid)

    results: List[Dict[str, float]] = []
    for same_th in same_values:
        for cross_th in cross_values:
            if cross_th > same_th:
                continue
            results.append(
                evaluate_threshold_pair(
                    prepared,
                    dimension=dimension,
                    same_threshold=same_th,
                    cross_threshold=cross_th,
                    min_crop_height=args.min_crop_height,
                    min_cross_camera_seconds=args.min_cross_camera_seconds,
                )
            )

    results.sort(key=lambda row: (row["objective"], row["uv_error_pct"], row["false_merge_pct"]))

    print(
        f"\nEvaluated {len(prepared)} events across {len(results)} threshold pairs:\n"
        f"{'SameTh':>7} {'CrossTh':>8} {'TrueUV':>7} {'PredUV':>7} "
        f"{'UVErr%':>8} {'FMerge%':>8} {'FSplit%':>8} {'Skip':>5}"
    )
    print("-" * 66)
    for row in results[:15]:
        print(
            f"{row['same_threshold']:7.2f} {row['cross_threshold']:8.2f} "
            f"{int(row['true_uv']):7d} {int(row['pred_uv']):7d} "
            f"{row['uv_error_pct']:7.2f}% {row['false_merge_pct']:7.2f}% "
            f"{row['false_split_pct']:7.2f}% {int(row['skipped']):5d}"
        )

    if results:
        best = results[0]
        print(
            f"\nRecommended thresholds: same_camera_threshold={best['same_threshold']:.2f}, "
            f"cross_camera_threshold={best['cross_threshold']:.2f} "
            f"(UV error={best['uv_error_pct']:.2f}%, false_merge={best['false_merge_pct']:.2f}%, "
            f"false_split={best['false_split_pct']:.2f}%)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
