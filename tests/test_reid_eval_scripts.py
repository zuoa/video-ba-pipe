import json
from pathlib import Path

import numpy as np
import pytest

from scripts import eval_reid_tracking as eval_mod
from scripts import verify_reid_parity as parity_mod


def test_evaluate_tracking_exact_perfect_and_idsw_and_wrong_merge():
    gt = {
        1: [{"id": 1, "box": [0, 0, 50, 100]}, {"id": 2, "box": [200, 0, 250, 100]}],
        2: [{"id": 1, "box": [10, 0, 60, 100]}, {"id": 2, "box": [190, 0, 240, 100]}],
        25: [{"id": 1, "box": [20, 0, 70, 100]}, {"id": 2, "box": [180, 0, 230, 100]}],
    }
    perfect = eval_mod.evaluate_tracking(gt, gt, reentry_gap_frames=20)
    assert perfect["HOTA"] == 1.0
    assert perfect["IDF1"] == 1.0
    assert perfect["MOTA"] == 1.0
    assert perfect["IDSW"] == 0
    assert perfect["reentry_events"] == 2
    assert perfect["reactivation_accuracy"] == 1.0
    assert perfect["wrong_merge_rate"] == 0.0

    # Swap IDs at frame 25 -> causes 2 IDSW, 0% reactivation, and both pred IDs merge 2 GT IDs
    swapped = {
        1: [{"id": 10, "box": [0, 0, 50, 100]}, {"id": 20, "box": [200, 0, 250, 100]}],
        2: [{"id": 10, "box": [10, 0, 60, 100]}, {"id": 20, "box": [190, 0, 240, 100]}],
        25: [{"id": 20, "box": [20, 0, 70, 100]}, {"id": 10, "box": [180, 0, 230, 100]}],
    }
    res = eval_mod.evaluate_tracking(gt, swapped, reentry_gap_frames=20)
    assert res["IDSW"] == 2
    assert res["reentry_events"] == 2
    assert res["reactivation_accuracy"] == 0.0
    assert res["wrong_merges"] == 2
    assert res["wrong_merge_rate"] == 1.0
    assert res["IDF1"] < 0.7


def test_synthetic_reid_eval_beats_baselines_and_gates_cli(tmp_path):
    out_json = tmp_path / "report.json"
    out_md = tmp_path / "report.md"
    pass_gates = tmp_path / "gates_pass.json"
    pass_gates.write_text(json.dumps({
        "min_hota": 0.95,
        "min_idf1": 0.95,
        "max_idsw": 0,
        "min_reactivation_accuracy": 1.0,
        "max_wrong_merge_rate": 0.0,
    }), encoding="utf-8")

    code = eval_mod.main([
        "--synthetic-reid",
        "--compare", "bytetrack,iou",
        "--output-json", str(out_json),
        "--output-md", str(out_md),
        "--assert-gates", str(pass_gates),
    ])
    assert code == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["passed"] is True
    reid_m = payload["results"]["botsort_reid"]["metrics"]
    bt_m = payload["results"]["bytetrack"]["metrics"]
    assert reid_m["IDSW"] < bt_m["IDSW"]
    assert reid_m["IDF1"] > bt_m["IDF1"]
    assert reid_m["reactivation_accuracy"] == 1.0
    assert "botsort_reid" in out_md.read_text(encoding="utf-8")

    fail_gates = tmp_path / "gates_fail.json"
    fail_gates.write_text(json.dumps({"min_hota": 1.01}), encoding="utf-8")
    fail_code = eval_mod.main(["--synthetic-reid", "--assert-gates", str(fail_gates)])
    assert fail_code == 2


def test_eval_loads_mot_txt_and_det_jsonl(tmp_path):
    mot_file = tmp_path / "gt.txt"
    mot_file.write_text("1,1,10,20,50,120,1,1,1\n2,1,12,20,50,120,1,1,1\n", encoding="utf-8")
    gt = eval_mod.load_mot_txt(mot_file, is_gt=True)
    assert list(gt.keys()) == [1, 2]
    assert gt[1][0]["box"] == [10.0, 20.0, 60.0, 140.0]

    jsonl = tmp_path / "det.jsonl"
    jsonl.write_text(
        json.dumps({"frame_idx": 1, "timestamp": 0.1, "detections": [{"box": [10, 20, 60, 140], "confidence": 0.9, "label": "person", "gt_id": 1}]}) + "\n",
        encoding="utf-8",
    )
    dets, gts, ts = eval_mod.load_det_jsonl(jsonl)
    assert ts[1] == pytest.approx(0.1)
    assert len(dets[1]) == 1
    assert gts[1][0]["id"] == 1


