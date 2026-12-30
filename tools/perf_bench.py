"""NFR-09 performance measurement on this machine (offline_real, E09 Tesseract; no SLO claim).

Conditions, all on the same synthetic single-page PDFs, 200 dpi, the same language spec and the same
engine binary:

* ``baseline``  - best single-engine path: pypdfium2 render + one direct ``TesseractCliProvider`` call,
  no orchestration (E09 is the only dispatchable engine here, so it is also the best one);
* ``fast`` / ``balanced`` - the full job path (intake, sandboxed inspect/render, routing, recognition,
  reconcile, repair, verify, finalize) through ``IntakeService.submit`` + ``Runner``.

Each document is fresh (different seed) so OCR caches never hit. ``cold`` is the first job of a brand-new
context (new var dir, empty caches); ``warm`` are the following jobs. Reported: p50/p95/p99 per
condition with a bootstrap 95 % interval for p95, pages/min, CPU seconds (self and engine children), RSS
high-water, disk bytes per page, engine calls per page, and the NFR-09 ratios (balanced p95 <= 2x
baseline; fast orchestration overhead <= 15 %) with absolute milliseconds. Results are host-specific.

Usage: ``uv run python tools/perf_bench.py --out PATH [--warm 20] [--cold 3]``."""

from __future__ import annotations

import argparse
import io
import json
import os
import platform
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

import pypdfium2 as pdfium  # noqa: E402
from sqlalchemy import select  # noqa: E402

from omniocr.app_context import AppContext, build_context  # noqa: E402
from omniocr.data_factory.synth import SynthDoc, generate  # noqa: E402
from omniocr.engines.base import PageInput  # noqa: E402
from omniocr.engines.tesseract import TesseractCliProvider  # noqa: E402
from omniocr.evaluation.resources import ResourceMeter  # noqa: E402
from omniocr.evaluation.stats import percentiles  # noqa: E402
from omniocr.identity.service import IdentityService  # noqa: E402
from omniocr.observability.trace import build_trace  # noqa: E402
from omniocr.storage.models import Job, WorkItem  # noqa: E402

DPI = 200
LANGS = "chi_sim+eng"


