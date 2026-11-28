#!/usr/bin/env python3
"""Cross-platform ReID embedding parity & throughput verification script.

Verifies exported ReID model artifacts (FP16 / TensorRT / TorchScript / RKNN INT8)
against a reference ONNX model using app.core.reid_inference.ReIdEmbedder:

- Finite outputs and unit L2 norm (|norm - 1.0| < 1e-4)
- Cosine similarity mean & P05 vs reference:
    * FP16 / TensorRT / TorchScript / ONNX: >= 0.995
    * RKNN INT8: >= 0.98
- Golden-set leave-one-out Top-1 nearest-neighbor rank agreement >= 99%
- Throughput benchmark across batch sizes 1, 4, 8, 16, 30 against capacity target
  (default 480 crops/s = 8 streams x 2 FPS x 30 people/frame)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def parse_model_spec(spec: str) -> Tuple[str, Path]:
    """Parse '<runtime>:<path>' or plain '<path>' (infers runtime from suffix)."""
    known_runtimes = ("onnxruntime-cuda", "onnxruntime", "tensorrt", "torchscript", "rknn")
    for prefix in known_runtimes:
        marker = f"{prefix}:"
        if spec.startswith(marker):
            return prefix, Path(spec[len(marker):])
    path = Path(spec)
    ext = path.suffix.lower()
    if ext == ".rknn":
        return "rknn", path
    if ext in (".pt", ".pth"):
        return "torchscript", path
    return "onnxruntime", path


def compute_parity_metrics(
    ref_embeddings: np.ndarray,
    cand_embeddings: np.ndarray,
    runtime: str,
    min_cosine_fp16: float = 0.995,
    min_cosine_rknn: float = 0.98,
    min_top1_agreement: float = 0.99,
    norm_tol: float = 1e-4,
) -> Dict[str, Any]:
    """Compare candidate embeddings against reference embeddings and check acceptance gates."""
    ref = np.asarray(ref_embeddings, dtype=np.float64)
    cand = np.asarray(cand_embeddings, dtype=np.float64)
    if ref.shape != cand.shape or ref.ndim != 2 or ref.shape[0] == 0:
        raise ValueError(f"Embedding shape mismatch: ref={ref.shape}, cand={cand.shape}")

    finite_ok = bool(np.isfinite(cand).all())
    norms = np.linalg.norm(cand, axis=1)
    max_norm_err = float(np.max(np.abs(norms - 1.0))) if finite_ok else float("inf")
    norm_ok = bool(finite_ok and max_norm_err < norm_tol)

    # Normalize safely for cosine similarity computation
    ref_unit = ref / np.maximum(np.linalg.norm(ref, axis=1, keepdims=True), 1e-12)
    cand_unit = cand / np.maximum(np.linalg.norm(cand, axis=1, keepdims=True), 1e-12)
    cosines = np.sum(ref_unit * cand_unit, axis=1)
    cos_mean = float(np.mean(cosines))
    cos_p05 = float(np.percentile(cosines, 5))
    cos_min = float(np.min(cosines))

    cos_threshold = min_cosine_rknn if runtime == "rknn" else min_cosine_fp16
    cosine_ok = bool(finite_ok and cos_mean >= cos_threshold and cos_p05 >= cos_threshold)

    # Leave-one-out Top-1 nearest neighbor rank agreement
    top1_agreement: Optional[float] = None
    top1_ok = True
    if ref.shape[0] >= 2:
        ref_sim = ref_unit @ ref_unit.T
        cand_sim = cand_unit @ cand_unit.T
        np.fill_diagonal(ref_sim, -np.inf)
        np.fill_diagonal(cand_sim, -np.inf)
        ref_top1 = np.argmax(ref_sim, axis=1)
        cand_top1 = np.argmax(cand_sim, axis=1)
        top1_agreement = float(np.mean(ref_top1 == cand_top1))
        top1_ok = bool(top1_agreement >= min_top1_agreement)

    failures: List[str] = []
    if not finite_ok:
        failures.append("non_finite_embeddings")
    if not norm_ok:
        failures.append(f"max_norm_error={max_norm_err:.6f} >= {norm_tol}")
    if not cosine_ok:
        failures.append(
            f"cosine_mean={cos_mean:.5f}, cosine_p05={cos_p05:.5f} < threshold({cos_threshold})"
        )
    if not top1_ok:
        failures.append(
            f"top1_agreement={top1_agreement:.4f} < threshold({min_top1_agreement})"
        )

    return {
        "runtime": runtime,
        "count": int(ref.shape[0]),
        "dimension": int(ref.shape[1]),
        "finite_ok": finite_ok,
        "max_norm_error": round(max_norm_err, 6) if np.isfinite(max_norm_err) else None,
        "norm_ok": norm_ok,
        "cosine_mean": round(cos_mean, 6),
        "cosine_p05": round(cos_p05, 6),
        "cosine_min": round(cos_min, 6),
        "cosine_threshold": cos_threshold,
        "cosine_ok": cosine_ok,
        "top1_agreement": round(top1_agreement, 6) if top1_agreement is not None else None,
        "top1_threshold": min_top1_agreement,
        "top1_ok": top1_ok,
        "passed": len(failures) == 0,
        "failures": failures,
    }


def benchmark_throughput(
    embed_fn: Callable[[List[np.ndarray]], Sequence[np.ndarray]],
    crops: Sequence[np.ndarray],
    batch_sizes: Sequence[int] = (1, 4, 8, 16, 30),
    warmup_runs: int = 3,
    timed_runs: int = 10,
    target_crops_per_sec: float = 480.0,
) -> Dict[str, Any]:
    """Measure crops/s and latency across batch sizes and check target capacity."""
    if not crops:
        raise ValueError("At least one crop is required for throughput benchmarking")

    results: List[Dict[str, Any]] = []
    peak_cps = 0.0

    for batch_size in batch_sizes:
        batch = [crops[i % len(crops)] for i in range(batch_size)]
        for _ in range(max(0, warmup_runs)):
            embed_fn(batch)
        latencies_ms: List[float] = []
        for _ in range(max(1, timed_runs)):
            start = time.perf_counter()
            embed_fn(batch)
            latencies_ms.append((time.perf_counter() - start) * 1000.0)
        mean_ms = float(np.mean(latencies_ms))
        p95_ms = float(np.percentile(latencies_ms, 95))
        cps = (batch_size / (mean_ms / 1000.0)) if mean_ms > 0 else 0.0
        peak_cps = max(peak_cps, cps)
        results.append({
            "batch_size": int(batch_size),
            "mean_ms": round(mean_ms, 3),
            "p95_ms": round(p95_ms, 3),
            "crops_per_sec": round(cps, 2),
        })

    return {
        "target_crops_per_sec": float(target_crops_per_sec),
        "peak_crops_per_sec": round(peak_cps, 2),
        "meets_capacity_target": bool(peak_cps >= target_crops_per_sec),
        "batches": results,
    }


def load_crops(
    crops_dir: Optional[Path],
    synthetic_count: int = 0,
    height: int = 256,
    width: int = 128,
    seed: int = 42,
) -> List[np.ndarray]:
    if crops_dir is not None:
        import cv2

        crops: List[np.ndarray] = []
        for path in sorted(crops_dir.rglob("*")):
            if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                bgr = cv2.imread(str(path))
                if bgr is not None:
                    crops.append(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        if not crops:
            raise ValueError(f"No readable crop images found under {crops_dir}")
        return crops

    if synthetic_count > 0:
        rng = np.random.default_rng(seed)
        return [
            rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
            for _ in range(synthetic_count)
        ]

    raise ValueError("Provide --crops-dir or --synthetic-crops")


def _format_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# ReID Cross-Platform Parity & Throughput Report",
        "",
        f"- Reference: `{report['reference']['runtime']}:{report['reference']['path']}`",
        f"- Crops evaluated: `{report['crop_count']}`",
        "",
        "| Candidate | Runtime | Cosine Mean | Cosine P05 | Norm Err | Top-1 Agree | Peak crops/s | Status |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for cand in report["candidates"]:
        p = cand["parity"]
        tp = cand.get("throughput") or {}
        top1 = f"{p['top1_agreement']:.2%}" if p.get("top1_agreement") is not None else "N/A"
        cps = f"{tp['peak_crops_per_sec']:.1f}" if tp.get("peak_crops_per_sec") is not None else "-"
        status = "PASS" if cand["passed"] else f"FAIL ({'; '.join(cand['failures'])})"
        lines.append(
            f"| `{cand['path']}` | `{p['runtime']}` | {p['cosine_mean']:.5f} | {p['cosine_p05']:.5f} | "
            f"{p['max_norm_error']} | {top1} | {cps} | {status} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Verify cross-platform ReID embedding parity and throughput.")
    parser.add_argument("--reference", required=True, help="Reference model spec (<runtime>:<path> or <path>.onnx)")
    parser.add_argument("--candidate", action="append", default=[], help="Candidate model spec (repeatable)")
    parser.add_argument("--crops-dir", type=Path, help="Directory containing pedestrian crop images")
    parser.add_argument("--synthetic-crops", type=int, default=0, help="Generate N synthetic RGB crops when no --crops-dir is given")
    parser.add_argument("--input-size", default="256x128", help="Model HxW input size (default 256x128)")
    parser.add_argument("--embedding-dim", type=int, default=512, help="Expected embedding dimension (default 512)")
    parser.add_argument("--dynamic-batch", action="store_true", help="Declare dynamic batch support on embedders")
    parser.add_argument("--batch-sizes", default="1,4,8,16,30", help="Comma-separated batch sizes for throughput test")
    parser.add_argument("--skip-throughput", action="store_true", help="Skip throughput benchmarking")
    parser.add_argument("--enforce-throughput", action="store_true", help="Fail exit code if peak throughput is below --target-crops-per-sec")
    parser.add_argument("--target-crops-per-sec", type=float, default=480.0, help="Capacity target in crops/sec (default 480)")
    parser.add_argument("--min-cosine-fp16", type=float, default=0.995, help="Min mean/P05 cosine similarity for non-RKNN models")
    parser.add_argument("--min-cosine-rknn", type=float, default=0.98, help="Min mean/P05 cosine similarity for RKNN INT8 models")
    parser.add_argument("--min-top1-agreement", type=float, default=0.99, help="Min leave-one-out Top-1 agreement")
    parser.add_argument("--output-json", type=Path, help="Write JSON report")
    parser.add_argument("--output-md", type=Path, help="Write Markdown report")
    args = parser.parse_args(argv)

    from app.core.reid_inference import ReIdEmbedder

    h_str, w_str = args.input_size.lower().split("x")
    crops = load_crops(
        args.crops_dir,
        synthetic_count=args.synthetic_crops,
        height=int(h_str),
        width=int(w_str),
    )
    batch_sizes = [int(x.strip()) for x in args.batch_sizes.split(",") if x.strip()]
    base_meta = {
        "input_size": args.input_size,
        "embedding_dimension": args.embedding_dim,
        "dynamic_batch": bool(args.dynamic_batch),
        "fixed_batch": not bool(args.dynamic_batch),
        "batch_size": max(batch_sizes) if args.dynamic_batch and batch_sizes else 1,
    }

    ref_runtime, ref_path = parse_model_spec(args.reference)
    ref_embedder = ReIdEmbedder(str(ref_path), ref_runtime, base_meta)
    try:
        ref_embeddings = np.vstack(ref_embedder.embed(crops))
    finally:
        ref_embedder.close()

    candidate_specs = args.candidate or [args.reference]
    candidates_report: List[Dict[str, Any]] = []
    all_passed = True

    for spec in candidate_specs:
        cand_runtime, cand_path = parse_model_spec(spec)
        cand_embedder = ReIdEmbedder(str(cand_path), cand_runtime, base_meta)
        try:
            cand_embeddings = np.vstack(cand_embedder.embed(crops))
            parity = compute_parity_metrics(
                ref_embeddings=ref_embeddings,
                cand_embeddings=cand_embeddings,
                runtime=cand_runtime,
                min_cosine_fp16=args.min_cosine_fp16,
                min_cosine_rknn=args.min_cosine_rknn,
                min_top1_agreement=args.min_top1_agreement,
            )
            throughput = None
            if not args.skip_throughput:
                throughput = benchmark_throughput(
                    cand_embedder.embed,
                    crops,
                    batch_sizes=batch_sizes,
                    target_crops_per_sec=args.target_crops_per_sec,
                )
        finally:
            cand_embedder.close()

        failures = list(parity["failures"])
        if args.enforce_throughput and throughput and not throughput["meets_capacity_target"]:
            failures.append(
                f"peak_crops_per_sec={throughput['peak_crops_per_sec']} < {args.target_crops_per_sec}"
            )
        passed = len(failures) == 0
        if not passed:
            all_passed = False
        candidates_report.append({
            "runtime": cand_runtime,
            "path": str(cand_path),
            "parity": parity,
            "throughput": throughput,
            "passed": passed,
            "failures": failures,
        })

    report = {
        "reference": {"runtime": ref_runtime, "path": str(ref_path)},
        "crop_count": len(crops),
        "passed": all_passed,
        "candidates": candidates_report,
    }
    markdown = _format_markdown(report)
    print(markdown)

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(markdown, encoding="utf-8")

    return 0 if all_passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
