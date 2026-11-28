#!/usr/bin/env python3
"""Offline video / MOT evaluation tool for single-camera person ReID tracking.

Supports:
- MOTChallenge ground-truth & detection text files (--gt / --det)
- Pipeline recorded detection JSONL (--det-jsonl)
- Real ReID embedding extraction via app.core.reid_inference.ReIdEmbedder (--reid-model + --video/--images)
- Cached embeddings (--embeddings-cache)
- Deterministic synthetic multi-person benchmark (--synthetic-reid) covering occlusion, crossing, and re-entry
- A/B comparison across backends (--compare bytetrack,iou)
- CI threshold gating (--assert-gates gates.json) and JSON / Markdown report generation
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import linear_sum_assignment

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.user_scripts.common.tracker import create_tracker


def box_iou_matrix(boxes_a: np.ndarray, boxes_b: np.ndarray) -> np.ndarray:
    if len(boxes_a) == 0 or len(boxes_b) == 0:
        return np.zeros((len(boxes_a), len(boxes_b)), dtype=np.float64)
    a = np.asarray(boxes_a, dtype=np.float64)
    b = np.asarray(boxes_b, dtype=np.float64)
    xx1 = np.maximum(a[:, None, 0], b[None, :, 0])
    yy1 = np.maximum(a[:, None, 1], b[None, :, 1])
    xx2 = np.minimum(a[:, None, 2], b[None, :, 2])
    yy2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter_w = np.maximum(0.0, xx2 - xx1)
    inter_h = np.maximum(0.0, yy2 - yy1)
    inter = inter_w * inter_h
    area_a = np.maximum(0.0, a[:, 2] - a[:, 0]) * np.maximum(0.0, a[:, 3] - a[:, 1])
    area_b = np.maximum(0.0, b[:, 2] - b[:, 0]) * np.maximum(0.0, b[:, 3] - b[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    return np.where(union > 0.0, inter / union, 0.0)


def _match_frame(
    gt_items: List[Dict[str, Any]],
    pred_items: List[Dict[str, Any]],
    iou_threshold: float,
) -> Tuple[List[Tuple[int, int, float]], List[int], List[int]]:
    if not gt_items or not pred_items:
        return [], list(range(len(gt_items))), list(range(len(pred_items)))
    gt_boxes = np.asarray([item["box"] for item in gt_items], dtype=np.float64)
    pred_boxes = np.asarray([item["box"] for item in pred_items], dtype=np.float64)
    iou = box_iou_matrix(gt_boxes, pred_boxes)
    cost = 1.0 - iou
    cost = np.where(iou >= iou_threshold, cost, 1e6)
    rows, cols = linear_sum_assignment(cost)
    matches: List[Tuple[int, int, float]] = []
    matched_gt = set()
    matched_pred = set()
    for r, c in zip(rows, cols):
        if iou[r, c] >= iou_threshold:
            matches.append((int(r), int(c), float(iou[r, c])))
            matched_gt.add(int(r))
            matched_pred.add(int(c))
    unmatched_gt = [i for i in range(len(gt_items)) if i not in matched_gt]
    unmatched_pred = [j for j in range(len(pred_items)) if j not in matched_pred]
    return matches, unmatched_gt, unmatched_pred


def _compute_hota_at_alpha(
    frames: List[int],
    gt_by_frame: Dict[int, List[Dict[str, Any]]],
    pred_by_frame: Dict[int, List[Dict[str, Any]]],
    alpha: float,
) -> Tuple[float, float, float, float]:
    tp = 0
    fp = 0
    fn = 0
    loc_sum = 0.0
    gt_counts: Dict[int, int] = defaultdict(int)
    pred_counts: Dict[int, int] = defaultdict(int)
    pair_counts: Dict[Tuple[int, int], int] = defaultdict(int)
    matched_pairs: List[Tuple[int, int]] = []

    for frame_idx in frames:
        gts = gt_by_frame.get(frame_idx, [])
        preds = pred_by_frame.get(frame_idx, [])
        for g in gts:
            gt_counts[int(g["id"])] += 1
        for p in preds:
            pred_counts[int(p["id"])] += 1
        matches, u_gt, u_pred = _match_frame(gts, preds, alpha)
        tp += len(matches)
        fn += len(u_gt)
        fp += len(u_pred)
        for r, c, iou_val in matches:
            gid = int(gts[r]["id"])
            pid = int(preds[c]["id"])
            pair_counts[(gid, pid)] += 1
            matched_pairs.append((gid, pid))
            loc_sum += iou_val

    det_denom = tp + fp + fn
    det_a = (tp / det_denom) if det_denom > 0 else 0.0
    loc_a = (loc_sum / tp) if tp > 0 else 0.0
    if tp == 0:
        return 0.0, det_a, 0.0, loc_a

    ass_sum = 0.0
    for gid, pid in matched_pairs:
        tpa = pair_counts[(gid, pid)]
        fna = gt_counts[gid] - tpa
        fpa = pred_counts[pid] - tpa
        denom = tpa + fna + fpa
        ass_sum += (tpa / denom) if denom > 0 else 0.0
    ass_a = ass_sum / tp
    hota = math.sqrt(max(0.0, det_a * ass_a))
    return hota, det_a, ass_a, loc_a


def evaluate_tracking(
    gt_by_frame: Dict[int, List[Dict[str, Any]]],
    pred_by_frame: Dict[int, List[Dict[str, Any]]],
    iou_threshold: float = 0.5,
    reentry_gap_frames: int = 20,
) -> Dict[str, Any]:
    """Compute HOTA, MOTA, IDF1, IDSW, Fragmentations, Reactivation Accuracy, and Wrong Merge Rate."""
    frames = sorted(set(gt_by_frame.keys()) | set(pred_by_frame.keys()))
    total_gt = 0
    total_pred = 0
    total_tp = 0
    total_fp = 0
    total_fn = 0
    id_switches = 0
    fragmentations = 0
    iou_sum = 0.0

    last_gt_pred: Dict[int, int] = {}
    last_gt_matched_frame: Dict[int, int] = {}
    gt_was_tracked: Dict[int, bool] = {}

    gt_frame_matches: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
    pred_gt_sets: Dict[int, set] = defaultdict(set)
    gt_total_frames: Dict[int, int] = defaultdict(int)
    pred_total_frames: Dict[int, int] = defaultdict(int)
    co_occurrence: Dict[Tuple[int, int], int] = defaultdict(int)

    for frame_idx in frames:
        gts = gt_by_frame.get(frame_idx, [])
        preds = pred_by_frame.get(frame_idx, [])
        total_gt += len(gts)
        total_pred += len(preds)
        for g in gts:
            gt_total_frames[int(g["id"])] += 1
        for p in preds:
            pred_total_frames[int(p["id"])] += 1

        matches, u_gt, u_pred = _match_frame(gts, preds, iou_threshold)
        total_tp += len(matches)
        total_fn += len(u_gt)
        total_fp += len(u_pred)

        matched_gt_ids = set()
        for r, c, iou_val in matches:
            gid = int(gts[r]["id"])
            pid = int(preds[c]["id"])
            matched_gt_ids.add(gid)
            iou_sum += iou_val
            co_occurrence[(gid, pid)] += 1
            gt_frame_matches[gid].append((frame_idx, pid))
            pred_gt_sets[pid].add(gid)

            if gid in last_gt_pred:
                if last_gt_pred[gid] != pid:
                    id_switches += 1
                if not gt_was_tracked.get(gid, True):
                    fragmentations += 1
            last_gt_pred[gid] = pid
            last_gt_matched_frame[gid] = frame_idx
            gt_was_tracked[gid] = True

        for r in u_gt:
            gid = int(gts[r]["id"])
            if gid in last_gt_pred:
                gt_was_tracked[gid] = False

    mota = 1.0 - ((total_fn + total_fp + id_switches) / total_gt) if total_gt > 0 else 0.0
    motp = (iou_sum / total_tp) if total_tp > 0 else 0.0

    # IDF1 via global bipartite matching on GT x Pred co-occurrence
    gt_ids = sorted(gt_total_frames.keys())
    pred_ids = sorted(pred_total_frames.keys())
    idtp = 0
    if gt_ids and pred_ids:
        gt_idx_map = {gid: i for i, gid in enumerate(gt_ids)}
        pred_idx_map = {pid: j for j, pid in enumerate(pred_ids)}
        cost = np.zeros((len(gt_ids), len(pred_ids)), dtype=np.float64)
        for (gid, pid), cnt in co_occurrence.items():
            cost[gt_idx_map[gid], pred_idx_map[pid]] = -float(cnt)
        rows, cols = linear_sum_assignment(cost)
        for r, c in zip(rows, cols):
            idtp += int(-cost[r, c])
    idfn = total_gt - idtp
    idfp = total_pred - idtp
    idp = (idtp / (idtp + idfp)) if (idtp + idfp) > 0 else 0.0
    idr = (idtp / (idtp + idfn)) if (idtp + idfn) > 0 else 0.0
    idf1 = (2.0 * idtp / (2.0 * idtp + idfp + idfn)) if (2 * idtp + idfp + idfn) > 0 else 0.0

    # HOTA averaged over 19 IoU thresholds (0.05..0.95)
    alphas = [round(0.05 * i, 2) for i in range(1, 20)]
    hota_vals, deta_vals, assa_vals, loca_vals = [], [], [], []
    for alpha in alphas:
        h, d, a, l = _compute_hota_at_alpha(frames, gt_by_frame, pred_by_frame, alpha)
        hota_vals.append(h)
        deta_vals.append(d)
        assa_vals.append(a)
        loca_vals.append(l)

    # Reactivation accuracy across GT disappearance gaps >= reentry_gap_frames
    reentry_events = 0
    reentry_preserved = 0
    for gid, seq in gt_frame_matches.items():
        seq.sort(key=lambda item: item[0])
        for prev_item, curr_item in zip(seq, seq[1:]):
            gap = curr_item[0] - prev_item[0] - 1
            if gap >= reentry_gap_frames:
                reentry_events += 1
                if curr_item[1] == prev_item[1]:
                    reentry_preserved += 1
    reactivation_accuracy = (
        (reentry_preserved / reentry_events) if reentry_events > 0 else None
    )

    # Wrong merge rate: fraction of predicted tracks matched to >= 2 distinct GT IDs
    total_pred_tracks = len(pred_ids)
    wrong_merges = sum(1 for gids in pred_gt_sets.values() if len(gids) >= 2)
    wrong_merge_rate = (wrong_merges / total_pred_tracks) if total_pred_tracks > 0 else 0.0

    return {
        "HOTA": round(float(np.mean(hota_vals)), 4),
        "DetA": round(float(np.mean(deta_vals)), 4),
        "AssA": round(float(np.mean(assa_vals)), 4),
        "LocA": round(float(np.mean(loca_vals)), 4),
        "MOTA": round(float(mota), 4),
        "MOTP": round(float(motp), 4),
        "IDF1": round(float(idf1), 4),
        "IDP": round(float(idp), 4),
        "IDR": round(float(idr), 4),
        "IDSW": int(id_switches),
        "fragmentations": int(fragmentations),
        "FP": int(total_fp),
        "FN": int(total_fn),
        "TP": int(total_tp),
        "gt_detections": int(total_gt),
        "pred_detections": int(total_pred),
        "reentry_events": int(reentry_events),
        "reentry_preserved": int(reentry_preserved),
        "reactivation_accuracy": (
            round(float(reactivation_accuracy), 4)
            if reactivation_accuracy is not None
            else None
        ),
        "wrong_merges": int(wrong_merges),
        "total_pred_tracks": int(total_pred_tracks),
        "wrong_merge_rate": round(float(wrong_merge_rate), 4),
    }


def load_mot_txt(path: Path, is_gt: bool = False) -> Dict[int, List[Dict[str, Any]]]:
    by_frame: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    with path.open("r", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        for row in reader:
            if not row or len(row) < 6:
                continue
            frame_idx = int(float(row[0]))
            obj_id = int(float(row[1]))
            x, y, w, h = float(row[2]), float(row[3]), float(row[4]), float(row[5])
            conf = float(row[6]) if len(row) > 6 and row[6].strip() != "" else 1.0
            if is_gt:
                if conf <= 0:
                    continue
                if len(row) > 7 and row[7].strip() != "":
                    cls_id = int(float(row[7]))
                    if cls_id not in (1, 2):  # MOT pedestrian classes
                        continue
            by_frame[frame_idx].append({
                "id": obj_id,
                "box": [x, y, x + w, y + h],
                "confidence": max(0.0, min(1.0, conf if conf > 0 else 0.9)),
                "label": "person",
            })
    return dict(by_frame)


def load_det_jsonl(path: Path) -> Tuple[Dict[int, List[Dict[str, Any]]], Dict[int, List[Dict[str, Any]]], Dict[int, float]]:
    det_by_frame: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    gt_by_frame: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    timestamps: Dict[int, float] = {}
    with path.open("r", encoding="utf-8") as handle:
        for line_num, raw_line in enumerate(handle, start=1):
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            item = json.loads(raw_line)
            frame_idx = int(item.get("frame_idx", item.get("frame", line_num)))
            if item.get("timestamp") is not None:
                timestamps[frame_idx] = float(item["timestamp"])
            for det in item.get("detections") or []:
                entry = {
                    "box": [float(v) for v in det["box"][:4]],
                    "confidence": float(det.get("confidence", 0.9)),
                    "label": str(det.get("label", "person")),
                }
                if det.get("embedding") is not None:
                    entry["_reid_embedding"] = np.asarray(det["embedding"], dtype=np.float32)
                det_by_frame[frame_idx].append(entry)
                if det.get("gt_id") is not None:
                    gt_by_frame[frame_idx].append({
                        "id": int(det["gt_id"]),
                        "box": list(entry["box"]),
                        "confidence": 1.0,
                        "label": entry["label"],
                    })
    return dict(det_by_frame), dict(gt_by_frame), timestamps


def generate_synthetic_reid_sequence(
    seed: int = 42,
    embedding_dim: int = 64,
    embedding_noise: float = 0.04,
) -> Tuple[Dict[int, List[Dict[str, Any]]], Dict[int, List[Dict[str, Any]]], Dict[int, float]]:
    """Build a deterministic 120-frame sequence testing occlusion, crossing, and re-entry."""
    rng = np.random.default_rng(seed)

    # Create 4 well-separated orthonormal identity vectors
    q, _ = np.linalg.qr(rng.standard_normal((embedding_dim, 4)))
    prototypes = {pid: q[:, pid - 1].astype(np.float32) for pid in (1, 2, 3, 4)}

    def noisy_embed(pid: int) -> np.ndarray:
        vec = prototypes[pid] + rng.normal(0.0, embedding_noise, size=embedding_dim).astype(np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-8 else prototypes[pid]

    gt_by_frame: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    det_by_frame: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    timestamps: Dict[int, float] = {}

    w, h = 60.0, 150.0
    fps = 10.0

    for frame in range(1, 121):
        timestamps[frame] = frame / fps
        frame_gts: List[Tuple[int, List[float], float]] = []

        # Person 1: moves left -> right, occluded frames 25..34 (10 frames), then continues with jump
        if frame < 25 or frame > 34:
            x1 = 40.0 + frame * 5.0
            y1 = 100.0
            conf = 0.32 if frame in (24, 35) else 0.92
            frame_gts.append((1, [x1, y1, x1 + w, y1 + h], conf))

        # Person 2 & Person 3: cross each other at frames 42..48 with high box overlap
        x2 = 80.0 + frame * 4.5
        y2 = 300.0
        if frame <= 95:
            frame_gts.append((2, [x2, y2, x2 + w, y2 + h], 0.91))

        x3 = 520.0 - frame * 4.5
        y3 = 304.0
        if frame <= 95 and x3 >= 10.0:
            frame_gts.append((3, [x3, y3, x3 + w, y3 + h], 0.89))

        # Person 4: present frames 1..25 on left, exits for 45 frames (26..70), re-enters on right (71..120)
        if frame <= 25:
            x4 = 120.0 + frame * 2.0
            y4 = 500.0
            frame_gts.append((4, [x4, y4, x4 + w, y4 + h], 0.94))
        elif frame >= 71:
            x4 = 720.0 - (frame - 71) * 3.0
            y4 = 495.0
            frame_gts.append((4, [x4, y4, x4 + w, y4 + h], 0.93))

        for gid, box, conf in frame_gts:
            gt_by_frame[frame].append({
                "id": gid,
                "box": box,
                "confidence": 1.0,
                "label": "person",
            })
            det_by_frame[frame].append({
                "box": box,
                "confidence": conf,
                "label": "person",
                "_reid_embedding": noisy_embed(gid),
            })

    return dict(det_by_frame), dict(gt_by_frame), timestamps


def _attach_real_reid_embeddings(
    det_by_frame: Dict[int, List[Dict[str, Any]]],
    reid_model: Path,
    reid_runtime: str,
    video_path: Optional[Path],
    images_dir: Optional[Path],
    input_size: str,
    embedding_dim: int,
    min_box_height: int,
    cache_path: Optional[Path] = None,
) -> None:
    if cache_path and cache_path.exists():
        data = np.load(cache_path, allow_pickle=False)
        for frame_idx, dets in det_by_frame.items():
            key = f"f{frame_idx}"
            if key in data:
                embs = data[key]
                for det, emb in zip(dets, embs):
                    if np.isfinite(emb).all() and np.linalg.norm(emb) > 1e-6:
                        det["_reid_embedding"] = emb.astype(np.float32)
        return

    import cv2
    from app.core.reid_inference import ReIdEmbedder, _crop_person

    embedder = ReIdEmbedder(
        str(reid_model),
        reid_runtime,
        {
            "input_size": input_size,
            "embedding_dimension": embedding_dim,
            "dynamic_batch": False,
            "fixed_batch": True,
            "batch_size": 1,
        },
    )
    cap = cv2.VideoCapture(str(video_path)) if video_path else None
    cache_dict: Dict[str, np.ndarray] = {}
    try:
        sorted_frames = sorted(det_by_frame.keys())
        current_cap_idx = 0
        for frame_idx in sorted_frames:
            frame_rgb = None
            if cap is not None:
                while current_cap_idx < frame_idx:
                    ok, bgr = cap.read()
                    current_cap_idx += 1
                    if not ok:
                        bgr = None
                        break
                    if current_cap_idx == frame_idx:
                        frame_rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            elif images_dir is not None:
                for pattern in (f"{frame_idx:06d}.jpg", f"{frame_idx:06d}.png", f"{frame_idx}.jpg", f"{frame_idx}.png"):
                    candidate = images_dir / pattern
                    if candidate.exists():
                        bgr = cv2.imread(str(candidate))
                        if bgr is not None:
                            frame_rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                        break
            if frame_rgb is None:
                continue

            dets = det_by_frame[frame_idx]
            crops, idxs = [], []
            for idx, det in enumerate(dets):
                box = det["box"]
                if float(box[3]) - float(box[1]) < min_box_height:
                    continue
                crop = _crop_person(frame_rgb, box, 0.05)
                if crop is not None and crop.size > 0:
                    crops.append(crop)
                    idxs.append(idx)
            embs = embedder.embed(crops) if crops else []
            frame_emb_arr = np.zeros((len(dets), embedding_dim), dtype=np.float32)
            for idx, emb in zip(idxs, embs):
                dets[idx]["_reid_embedding"] = emb
                frame_emb_arr[idx] = emb
            cache_dict[f"f{frame_idx}"] = frame_emb_arr
        if cache_path and cache_dict:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            np.savez_compressed(cache_path, **cache_dict)
    finally:
        if cap is not None:
            cap.release()
        embedder.close()


def run_tracker_on_sequence(
    backend: str,
    det_by_frame: Dict[int, List[Dict[str, Any]]],
    timestamps: Optional[Dict[int, float]] = None,
    fps: float = 10.0,
    tracker_kwargs: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[int, List[Dict[str, Any]]], Dict[str, Any]]:
    kwargs = dict(tracker_kwargs or {})
    kwargs.setdefault("min_hits", 1)
    kwargs.setdefault("max_misses", 30)
    if backend == "botsort_reid":
        kwargs.setdefault("reid_memory_seconds", 300.0)
        kwargs.setdefault("appearance_threshold", 0.72)
    tracker = create_tracker(backend, **kwargs)
    pred_by_frame: Dict[int, List[Dict[str, Any]]] = {}
    telemetry_totals = defaultdict(int)
    total_frames = 0

    for frame_idx in sorted(det_by_frame.keys()):
        total_frames += 1
        ts = timestamps[frame_idx] if timestamps and frame_idx in timestamps else (frame_idx / fps)
        frame_dets = []
        for det in det_by_frame[frame_idx]:
            copied = {
                "box": list(det["box"]),
                "confidence": float(det.get("confidence", 0.9)),
                "label": str(det.get("label", "person")),
            }
            if backend == "botsort_reid" and "_reid_embedding" in det:
                copied["_reid_embedding"] = det["_reid_embedding"]
            frame_dets.append(copied)

        if backend == "botsort_reid":
            tracks = tracker.update(frame_dets, timestamp=ts)
            metrics = tracker.last_frame_metrics()
            for key in (
                "appearance_matches",
                "motion_matches",
                "low_score_matches",
                "occlusion_recoveries",
                "reactivations",
                "rejected_overlaps",
            ):
                telemetry_totals[key] += int(metrics.get(key, 0))
            if metrics.get("degraded"):
                telemetry_totals["degraded_frames"] += 1
        else:
            tracks = tracker.update(frame_dets, timestamp=ts)

        pred_by_frame[frame_idx] = [
            {
                "id": int(t.track_id),
                "box": [float(v) for v in t.box],
                "confidence": float(t.confidence),
                "label": str(t.label),
            }
            for t in tracks
        ]

    telemetry_summary = dict(telemetry_totals)
    telemetry_summary["total_frames"] = total_frames
    telemetry_summary["degraded_ratio"] = round(
        telemetry_totals["degraded_frames"] / total_frames, 4
    ) if total_frames > 0 else 0.0
    return pred_by_frame, telemetry_summary


def evaluate_gates(metrics: Dict[str, Any], gates: Dict[str, Any]) -> List[str]:
    failures: List[str] = []
    min_checks = [
        ("min_hota", "HOTA"),
        ("min_idf1", "IDF1"),
        ("min_mota", "MOTA"),
        ("min_reactivation_accuracy", "reactivation_accuracy"),
    ]
    max_checks = [
        ("max_idsw", "IDSW"),
        ("max_fragmentations", "fragmentations"),
        ("max_wrong_merge_rate", "wrong_merge_rate"),
        ("max_degraded_ratio", "degraded_ratio"),
    ]
    for gate_key, metric_key in min_checks:
        if gate_key not in gates or gates[gate_key] is None:
            continue
        actual = metrics.get(metric_key)
        if actual is None or float(actual) < float(gates[gate_key]):
            failures.append(f"{metric_key}={actual} < {gate_key}({gates[gate_key]})")
    for gate_key, metric_key in max_checks:
        if gate_key not in gates or gates[gate_key] is None:
            continue
        actual = metrics.get(metric_key)
        if actual is None or float(actual) > float(gates[gate_key]):
            failures.append(f"{metric_key}={actual} > {gate_key}({gates[gate_key]})")
    return failures


def format_markdown_report(results: Dict[str, Dict[str, Any]], gate_failures: List[str]) -> str:
    lines = [
        "# ReID Tracking Evaluation Report",
        "",
        "| Backend | HOTA | DetA | AssA | MOTA | IDF1 | IDSW | Frag | Reactivation Acc | Wrong Merge Rate | Occ Rec | Reactivations | Rejected Overlaps |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for backend, entry in results.items():
        m = entry["metrics"]
        t = entry.get("telemetry") or {}
        react_acc = f"{m['reactivation_accuracy']:.2%}" if m.get("reactivation_accuracy") is not None else "N/A"
        lines.append(
            f"| `{backend}` | {m['HOTA']:.4f} | {m['DetA']:.4f} | {m['AssA']:.4f} | "
            f"{m['MOTA']:.4f} | {m['IDF1']:.4f} | {m['IDSW']} | {m['fragmentations']} | "
            f"{react_acc} | {m['wrong_merge_rate']:.2%} | "
            f"{t.get('occlusion_recoveries', 0)} | {t.get('reactivations', 0)} | {t.get('rejected_overlaps', 0)} |"
        )
    if gate_failures:
        lines.extend(["", "## Gate Failures", ""])
        for failure in gate_failures:
            lines.append(f"- FAIL: {failure}")
    return "\n".join(lines) + "\n"


def _infer_runtime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".rknn":
        return "rknn"
    if ext in (".pt", ".pth"):
        return "torchscript"
    return "onnxruntime"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate person ReID tracking backends on video/MOT sequences.")
    parser.add_argument("--gt", type=Path, help="MOTChallenge ground-truth file (gt.txt)")
    parser.add_argument("--det", type=Path, help="MOTChallenge detection file (det.txt); defaults to --gt boxes")
    parser.add_argument("--det-jsonl", type=Path, help="Pipeline recorded detections JSONL file")
    parser.add_argument("--video", type=Path, help="Optional video file for real ReID crop extraction")
    parser.add_argument("--images", type=Path, help="Optional image directory (000001.jpg, ...) for crop extraction")
    parser.add_argument("--reid-model", type=Path, help="Optional ReID model path (.onnx/.pt/.rknn)")
    parser.add_argument("--reid-runtime", default="auto", help="ReID runtime (auto|onnxruntime|onnxruntime-cuda|tensorrt|torchscript|rknn)")
    parser.add_argument("--input-size", default="256x128", help="ReID model HxW input size (default 256x128)")
    parser.add_argument("--embedding-dim", type=int, default=512, help="ReID embedding dimension")
    parser.add_argument("--min-box-height", type=int, default=48, help="Minimum person box height in pixels")
    parser.add_argument("--embeddings-cache", type=Path, help="Optional .npz cache for frame embeddings")
    parser.add_argument("--synthetic-reid", action="store_true", help="Run deterministic synthetic occlusion/crossing/re-entry benchmark")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for --synthetic-reid")
    parser.add_argument("--backend", default="botsort_reid", help="Primary tracker backend (default botsort_reid)")
    parser.add_argument("--compare", default="", help="Comma-separated baseline backends to compare (e.g. bytetrack,iou)")
    parser.add_argument("--fps", type=float, default=10.0, help="Frame rate when timestamps are absent")
    parser.add_argument("--iou-threshold", type=float, default=0.5, help="Evaluation IoU threshold for MOTA/IDF1/IDSW")
    parser.add_argument("--reentry-gap-frames", type=int, default=20, help="Minimum gap frames to count as a re-entry event")
    parser.add_argument("--appearance-threshold", type=float, default=0.72, help="BoT-SORT ReID appearance threshold")
    parser.add_argument("--reid-memory-seconds", type=float, default=300.0, help="ReID lost gallery retention seconds")
    parser.add_argument("--output-json", type=Path, help="Write full evaluation report as JSON")
    parser.add_argument("--output-md", type=Path, help="Write evaluation summary table as Markdown")
    parser.add_argument("--assert-gates", type=Path, help="JSON file of threshold gates applied to primary --backend")
    args = parser.parse_args(argv)

    timestamps: Dict[int, float] = {}
    if args.synthetic_reid:
        det_by_frame, gt_by_frame, timestamps = generate_synthetic_reid_sequence(seed=args.seed)
    elif args.det_jsonl:
        det_by_frame, gt_by_frame, timestamps = load_det_jsonl(args.det_jsonl)
        if args.gt:
            gt_by_frame = load_mot_txt(args.gt, is_gt=True)
    elif args.gt:
        gt_by_frame = load_mot_txt(args.gt, is_gt=True)
        det_by_frame = load_mot_txt(args.det, is_gt=False) if args.det else gt_by_frame
    else:
        parser.error("Provide --synthetic-reid, --gt, or --det-jsonl")

    if args.reid_model or (args.embeddings_cache and args.embeddings_cache.exists()):
        runtime = _infer_runtime(args.reid_model) if args.reid_runtime == "auto" and args.reid_model else args.reid_runtime
        _attach_real_reid_embeddings(
            det_by_frame=det_by_frame,
            reid_model=args.reid_model,
            reid_runtime=runtime,
            video_path=args.video,
            images_dir=args.images,
            input_size=args.input_size,
            embedding_dim=args.embedding_dim,
            min_box_height=args.min_box_height,
            cache_path=args.embeddings_cache,
        )

    backends = [args.backend]
    for extra in [item.strip() for item in args.compare.split(",") if item.strip()]:
        if extra not in backends:
            backends.append(extra)

    results: Dict[str, Dict[str, Any]] = {}
    for backend in backends:
        tracker_kwargs: Dict[str, Any] = {}
        if backend == "botsort_reid":
            tracker_kwargs["appearance_threshold"] = args.appearance_threshold
            tracker_kwargs["reid_memory_seconds"] = args.reid_memory_seconds
        pred_by_frame, telemetry = run_tracker_on_sequence(
            backend=backend,
            det_by_frame=det_by_frame,
            timestamps=timestamps,
            fps=args.fps,
            tracker_kwargs=tracker_kwargs,
        )
        metrics = evaluate_tracking(
            gt_by_frame=gt_by_frame,
            pred_by_frame=pred_by_frame,
            iou_threshold=args.iou_threshold,
            reentry_gap_frames=args.reentry_gap_frames,
        )
        metrics["degraded_ratio"] = telemetry.get("degraded_ratio", 0.0)
        results[backend] = {"metrics": metrics, "telemetry": telemetry}

    gate_failures: List[str] = []
    if args.assert_gates:
        gates = json.loads(args.assert_gates.read_text(encoding="utf-8"))
        gate_failures = evaluate_gates(results[args.backend]["metrics"], gates)

    markdown = format_markdown_report(results, gate_failures)
    print(markdown)

    payload = {
        "primary_backend": args.backend,
        "results": results,
        "gate_failures": gate_failures,
        "passed": len(gate_failures) == 0,
    }
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(markdown, encoding="utf-8")

    return 2 if gate_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
