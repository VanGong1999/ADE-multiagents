"""Development-split ablation of CV enhancement operators (FR-03, P2-F10).

Each raster sample of the frozen dataset's ``dev`` split is recognised by offline Tesseract (E09) twice:
as decoded, and after one enhancement operator - applied only when that operator's own ``diagnose``
triggers, which is the policy the pipeline would use. The paired per-document CER difference is
resampled by source group and Holm-corrected across operators. Calibration and test splits are never
read. The register is not modified: an operator may be enabled only by a reviewed change citing a
``gain`` row of this report. Reports hold counts and metrics only, no document text.

    python tools/cv_ablation.py [--dataset PATH | --build-root DIR] [--profile pilot] [--ops CV05,CV06]
                                [--limit N] [--out PATH]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from omniocr.cv.registry import REGISTRY  # noqa: E402
from omniocr.data_factory.dataset import Sample, build, load, validate  # noqa: E402
from omniocr.engines.base import PageInput  # noqa: E402
from omniocr.engines.tesseract import TesseractCliProvider  # noqa: E402
from omniocr.evaluation.cer import edit_ops  # noqa: E402
from omniocr.evaluation.stats import Pair, holm, paired_bootstrap  # noqa: E402

SPLIT = "dev"
TIMEOUT_S = 120.0


def candidates(only: set[str] | None) -> list[str]:
    return [
        e.cv_id
        for e in REGISTRY.values()
        if e.role == "enhancement" and e.operator is not None and (only is None or e.cv_id in only)
    ]


def _visible_text(gt: dict[str, Any]) -> str:
    page = gt["pages"][0]
    return "\n".join(ln.get("visible_text", ln["text"]) for ln in page["lines"] if ln.get("visible", True))


def _cer(ref: str, hyp: str) -> float | None:
    if not ref:
        return None
    s, d, i = edit_ops(ref, hyp)
    return (s + d + i) / len(ref)


def _ocr(engine: TesseractCliProvider, img: np.ndarray[Any, Any], work: Path, smp: Sample, tag: str) -> str:
    path = work / f"{smp.sample_id}.{tag}.png"
    if not cv2.imwrite(str(path), img):
        raise RuntimeError("encode failed")
    h, w = img.shape[:2]
    res = engine.recognize(
        PageInput(path, w, h, smp.dpi, 0, smp.sha256, "chi_sim+eng", input_variant=tag), TIMEOUT_S
    )
    path.unlink(missing_ok=True)
    return "\n".join(o.text for o in res.observations if o.granularity == "line")


def run(ds_path: Path, ops: list[str], limit: int, seed: int) -> dict[str, Any]:
    header, samples = load(ds_path)
    dev = [s for s in samples if s.split == SPLIT and s.dpi is not None]
    if limit:
        dev = dev[:limit]
    engine = TesseractCliProvider()
    work = Path(tempfile.mkdtemp(prefix="omniocr-ablation-"))
    rows: dict[str, list[dict[str, Any]]] = {op: [] for op in ops}
    baseline: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    try:
        for smp in dev:
            gt = json.loads((ds_path / smp.gt_ref).read_text(encoding="utf-8"))
            ref = _visible_text(gt)
            img = cv2.imread(str(ds_path / smp.input_ref), cv2.IMREAD_COLOR)
            if img is None:
                baseline.append({"sample_id": smp.sample_id, "error": "DECODE_FAILED"})
                continue
            base = _cer(ref, _ocr(engine, img, work, smp, "original"))
            baseline.append({"sample_id": smp.sample_id, "variant": smp.variant, "cer": base})
            for op_id in ops:
                op = REGISTRY[op_id].operator
                assert op is not None
                diag = op.diagnose(img)
                row: dict[str, Any] = {
                    "sample_id": smp.sample_id,
                    "source_group": smp.source_group,
                    "variant": smp.variant,
                    "triggered": diag.triggered,
                    "reason": diag.reason,
                    "base": base,
                    "after": base,
                }
                if diag.triggered:
                    v = op.apply(img, seed=seed)
                    if v.image is None:
                        row["skipped"] = v.skipped
                    else:
                        row["after"] = _cer(ref, _ocr(engine, v.image, work, smp, op_id))
                rows[op_id].append(row)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    results: dict[str, dict[str, Any]] = {}
    for op_id, rs in rows.items():
        pairs = [
            Pair(r["sample_id"], r["source_group"], float(r["base"]), float(r["after"]))
            for r in rs
            if r["base"] is not None and r["after"] is not None
        ]
        results[op_id] = {
            "name": REGISTRY[op_id].name,
            "triggered": sum(r["triggered"] for r in rs),
            "skipped": sum(1 for r in rs if r.get("skipped")),
            "by_variant": _by_variant(rs),
        } | paired_bootstrap(pairs, seed=seed, higher_is_better=False)
    results = holm(results)
    for r in results.values():
        r["decision"] = _decision(r)
    return {
        "dataset": {"name": header.get("name"), "version": header.get("version"), "split": SPLIT},
        "engine": {"id": "E09", "version": engine.version(), "scope": "offline_real"},
        "policy": "apply only when the operator's diagnose() triggers; register unchanged",
        "samples": len(dev),
        "baseline_mean_cer": _mean([b["cer"] for b in baseline if b.get("cer") is not None]),
        "decode_failures": sum(1 for b in baseline if b.get("error")),
        "operators": results,
        "wall_seconds": round(time.perf_counter() - t0, 1),
    }


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _by_variant(rs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rs:
        d = out.setdefault(r["variant"], {"n": 0, "triggered": 0, "delta": []})
        d["n"] += 1
        d["triggered"] += int(r["triggered"])
        if r["base"] is not None and r["after"] is not None:
            d["delta"].append(r["after"] - r["base"])
    return {
        k: {"n": v["n"], "triggered": v["triggered"], "mean_delta": _mean(v["delta"])} for k, v in out.items()
    }


def _decision(r: dict[str, Any]) -> str:
    """CER is lower-is-better: ``improved`` after Holm means the whole CI lies below zero."""
    if not r.get("triggered") or r.get("status") == "insufficient_evidence":
        return "insufficient_evidence"
    return {"improved": "gain", "regressed": "harm"}.get(str(r.get("status")), "no_evidence_of_gain")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path)
    ap.add_argument("--build-root", type=Path)
    ap.add_argument("--profile", default="pilot")
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--ops", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, default=REPO / "docs/audit/evidence/phase-5/cv-ablation.json")
    args = ap.parse_args()
    if shutil.which("tesseract") is None:
        print(json.dumps({"status": "BLOCKED", "reason": "tesseract not installed"}))
        return 2
    only = {o for o in args.ops.split(",") if o} or None
    ops = candidates(only)
    if only and set(ops) != only:
        print(json.dumps({"error": "NOT_AN_ENHANCEMENT_OPERATOR", "detail": sorted(only - set(ops))}))
        return 2
    tmp = Path(tempfile.mkdtemp(prefix="omniocr-ablation-ds-"))
    try:
        if args.dataset:
            ds_path = args.dataset
        else:
            root = args.build_root or tmp
            ds_path = build(root, args.profile, args.version, profile=args.profile, seed=args.seed).path
        check = validate(ds_path)
        if not check["valid"]:
            print(json.dumps({"error": "DATASET_INVALID", "findings": check["findings"][:10]}))
            return 2
        report = run(ds_path, ops, args.limit, args.seed)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = {k: v["decision"] for k, v in report["operators"].items()}
    print(json.dumps({"samples": report["samples"], "decisions": summary, "out": str(args.out)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