def test_verify_reid_parity_gates_fp16_rknn_and_throughput():
    rng = np.random.default_rng(7)
    raw = rng.standard_normal((24, 64))
    ref = raw / np.linalg.norm(raw, axis=1, keepdims=True)

    # Tiny FP16 perturbation: should pass >= 0.995 and Top-1 >= 99%
    cand_fp16 = ref + rng.normal(0.0, 0.002, size=ref.shape)
    cand_fp16 = cand_fp16 / np.linalg.norm(cand_fp16, axis=1, keepdims=True)
    ok_fp16 = parity_mod.compute_parity_metrics(ref, cand_fp16, runtime="tensorrt")
    assert ok_fp16["passed"] is True
    assert ok_fp16["cosine_mean"] >= 0.995
    assert ok_fp16["top1_agreement"] >= 0.99

    # Moderate INT8 perturbation (~0.988 cosine): passes RKNN (>=0.98) but fails FP16 (>=0.995)
    cand_int8 = ref + rng.normal(0.0, 0.015, size=ref.shape)
    cand_int8 = cand_int8 / np.linalg.norm(cand_int8, axis=1, keepdims=True)
    ok_rknn = parity_mod.compute_parity_metrics(ref, cand_int8, runtime="rknn", min_top1_agreement=0.9)
    fail_fp16 = parity_mod.compute_parity_metrics(ref, cand_int8, runtime="onnxruntime-cuda")
    assert ok_rknn["cosine_ok"] is True
    assert fail_fp16["cosine_ok"] is False
    assert fail_fp16["passed"] is False

    # Non-unit norm fails norm gate
    bad_norm = ref * 2.0
    fail_norm = parity_mod.compute_parity_metrics(ref, bad_norm, runtime="onnxruntime")
    assert fail_norm["norm_ok"] is False
    assert fail_norm["passed"] is False

    # Throughput benchmark with instant mock embedder exceeds 480 crops/s
    crops = parity_mod.load_crops(None, synthetic_count=8, height=32, width=16)
    tp = parity_mod.benchmark_throughput(
        lambda batch: [np.ones(64, dtype=np.float32) / 8.0 for _ in batch],
        crops,
        batch_sizes=(1, 4, 8),
        warmup_runs=1,
        timed_runs=3,
        target_crops_per_sec=480.0,
    )
    assert tp["meets_capacity_target"] is True
    assert len(tp["batches"]) == 3


def test_workflow_test_tracking_summary_aggregation():
    from app.core import workflow_test_execution as wt

    acc = {"t1": wt._new_tracking_accumulator("t1", "Tracker", "botsort_reid")}
    wt._update_tracking_accumulator(acc["t1"], {
        "result": {
            "detections": [{"track_id": 1, "box": [0, 0, 20, 60]}],
            "metadata": {
                "backend": "botsort_reid",
                "reid_model_contract": "osnet-v1",
                "track_count": 1,
                "reid_telemetry": {
                    "appearance_matches": 1,
                    "motion_matches": 0,
                    "low_score_matches": 0,
                    "occlusion_recoveries": 1,
                    "reactivations": 0,
                    "rejected_overlaps": 2,
                    "reid_crop_rejected": 1,
                    "reid_crop_rejected_reasons": {"person_too_small": 1},
                    "reid_inference_ms": 8.4,
                    "session_unique_tracks": 1,
                },
            },
        }
    })
    wt._update_tracking_accumulator(acc["t1"], {
        "result": {
            "detections": [{"track_id": 1, "box": [5, 0, 25, 60]}],
            "metadata": {
                "backend": "botsort_reid",
                "reid_model_contract": "osnet-v1",
                "reid_degraded_reason": "queue_overloaded",
                "track_count": 1,
                "scene_cut": True,
                "reid_telemetry": {
                    "appearance_matches": 0,
                    "motion_matches": 1,
                    "reactivations": 1,
                    "session_unique_tracks": 1,
                },
            },
        }
    })
    summary = wt._finalize_tracking_summary(acc)
    assert len(summary) == 1
    row = summary[0]
    assert row["backend"] == "botsort_reid"
    assert row["total_frames"] == 2
    assert row["unique_track_ids"] == 1
    assert row["appearance_matches"] == 1
    assert row["motion_matches"] == 1
    assert row["occlusion_recoveries"] == 1
    assert row["reactivations"] == 1
    assert row["rejected_overlaps"] == 2
    assert row["degraded_frames"] == 1
    assert row["degraded_ratio"] == 0.5
    assert row["degraded_reasons"] == {"queue_overloaded": 1}
    assert row["scene_cuts"] == 1
    assert row["avg_reid_inference_ms"] == 8.4