def _du(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _p95_ci(xs: list[float], n: int = 2000, seed: int = 7) -> list[float] | None:
    if len(xs) < 5:
        return None
    rng = random.Random(seed)
    est = sorted(percentiles([rng.choice(xs) for _ in xs])["p95"] or 0.0 for _ in range(n))
    return [est[int(0.025 * n)], est[int(0.975 * n) - 1]]


def _summary(ms: list[float], pages: int, wall_s: float) -> dict[str, Any]:
    return {
        "n": len(ms),
        "ms": percentiles(ms),
        "p95_ci95_ms": _p95_ci(ms),
        "pages_per_min": round(pages / wall_s * 60, 2) if wall_s else None,
    }


def baseline(docs: list[SynthDoc], tmp: Path) -> tuple[list[float], ResourceMeter]:
    prov = TesseractCliProvider()
    meter = ResourceMeter()
    out = []
    for d in docs:
        with meter.measure():
            t0 = time.perf_counter()
            pdf = pdfium.PdfDocument(d.pdf)
            img = pdf[0].render(scale=DPI / 72).to_pil()
            path = tmp / f"{d.sha256}.png"
            img.save(path)
            prov.recognize(PageInput(path, img.width, img.height, DPI, 0, d.sha256, LANGS), 120.0)
            out.append((time.perf_counter() - t0) * 1000)
            pdf.close()
    return out, meter


def _context(var: Path) -> tuple[AppContext, Any]:
    """A fresh context and an operator scope in its own tenant."""
    ctx = build_context(var, profile="cpu")
    ids = IdentityService(ctx.db)
    boot = ids.bootstrap("perf")
    admin = ids.authenticate(boot.api_key)
    op = ids.authenticate(ids.create_api_key(admin, ids.create_principal(admin, "perf-op", {"operator"})))
    return ctx, op


def _job(
    ctx: AppContext, scope: Any, d: SynthDoc, mode: str, stages: dict[str, list[int]] | None = None
) -> tuple[float, int]:
    t0 = time.perf_counter()
    res = ctx.intake.submit(
        scope,
        "perf.pdf",
        io.BytesIO(d.pdf),
        None,
        {
            "engines": ["E09"],
            "native_text": "off",
            "mode": mode,
            "languages": LANGS,
            "dpi": DPI,
            "fields": [],
        },
    )
    ctx.runner().run_until_idle(max_steps=400)
    ms = (time.perf_counter() - t0) * 1000
    with ctx.db.tenant_session(scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        if job.status not in ("succeeded", "partial"):
            raise RuntimeError(f"job {res.job_id} ended {job.status}")
        if stages is not None:
            for n in build_trace(s, job, "summary")["nodes"]:
                if n["run_ms"] is not None:
                    stages.setdefault(n["node_id"], []).append(n["run_ms"])
        items = s.execute(
            select(WorkItem.node_id, WorkItem.result).where(
                WorkItem.job_id == res.job_id, WorkItem.node_id.in_(("recognize", "repair"))
            )
        ).all()
    calls = 0
    for node, result in items:
        if node == "recognize" and result:
            calls += sum(len(v) for v in result["engines"].values())
        elif node == "repair" and result:
            calls += int(result.get("attempts", 0))
    return ms, calls


def pipeline(mode: str, warm: list[SynthDoc], cold: list[SynthDoc], tmp: Path) -> dict[str, Any]:
    cold_ms = []
    for i, d in enumerate(cold):
        ctx, op = _context(tmp / f"{mode}-cold-{i}")
        cold_ms.append(_job(ctx, op, d, mode)[0])
        ctx.db.dispose()
    var = tmp / f"{mode}-warm"
    ctx, scope = _context(var)
    _job(ctx, scope, generate(9_999, pages=1), mode)  # first job of the context is the cold one
    disk0 = _du(var)
    meter = ResourceMeter()
    ms, calls = [], []
    stages: dict[str, list[int]] = {}
    for d in warm:
        with meter.measure():
            t, c = _job(ctx, scope, d, mode, stages)
        ms.append(t)
        calls.append(c)
    disk = _du(var) - disk0
    ctx.db.dispose()
    wall = sum(ms) / 1000
    return {
        "warm": _summary(ms, len(warm), wall),
        "cold": {"n": len(cold_ms), "ms": percentiles(cold_ms), "values_ms": [round(x, 1) for x in cold_ms]},
        "calls_per_page": {"mean": sum(calls) / len(calls), "max": max(calls)},
        "disk_bytes_per_page": round(disk / len(warm)),
        "stage_run_ms_p50": {k: percentiles([float(x) for x in v])["p50"] for k, v in stages.items()},
        "resources": meter.report(pages=len(warm)),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--warm", type=int, default=20)
    ap.add_argument("--cold", type=int, default=3)
    args = ap.parse_args()
    prov = TesseractCliProvider()
    if shutil.which("tesseract") is None:
        print(json.dumps({"status": "BLOCKED", "reason": "tesseract not installed"}))
        return 2
    warm = [generate(5_000 + i, pages=1) for i in range(args.warm)]
    cold = [generate(6_000 + i, pages=1) for i in range(args.cold)]
    report: dict[str, Any] = {
        "scope": "offline_real",
        "engine": {"id": "E09", "version": prov.version()},
        "host": {
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cpus": os.cpu_count(),
            "cpu_model": next(
                (
                    ln.split(":", 1)[1].strip()
                    for ln in Path("/proc/cpuinfo").read_text().splitlines()
                    if ln.startswith("model name")
                ),
                None,
            )
            if Path("/proc/cpuinfo").exists()
            else None,
        },
        "conditions": {
            "dpi": DPI,
            "languages": LANGS,
            "pages_per_doc": 1,
            "native_text": "off",
            "fields": [],
        },
        "gpu": None,
        "gpu_reason": "no GPU is used by the offline CPU path; GPU work needs an approved window",
    }
    with tempfile.TemporaryDirectory(prefix="omniocr-perf-") as td:
        tmp = Path(td)
        base_ms, base_meter = baseline(warm, tmp)
        report["baseline"] = _summary(base_ms, len(warm), sum(base_ms) / 1000) | {
            "resources": base_meter.report(pages=len(warm))
        }
        for mode in ("fast", "balanced"):
            report[mode] = pipeline(mode, warm, cold, tmp)
    b95 = report["baseline"]["ms"]["p95"]
    f95 = report["fast"]["warm"]["ms"]["p95"]
    bal95 = report["balanced"]["warm"]["ms"]["p95"]
    report["targets"] = {
        "balanced_p95_over_baseline": {
            "ratio": round(bal95 / b95, 3),
            "target": "<= 2.0",
            "met": bal95 <= 2 * b95,
        },
        "fast_orchestration_overhead": {
            "ratio": round(f95 / b95 - 1, 3),
            "absolute_ms": round(f95 - b95, 1),
            "target": "<= 0.15",
            "met": f95 - b95 <= 0.15 * b95,
        },
        "slo": "NOT_CLAIMED: needs production hardware and business approval",
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    print(json.dumps(report["targets"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
