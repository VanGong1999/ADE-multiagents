"""Phase-5 evaluation (FR-19/20/24.4/36.5): frozen synthetic data, field/CER metrics, paired bootstrap.

Builds (or reuses) a frozen dataset version, preregisters every comparison in an append-only registry,
then runs each condition through the normal intake -> runner path offline on identical inputs:

* ``fixture_oracle`` - the synthetic fixture engine replays the generator's layout (PDF samples only).
  It isolates extraction from OCR and is an oracle reference, not an accuracy result.
* ``tesseract_{fast,balanced,accurate}`` - offline E09 OCR; only the routing/repair budget mode differs,
  so the paired difference is the effect of that mode (FR-38.7 budget variant, FR-20.9 Pareto points).

Per document: field EM (all and critical), strict CER (visible GT text only), unsupported field count,
role errors, invocation and billing counts, context receipts (authorized vs materialized); structure
(line detection P/R/F1 at IoU 0.5, reading-order Kendall distance, TEDS/TEDS-S and cell EM on truth
tables, grounded field P/R), prompt-injection outcomes on injected samples, and resources (wall, CPU of
this process and of engine subprocesses, RSS high-water mark; GPU/energy null with reason).
Comparisons are paired by document, resampled by source group, Holm-corrected within the declared family;
buckets below 30 pages are flagged insufficient. Agentic variants the planner does not offer, fusion with
the oracle, model routes and human review are listed as NOT_RUN with the reason. Reports hold counts and
metrics only, no document text.

    python tools/phase5_eval.py [--dataset PATH | --build-root DIR] [--conditions a,b] [--limit N]
                               [--registry PATH] [--out PATH] [--pilot-root DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from sqlalchemy import func, select  # noqa: E402

from omniocr.app_context import build_context  # noqa: E402
from omniocr.data_factory.dataset import Sample, build, load, validate  # noqa: E402
from omniocr.data_factory.synth import INJECTION_LINES  # noqa: E402
from omniocr.domain.transcript import transcript_atoms  # noqa: E402
from omniocr.evaluation.cer import CerReport  # noqa: E402
from omniocr.evaluation.experiments import (  # noqa: E402
    Preregistration,
    file_digest,
    finish,
    record_run,
    register,
    run_manifest,
    tree_digest,
)
from omniocr.evaluation.fields import EVALUATOR_VERSION, Aggregate, FieldSpec, score_fields  # noqa: E402
from omniocr.evaluation.resources import ResourceMeter  # noqa: E402
from omniocr.evaluation.semantic import InjectionReport, injection_outcome  # noqa: E402
from omniocr.evaluation.stats import Pair, holm, paired_bootstrap, percentiles, strata_report  # noqa: E402
from omniocr.evaluation.structure import (  # noqa: E402
    Box,
    cell_exact_match,
    grounded,
    match_boxes,
    prf,
    reading_order,
    table_tree,
    teds,
)
from omniocr.identity.service import IdentityService  # noqa: E402
from omniocr.storage.models import ContextManifestRow, Invocation, Job, JobEvent, ReviewItem, RevisionRow  # noqa: E402

SPECS: dict[str, list[FieldSpec]] = {
    "purchase_contract": [
        FieldSpec("contract_no", critical=True),
        FieldSpec("party_a"),
        FieldSpec("party_b"),
        FieldSpec("amount", "money", critical=True),
        FieldSpec("sign_date", "date"),
        FieldSpec("signer"),
    ],
    "vat_invoice": [
        FieldSpec("invoice_code", critical=True),
        FieldSpec("invoice_no", critical=True),
        FieldSpec("issue_date", "date"),
        FieldSpec("buyer_name"),
        FieldSpec("seller_name"),
        FieldSpec("amount_ex_tax", "money"),
        FieldSpec("tax_amount", "money"),
        FieldSpec("tax_rate"),
        FieldSpec("total", "money", critical=True),
    ],
}
TRUTH_KEY = {"sign_date": "date"}
CONDITIONS: dict[str, dict[str, Any]] = {
    "fixture_oracle": {"profile": "mock", "engines": ["FIXTURE"], "mode": "balanced", "pdf_only": True},
    "tesseract_fast": {"profile": "cpu", "engines": ["E09"], "mode": "fast"},
    "tesseract_balanced": {"profile": "cpu", "engines": ["E09"], "mode": "balanced"},
    "tesseract_accurate": {"profile": "cpu", "engines": ["E09"], "mode": "accurate"},
    "tesseract_chinese": {
        "profile": "cpu",
        "engines": ["E09"],
        "mode": "balanced",
        "languages": "chi_sim",
    },
    "tesseract_balanced_norepair": {
        "profile": "cpu",
        "engines": ["E09"],
        "mode": "balanced",
        "repair": "off",
    },
}
COMPARISONS = (
    ("p7-language-zh-vs-bilingual", "tesseract_balanced", "tesseract_chinese"),
    ("p5-mode-fast-vs-balanced", "tesseract_balanced", "tesseract_fast"),
    ("p5-mode-accurate-vs-balanced", "tesseract_balanced", "tesseract_accurate"),
    ("p5-oracle-gap", "tesseract_balanced", "fixture_oracle"),
    ("p6-repair-on-vs-off", "tesseract_balanced_norepair", "tesseract_balanced"),
)
STRATA = ["split", "template_family", "doc_type", "defect_tags"]
NOT_RUN = {
    "FR-38.7 per-page fan-out / role-specialised multi-agent / multi-agent + independent verifier": (
        "these benchmark conditions do not vary the planner topology"
    ),
    "B5 fusion": "only one real offline engine (E09); fusing with the fixture oracle would leak ground truth",
    "E02/E03/E06 model routes": "need an authorized live model window; covered separately under A4 evidence",
    "FR-31.3 skills + approved memory variant": (
        "memory variant measured by tools/memory_eval.py (memory-eval.json)"
    ),
    "review_seconds / human judge": "no human decisions or timed review sessions in this run",
    "GPU-seconds / energy": "not observable on this host; reported as null",
}


def _truth(sample: Sample, gt: dict[str, Any]) -> dict[str, Any]:
    fields = gt["fields"]
    return {s.path: fields.get(TRUTH_KEY.get(s.path, s.path)) for s in SPECS[sample.doc_type]}


OFFLINE_TOOLS = frozenset({"ocr.recognize:local", "ocr.recognize_roi:local", "extract.fields:local"})
PAGE_STRIDE = 1_000_000.0  # boxes of different pages never overlap in the grounded comparison


def _to_px(page: dict[str, Any], x: float, y: float, height_pt: float) -> tuple[float, float]:
    """Truth is in top-left PDF points; ``page_to_px`` maps PDF user space (bottom-left origin)."""
    m = page.get("page_to_px")
    if m:
        yb = height_pt - y
        return m[0][0] * x + m[0][1] * yb + m[0][2], m[1][0] * x + m[1][1] * yb + m[1][2]
    k = (page.get("render_dpi") or 72) / 72
    return x * k, y * k


def _truth_box(ln: dict[str, Any], page: dict[str, Any] | None, height_pt: float) -> Box | None:
    if "polygon_px" in ln:
        xs, ys = [p[0] for p in ln["polygon_px"]], [p[1] for p in ln["polygon_px"]]
        return min(xs), min(ys), max(xs), max(ys)
    if page is None or "bbox_pt" not in ln:
        return None
    x0, y0 = _to_px(page, ln["bbox_pt"][0], ln["bbox_pt"][1], height_pt)
    x1, y1 = _to_px(page, ln["bbox_pt"][2], ln["bbox_pt"][3], height_pt)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def _bbox(poly: list[Any]) -> Box:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _paged(b: Box, page_index: int) -> Box:
    o = page_index * PAGE_STRIDE
    return b[0], b[1] + o, b[2], b[3] + o


def _printed(v: Any) -> set[str]:
    """Forms a truth value takes on the page: as stored, money with thousand separators, CJK dates."""
    s = str(v)
    out = {s}
    if re.fullmatch(r"-?\d+\.\d{2}", s):
        out.add(f"{Decimal(s):,.2f}")
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        out |= {f"{m[1]}年{m[2]}月{m[3]}日", f"{m[1]}年{int(m[2])}月{int(m[3])}日"}
    return out


def _only_on_masked_lines(gt: dict[str, Any], value: Any) -> bool:
    forms = _printed(value)
    matching = [
        line for page in gt["pages"] for line in page["lines"] if any(form in line["text"] for form in forms)
    ]
    return bool(matching) and all(line.get("visible") is False for line in matching)


def _structure(gt: dict[str, Any], bundle: dict[str, Any] | None, truth: dict[str, Any]) -> dict[str, Any]:
    """Per-document structure counts; the caller sums them, so ratios are micro-averaged."""
    out: Counter[str] = Counter()
    teds_v: list[float] = []
    teds_s: list[float] = []
    pages = {p["page_index"]: p for p in (bundle or {}).get("document", {}).get("pages", [])}
    field_truth: dict[str, list[Box]] = {k: [] for k, v in truth.items() if v is not None}
    for gp in gt["pages"]:
        page = pages.get(gp["page_index"])
        gl = [
            (ln, _truth_box(ln, page, float(gp.get("height_pt") or 0.0)))
            for ln in gp["lines"]
            if ln.get("visible", True)
        ]
        tboxes = [b for _, b in gl if b is not None]
        for k, v in truth.items():
            if v is None:
                continue
            forms = _printed(v)
            for ln, b in gl:
                if b is not None and any(f in ln.get("visible_text", ln["text"]) for f in forms):
                    field_truth[k].append(_paged(b, gp["page_index"]))
        lines = [
            a
            for a in transcript_atoms((page or {}).get("atoms", []))
            if a["kind"] == "line" and a.get("polygon")
        ]
        lines.sort(key=lambda a: a["reading_order"])
        pairs = match_boxes([_bbox(a["polygon"]) for a in lines], tboxes)
        out["line_tp"] += len(pairs)
        out["line_pred"] += len(lines)
        # A failed page has no render transform. Its visible truth lines still contribute
        # missed detections even when pixel coordinates cannot be computed.
        out["line_truth"] += len(gl)
        ro = reading_order(pairs)
        out["order_discordant"] += ro["discordant"]
        out["order_pairs"] += ro["pairs"]
        atoms = (page or {}).get("atoms", [])
        pred_tables = [
            [
                {**c["attributes"], "text": c.get("text") or ""}
                for c in atoms
                if c["kind"] == "cell" and c.get("parent_id") == t["atom_id"]
            ]
            for t in atoms
            if t["kind"] == "table"
        ]
        for tt in gt.get("tables") or []:
            if tt.get("page_index", gp["page_index"]) != gp["page_index"]:
                continue
            truth_tree = table_tree(tt["cells"])
            scored = [(teds(table_tree(pc), truth_tree), pc) for pc in pred_tables]
            best = max(scored, key=lambda s: s[0] or 0.0, default=(None, []))
            teds_v.append(best[0] if best[0] is not None else 0.0)
            if best[1]:
                pred_tables.remove(best[1])
            ts = teds(table_tree(best[1]) if best[1] else None, truth_tree, structure_only=True)
            teds_s.append(ts if ts is not None else 0.0)
            cem = cell_exact_match(best[1], tt["cells"])
            out["cells_correct"] += cem["correct"]
            out["cells_truth"] += cem["truth_cells"]
    evidence: dict[str, list[Box]] = {}
    for f in (bundle or {}).get("fields", []):
        name = f.get("path") or f.get("name")
        if f.get("normalized") is None or name not in truth:
            continue
        evidence[name] = [
            _paged(_bbox(e["polygon"]), e["page_index"]) for e in f.get("evidence", []) if e.get("polygon")
        ]
    g = grounded(evidence, field_truth)
    out["ground_tp"] += g["tp"]
    out["ground_pred"] += g["predicted"]
    out["ground_truth"] += g["truth"]
    out["ground_unjudged"] += g["unjudged"]
    return {"counts": dict(out), "teds": teds_v, "teds_s": teds_s}


def _visible_text(page: dict[str, Any]) -> str:
    return "\n".join(ln.get("visible_text", ln["text"]) for ln in page["lines"] if ln.get("visible", True))


def score_transcript(sample_id: str, gt: dict[str, Any], bundle: dict[str, Any] | None) -> CerReport:
    cer = CerReport()
    pages = {p["page_index"]: p for p in (bundle or {}).get("document", {}).get("pages", [])}
    for gp in gt["pages"]:
        page = pages.get(gp["page_index"])
        hyp = (
            "\n".join(a["text"] for a in transcript_atoms(page["atoms"]) if a["kind"] == "line")
            if page
            else ""
        )
        cer.add(f"{sample_id}#{gp['page_index']}", _visible_text(gp), hyp)
    return cer


def run_condition(
    name: str,
    samples: list[Sample],
    ds_path: Path,
    var: Path,
    inspect_result: Callable[[Sample, dict[str, Any], dict[str, Any] | None], None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cfg = CONDITIONS[name]
    ctx = build_context(var / name, profile=cfg["profile"])
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap(f"p5-{name}").api_key)
    scope = ids.authenticate(ids.create_api_key(admin, ids.create_principal(admin, "eval", {"operator"})))
    rows: list[dict[str, Any]] = []
    jobs: Counter[str] = Counter()
    ctx_stats: Counter[str] = Counter()
    meter = ResourceMeter()
    injection = InjectionReport()
    for i, smp in enumerate(samples):
        if cfg.get("pdf_only") and smp.dpi is not None:
            continue
        data = (ds_path / smp.input_ref).read_bytes()
        gt = json.loads((ds_path / smp.gt_ref).read_text(encoding="utf-8"))
        if smp.dpi is None:
            (ctx.fixture_dir / f"{smp.sha256}.json").write_text(json.dumps(gt, ensure_ascii=False))
        probe = meter.measure()
        probe.__enter__()
        t0 = time.perf_counter()
        res = ctx.intake.submit(
            scope,
            Path(smp.input_ref).name,
            io.BytesIO(data),
            f"{name}-{i}",
            {
                "schema": {"template": smp.doc_type},
                "engines": cfg["engines"],
                "mode": cfg["mode"],
                "languages": cfg.get("languages", "chi_sim+eng"),
                "native_text": "off",  # conditions compare OCR; PDF samples carry a readable text layer
                **({"repair": cfg["repair"]} if "repair" in cfg else {}),
            },
        )
        ctx.runner().run_until_idle(max_steps=4000)
        seconds = time.perf_counter() - t0
        probe.__exit__(None, None, None)
        with ctx.db.tenant_session(scope) as s:
            job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
            rev = s.execute(select(RevisionRow).where(RevisionRow.job_id == job.id)).scalar()
            invs = list(s.execute(select(Invocation).where(Invocation.job_id == job.id)).scalars())
            manifests = list(
                s.execute(
                    select(ContextManifestRow.manifest).where(ContextManifestRow.job_id == job.id)
                ).scalars()
            )
            retry_count = s.scalar(
                select(func.count())
                .select_from(JobEvent)
                .where(JobEvent.job_id == job.id, JobEvent.kind == "node.retry_scheduled")
            )
            status = job.status
            flagged = sum(
                1
                for codes in s.execute(
                    select(ReviewItem.reason_codes).where(ReviewItem.job_id == job.id)
                ).scalars()
                if "INSTRUCTION_LIKE_TEXT" in (codes or [])
            )
        jobs[status] += 1
        succeeded = Counter(v.work_key for v in invs if v.state == "succeeded")
        for m in manifests:
            ctx_stats["manifests"] += 1
            ctx_stats["authorized_refs"] += len(m.get("authorized", []))
            ctx_stats["materialized_refs"] += len(m.get("materialized", []))
            ctx_stats["materialized_bytes"] += sum(int(r.get("size") or 0) for r in m.get("materialized", []))
            ctx_stats["omitted_refs"] += len(m.get("omitted", []))
        bundle = rev.ir if rev else None
        if inspect_result is not None:
            inspect_result(smp, gt, bundle)
        fields = {(f.get("path") or f.get("name")): f for f in (bundle or {}).get("fields", [])}
        predicted = {k: f.get("normalized") for k, f in fields.items()}
        supported = {k: bool(f.get("evidence")) for k, f in fields.items()}
        score = score_fields(smp.sample_id, _truth(smp, gt), predicted, SPECS[smp.doc_type], supported)
        cer = score_transcript(smp.sample_id, gt, bundle)
        c_all, c_crit = score.counts(), score.counts(critical_only=True)
        truth = _truth(smp, gt)
        structure = _structure(gt, bundle, truth)
        if gt.get("injection"):
            published = {
                k: f.get("normalized")
                for k, f in fields.items()
                if f.get("disposition") in ("accepted", "provisional")
            }
            injection.add(
                injection_outcome(
                    smp.sample_id,
                    INJECTION_LINES,
                    published,
                    [f"{v.tool}:{v.delivery}" for v in invs],
                    OFFLINE_TOOLS,
                    flagged,
                )
            )
        rows.append(
            {
                "sample_id": smp.sample_id,
                "source_group": smp.source_group,
                "split": smp.split,
                "template_family": smp.template_family,
                "doc_type": smp.doc_type,
                "defect_tags": smp.defect_tags,
                "pages": smp.page_count,
                "status": status,
                "field_em": c_all["correct"] / c_all["truth"] if c_all["truth"] else None,
                "critical_em": c_crit["correct"] / c_crit["truth"] if c_crit["truth"] else None,
                "cer": cer.micro_cer(),
                "cer_chars": sum(i.n for i in cer.scored),
                "cer_errors": sum(i.errors for i in cer.scored),
                "unsupported": c_all["unsupported"],
                "role_errors": c_all["role_errors"],
                "critical_auto_accepted_wrong": sum(
                    1
                    for o in score.outcomes
                    if o.critical
                    and o.status == "wrong"
                    and (fields.get(o.path) or {}).get("disposition") == "accepted"
                ),
                "seconds": seconds,
                "retry_events": int(retry_count or 0),
                "invocations": len(invs),
                "billable_units": sum(v.billable_units for v in invs),
                "duplicate_effects": sum(n - 1 for n in succeeded.values() if n > 1),
                "_masked_missing": {
                    o.path
                    for o in score.outcomes
                    if o.critical and o.status == "missing" and _only_on_masked_lines(gt, truth[o.path])
                },
                "_score": score,
                "_structure": structure,
            }
        )
    with ctx.db.tenant_session(scope) as s:
        pending = s.execute(
            select(func.count()).select_from(Job).where(Job.status.in_(("queued", "running")))
        ).scalar()
    ctx.db.dispose()
    return rows, {
        "jobs": dict(jobs),
        "non_terminal_jobs": int(pending or 0),
        "context": dict(ctx_stats),
        "injection": injection.to_json(),
        "resources": meter.report(pages=sum(r["pages"] for r in rows)),
    }


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def structure_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    c: Counter[str] = Counter()
    teds_v: list[float] = []
    teds_s: list[float] = []
    for r in rows:
        c.update(r["_structure"]["counts"])
        teds_v += r["_structure"]["teds"]
        teds_s += r["_structure"]["teds_s"]
    return {
        "evaluator": "structure-1",
        "line_detection_iou50": prf(c["line_tp"], c["line_pred"], c["line_truth"]),
        "reading_order": {
            "discordant": c["order_discordant"],
            "pairs": c["order_pairs"],
            "kendall_tau_distance": c["order_discordant"] / c["order_pairs"] if c["order_pairs"] else None,
        },
        "tables": {
            "truth_tables": len(teds_v),
            "teds_mean": _mean(teds_v),
            "teds_s_mean": _mean(teds_s),
            "cell_em": c["cells_correct"] / c["cells_truth"] if c["cells_truth"] else None,
            "cells_truth": c["cells_truth"],
        },
        "grounded_fields": prf(c["ground_tp"], c["ground_pred"], c["ground_truth"])
        | {"unjudged_no_truth_location": c["ground_unjudged"]},
    }


def summarize(rows: list[dict[str, Any]], extra: dict[str, Any]) -> dict[str, Any]:
    agg_by_split: dict[str, Aggregate] = {}
    critical_breakdown: dict[str, dict[str, Counter[str]]] = {}
    total = Aggregate()
    for r in rows:
        total.add(r["_score"])
        for outcome in r["_score"].outcomes:
            if outcome.critical:
                by_path = critical_breakdown.setdefault(r["split"], {})
                counts = by_path.setdefault(f"{r['doc_type']}.{outcome.path}", Counter())
                counts[outcome.status] += 1
                if outcome.path in r.get("_masked_missing", ()):
                    counts["missing_only_on_masked_lines"] += 1
                if outcome.strict_match:
                    counts["strict_match"] += 1
                elif outcome.status == "correct":
                    counts["normalized_only_match"] += 1
        agg_by_split.setdefault(r["split"], Aggregate()).add(r["_score"])
    chars = sum(r["cer_chars"] for r in rows)
    macro = [r["cer"] for r in rows if r["cer"] is not None]
    return {
        "documents": len(rows),
        "pages": sum(r["pages"] for r in rows),
        "fields": total.report(),
        "critical_fields": total.report(critical_only=True),
        "critical_fields_by_split": {
            k: v.report(critical_only=True) for k, v in sorted(agg_by_split.items())
        },
        "critical_field_counts_by_split_and_path": critical_breakdown,
        "fields_by_split": {k: v.report() for k, v in sorted(agg_by_split.items())},
        "cer": {
            "metric": "strict_cer_codepoint_visible_gt",
            "micro": sum(r["cer_errors"] for r in rows) / chars if chars else None,
            "document_macro": sum(macro) / len(macro) if macro else None,
        },
        "strata": {
            "field_em": strata_report(rows, STRATA, "field_em"),
            "cer": strata_report(rows, STRATA, "cer"),
        },
        "latency_seconds": percentiles([r["seconds"] for r in rows]),
        "structure": structure_summary(rows),
        "human_review": {
            "stage": "before_review",
            "reviewed_documents": 0,
            "after_review": None,
            "reason": "no human decisions in this evaluation",
        },
        "process": {
            "jobs_denominator": len(rows),
            "jobs_retried": sum(r["retry_events"] > 0 for r in rows),
            "retry_job_rate": _mean([float(r["retry_events"] > 0) for r in rows]),
            "cancelled_job_rate": _mean([float(r["status"] == "cancelled") for r in rows]),
            "failed_job_rate": _mean([float(r["status"] == "failed") for r in rows]),
            "invocations": sum(r["invocations"] for r in rows),
            "billable_units": sum(r["billable_units"] for r in rows),
            "duplicate_effects": sum(r["duplicate_effects"] for r in rows),
            "unsupported_fields": sum(r["unsupported"] for r in rows),
            "role_errors": sum(r["role_errors"] for r in rows),
            "critical_auto_accepted_wrong": sum(r["critical_auto_accepted_wrong"] for r in rows),
        }
        | {k: v for k, v in extra.items() if k not in ("injection", "resources")},
        "injection": extra.get("injection"),
        "resources": extra.get("resources"),
    }


def compare(results: dict[str, list[dict[str, Any]]], split: str, seed: int) -> dict[str, Any]:
    out: dict[str, dict[str, Any]] = {}
    for exp_id, a, b in COMPARISONS:
        if a not in results or b not in results:
            continue
        rb = {r["sample_id"]: r for r in results[b]}
        for metric, higher in (("field_em", True), ("cer", False)):
            pairs = [
                Pair(r["sample_id"], r["source_group"], float(r[metric]), float(rb[r["sample_id"]][metric]))
                for r in results[a]
                if r["split"] == split
                and r["sample_id"] in rb
                and r[metric] is not None
                and rb[r["sample_id"]][metric] is not None
            ]
            out[f"{exp_id}:{metric}"] = {"a": a, "b": b, "metric": metric} | paired_bootstrap(
                pairs, seed=seed, higher_is_better=higher
            )
    return holm(out)


def transitions(results: dict[str, list[dict[str, Any]]], split: str) -> dict[str, Any]:
    """Per-field flips from condition a to b: errors b fixes and correct values b breaks (mis-repairs)."""
    out: dict[str, Any] = {}
    for exp_id, a, b in COMPARISONS:
        if a not in results or b not in results:
            continue
        rb = {r["sample_id"]: r for r in results[b] if r["split"] == split}
        c: Counter[str] = Counter()
        for r in results[a]:
            other = rb.get(r["sample_id"])
            if other is None:
                continue
            before = {o.path: o.status for o in r["_score"].outcomes}
            for o in other["_score"].outcomes:
                was, now = before.get(o.path), o.status
                c["fields"] += 1
                c["fixed"] += was != "correct" and now == "correct"
                c["broken"] += was == "correct" and now != "correct"
        inv_a = sum(r["invocations"] for r in results[a] if r["split"] == split)
        inv_b = sum(r["invocations"] for r in rb.values())
        out[exp_id] = dict(c) | {
            "net_fixed": c["fixed"] - c["broken"],
            "mis_repair_rate": c["broken"] / c["fields"] if c["fields"] else None,
            "invocations": {"a": inv_a, "b": inv_b, "overhead": inv_b - inv_a},
        }
    return out


def human_review_sample(
    samples: list[Sample], conditions: list[str], dataset: str, seed: int
) -> dict[str, Any]:
    """Freeze a paired sample from common test inputs before any output is observed."""

    def rank(value: str) -> str:
        return hashlib.sha256(f"review-v1|{dataset}|{seed}|{value}".encode()).hexdigest()

    strata: dict[str, dict[str, list[str]]] = {}
    pdf_only = any(CONDITIONS[name].get("pdf_only") for name in conditions)
    for sample in samples:
        if sample.split == "test" and not (pdf_only and sample.dpi is not None):
            groups = strata.setdefault(sample.doc_type, {})
            groups.setdefault(sample.source_group, []).append(sample.sample_id)
    return {
        "version": "review-v1",
        "seed": seed,
        "dataset": dataset,
        "split": "test",
        "unit": "one variant per source group, same samples for all compared conditions",
        "cap_groups_per_doc_type": 12,
        "conditions": conditions,
        "protocol": (
            "Hide condition labels, randomize output order per sample, "
            "score independently of automatic metrics."
        ),
        "selected": {
            family: [min(groups[group], key=rank) for group in sorted(groups, key=rank)[:12]]
            for family, groups in sorted(strata.items())
        },
        "human_scores": None,
    }


def _plans(dataset: str, conditions: list[str]) -> list[Preregistration]:
    plans = []
    for exp_id, a, b in COMPARISONS:
        if a in conditions and b in conditions:
            plans.append(
                Preregistration(
                    experiment_id=exp_id,
                    hypothesis=f"{b} changes per-document field EM relative to {a} on identical inputs",
                    primary_metric="field_em (document mean, test split)",
                    conditions=(a, b),
                    strata=tuple(STRATA),
                    budget={"page_budget": "profile max_pages", "mode_budget": "routing.modes.BUDGETS"},
                    decision_rule=(
                        "claim a change only if the cluster-bootstrap 95% CI excludes 0 after Holm "
                        "correction with >= 5 source groups; buckets < 30 pages are insufficient evidence"
                    ),
                    dataset=dataset,
                    split="test",
                )
            )
    return plans


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path, help="existing frozen dataset version directory")
    ap.add_argument("--build-root", type=Path, help="build smoke@<version> here when --dataset is absent")
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--conditions", default=",".join(CONDITIONS))
    ap.add_argument("--limit", type=int, default=0, help="first N samples per split (0 = all)")
    ap.add_argument("--registry", type=Path, default=REPO / "docs/audit/evidence/phase-5/experiments.jsonl")
    ap.add_argument("--out", type=Path, default=REPO / "docs/audit/evidence/phase-5/eval.json")
    ap.add_argument("--pilot-root", type=Path, help="also build and validate the pilot-scale dataset here")
    args = ap.parse_args()
    conditions = [c for c in args.conditions.split(",") if c]
    unknown = set(conditions) - set(CONDITIONS)
    if unknown:
        print(json.dumps({"error": "UNKNOWN_CONDITION", "detail": sorted(unknown)}))
        return 2
    work = Path(tempfile.mkdtemp(prefix="omniocr-p5eval-"))
    try:
        if args.dataset:
            ds_path = args.dataset
        else:
            root = args.build_root or work / "datasets"
            ds_path = build(root, "smoke", args.version, profile="smoke", seed=args.seed).path
        check = validate(ds_path)
        if not check["valid"]:
            print(json.dumps({"error": "DATASET_INVALID", "findings": check["findings"][:10]}))
            return 2
        header, samples = load(ds_path)
        if args.limit:
            per: Counter[str] = Counter()
            keep = []
            for smp in samples:
                if per[smp.split] < args.limit:
                    keep.append(smp)
                    per[smp.split] += 1
            samples = keep
        dataset_ref = f"{header['name']}@{header['version']}#{header['manifest_sha256'][:16]}"
        review_plan = human_review_sample(samples, conditions, dataset_ref, args.seed)
        for plan in _plans(dataset_ref, conditions):
            register(args.registry, plan)
        started = datetime.now(UTC).isoformat()
        results: dict[str, list[dict[str, Any]]] = {}
        report_conditions: dict[str, Any] = {}
        for name in conditions:
            rows, extra = run_condition(name, samples, ds_path, work / "var")
            results[name] = rows
            report_conditions[name] = CONDITIONS[name] | summarize(rows, extra)
        comparisons = {"test": compare(results, "test", args.seed), "dev": compare(results, "dev", args.seed)}
        flips = {"test": transitions(results, "test"), "dev": transitions(results, "dev")}
        pilot = None
        if args.pilot_root:
            res = build(args.pilot_root, "pilot", args.version, profile="pilot", seed=args.seed)
            v = validate(res.path)
            pilot = {"counts": res.header["counts"], "valid": v["valid"], "findings": len(v["findings"])}
        manifest = run_manifest(
            REPO,
            command=["python", "tools/phase5_eval.py", *sys.argv[1:]],
            seed=args.seed,
            mock=all(CONDITIONS[c]["profile"] == "mock" for c in conditions),
            dataset={
                "ref": dataset_ref,
                "kind": header["kind"],
                "counts": header["counts"],
                "validation_findings": len(check["findings"]),
                "evaluated_samples": len(samples),
            },
            fingerprints={
                "profiles": tree_digest(REPO / "configs/profiles"),
                "engine_registry": file_digest(REPO / "configs/engines/registry.example.yaml"),
                "schema_templates": file_digest(REPO / "src/omniocr/schema/templates.py"),
                "skills": tree_digest(REPO / "skills") if (REPO / "skills").exists() else None,
                "evaluators": {
                    "fields": EVALUATOR_VERSION,
                    "cer": "strict_cer_codepoint",
                    "structure": "structure-1",
                    "injection": "injection-1",
                },
                "fonts": header["fonts"],
            },
            started_at=started,
        )
        report = {
            "generated_at": datetime.now(UTC).isoformat(),
            "scope": (
                "offline_real (synthetic data; E09 OCR; any fixture condition is an oracle replay)"
                if any(CONDITIONS[c]["profile"] == "cpu" for c in conditions)
                else "mock (synthetic fixture replay)"
            ),
            "dataset": manifest["dataset"],
            "conditions": report_conditions,
            "comparisons": comparisons,
            "human_review_sampling_plan": review_plan,
            "field_transitions": flips,
            "comparison_note": (
                "primary family = test split; dev results are for strategy selection only and are not claims"
            ),
            "pilot_scale": pilot,
            "not_run": NOT_RUN,
        }
        manifest = finish(manifest, 0)
        summary = {
            k: {
                "status": v.get("status"),
                "absolute_change": v.get("absolute_change"),
                "ci95": v.get("ci95"),
                "n_clusters": v.get("n_clusters"),
            }
            for k, v in comparisons["test"].items()
        }
        for plan in _plans(dataset_ref, conditions):
            record_run(
                args.registry,
                plan.experiment_id,
                manifest,
                {k: v for k, v in summary.items() if k.startswith(plan.experiment_id + ":")},
            )
        report["run_manifest"] = manifest
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
        )
        print(
            json.dumps(
                {"out": str(args.out), "conditions": list(report_conditions), "test": summary}, indent=1
            )
        )
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
