"""Paired CPU study of ADE dispatch, routing and recovery. No fixture responses or remote providers.

Use a new --out for a frozen development cohort. Each complete observation
is checkpointed before the next run. Results contain metrics, never field text.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from omniocr.app_context import build_context
from omniocr.cli.main import _drive
from omniocr.data_factory.invoice import generate_invoice
from omniocr.engines.ppv5 import MobileCPU, MobileSetupError
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.evaluation.experiments import Preregistration, file_digest, record_run, register, tree_digest
from omniocr.evaluation.fields import score_fields
from omniocr.evaluation.stats import Pair, holm, paired_bootstrap, percentiles
from omniocr.identity.service import IdentityService
from omniocr.observability.trace import build_trace
from omniocr.pipeline.queue import _ledger, budget_outstanding
from omniocr.storage.models import Invocation, Job, ReviewItem, RevisionRow

if TYPE_CHECKING or not __package__:
    from phase5_eval import SPECS, _structure, score_transcript
else:
    from .phase5_eval import SPECS, _structure, score_transcript

ROOT = Path(__file__).resolve().parents[1]
CONDITIONS: dict[str, dict[str, Any]] = {
    "sequence": dict(engines=["E09"]),
    "page_pairs": dict(engines=["E09"], page_parallelism=2),
    "routed": dict(engines=["E09", "E10"], mode="balanced"),
    "cross_read": dict(engines=["E09", "E10"], mode="accurate"),
    "repair": dict(engines=["E09", "E10"], mode="accurate", repair="auto", high_res_roi=True),
}
LOCAL_READERS: dict[str, dict[str, Any]] = {
    "balanced_e09": dict(engines=["E09"], mode="balanced"),
    "routed": CONDITIONS["routed"],
}
COMMON = {"native_text": "off", "dpi": 200, "languages": "auto", "repair": "off", "mode": "accurate"}


def item_scores(items: list[dict[str, Any]], fields: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Exact normalized value at the correct item and column. Missing and duplicate
    observations never pass. Do not store text in the study."""
    values: dict[str, list[Any]] = {}
    for field in fields:
        values.setdefault(field["name"], []).append(field.get("normalized"))
    scores = {}
    for column in ("name", "quantity", "amount"):
        paths = {f"line_items[{i}].{column}" for i in range(len(items))}
        groups = [values.get(f"line_items[{i}].{column}", []) for i in range(len(items))]
        scores[column] = dict(
            targets=len(items),
            matched=sum(
                len(group) == 1 and group[0] is not None and str(group[0]) == str(item[column])
                for group, item in zip(groups, items, strict=True)
            ),
            missing=sum(not any(v is not None for v in group) for group in groups),
            duplicate=sum(len(group) > 1 for group in groups),
            extra=sum(
                len(v)
                for k, v in values.items()
                if k.startswith("line_items[") and k.endswith("]." + column) and k not in paths
            ),
        )
    return scores


def preflight_readers(models: Path) -> dict[str, str]:
    """Check the actual model bytes and CPU runtime before opening a study input."""
    try:
        mobile = MobileCPU(models)
    except (MobileSetupError, RuntimeError):
        raise RuntimeError("E10 unavailable: check model directory, hashes, runtime and stop flag") from None
    version = TesseractCliProvider().version()
    if not version:
        raise RuntimeError("E09 unavailable: check local Tesseract")
    return {"E09": version, "E10": mobile.version()}


def signing_summary(bundle: dict[str, Any]) -> dict[str, int | bool]:
    """Count review leads without serializing values or equating them with verified days."""
    field: dict[str, Any] = next((f for f in bundle.get("fields", []) if f["name"] == "sign_date"), {})
    bands = bundle.get("repair", {}).get("date_bands", [])
    return {
        "isolated": "DATE_ISOLATED_HEADING" in field.get("reasons", []),
        "conflict": "FIELD_CONFLICT" in field.get("reasons", []),
        "anchored": bool(field.get("evidence")),
        "alternatives": len(field.get("alternatives", [])),
        "regional_reads": len(bands),
    }


def run_one(
    source: bytes, template: str, condition: str, models: Path, gt: dict[str, Any] | None = None
) -> dict[str, Any]:
    options = COMMON | (CONDITIONS | LOCAL_READERS)[condition] | {"schema": {"template": template}}
    with tempfile.TemporaryDirectory(prefix="ade-eval-") as temp:
        root = Path(temp)
        ctx = build_context(root, dsn=f"sqlite:///{root}/study.db", profile="cpu", ppocr_models=models)
        try:
            engines = {k: ctx.providers[k].version() for k in ("E09", "E10")}
            if not all(engines.values()) or any(getattr(ctx.providers[k], "remote", False) for k in engines):
                raise RuntimeError("local CPU engines required")
            ids = IdentityService(ctx.db)
            admin = ids.authenticate(ids.bootstrap("study").api_key)
            scope = ids.authenticate(
                ids.create_api_key(admin, ids.create_principal(admin, "run", {"operator"}))
            )
            begin = time.monotonic()
            jid = ctx.intake.submit(scope, "study.pdf", io.BytesIO(source), "frozen", options).job_id
            _drive(ctx, scope, jid, 250, ctx.profile.budgets.default_job_wall_seconds)
            elapsed = time.monotonic() - begin
            with ctx.db.tenant_session(scope) as s:
                job = s.get(Job, jid)
                if not job or job.status not in {"succeeded", "partial", "cancelled", "failed"}:
                    raise RuntimeError("run did not settle")
                nodes = build_trace(s, job, "summary")["nodes"]
                versions = s.scalars(select(RevisionRow).where(RevisionRow.job_id == jid)).all()
                inv = s.scalars(select(Invocation).where(Invocation.job_id == jid)).all()
                review = s.scalars(select(ReviewItem.id).where(ReviewItem.job_id == jid)).all()
                rows = _ledger(s, jid)
                spent = budget_outstanding(s, jid)
                if len(versions) > 1 or spent > job.budget_units or any(i.delivery == "remote" for i in inv):
                    raise RuntimeError("invalid execution boundary")
                bundle = versions[0].ir if versions else None
                fields = {(f.get("path") or f["name"]): f for f in (bundle or {}).get("fields", [])}
                joins = [p for n in nodes for p in n["page_outcomes"]]
                sends = Counter(i.provider for i in inv if i.wire_digest and i.tool.startswith("ocr."))
                bills = Counter(i.work_key for i in inv if i.billable_units)
                metrics = dict(
                    status=job.status,
                    versions=len(versions),
                    engines=engines,
                    wall_s=round(elapsed, 3),
                    queue_ms=sum(n["queued_ms"] or 0 for n in nodes),
                    limit_units=job.budget_units,
                    limit_s=ctx.profile.budgets.default_job_wall_seconds,
                    used_units=spent,
                    billed_units=sum(i.billable_units for i in inv),
                    duplicate_charges=sum(n - 1 for n in bills.values()),
                    unsettled=sum("settle" not in v and "release" not in v for v in rows.values()),
                    dispatches=dict(sends),
                    review_items=len(review),
                    paired_pages=sum("peer_page" in p for n in nodes for p in n["page_routes"]),
                    joined_pages=len(joins),
                    source_conflicts=sum(p.get("comparison") == "conflict" for p in joins),
                    missing_pages=sum(p.get("received") is False for p in joins),
                    fields={
                        spec.path: dict(
                            present=fields.get(spec.path, {}).get("normalized") is not None,
                            cited=bool(fields.get(spec.path, {}).get("evidence")),
                        )
                        for spec in SPECS[template]
                    },
                    quality=None,
                )
                if template == "purchase_contract":
                    metrics["signing"] = signing_summary(bundle or {})
                if gt is not None:
                    truth = {spec.path: gt["fields"].get(spec.path) for spec in SPECS[template]}
                    score = score_fields(
                        "study",
                        truth,
                        {k: f.get("normalized") for k, f in fields.items()},
                        SPECS[template],
                        {k: bool(f.get("evidence")) for k, f in fields.items()},
                    )
                    counts = score.counts()
                    if template == "vat_invoice":
                        metrics["line_items"] = item_scores(
                            gt["line_items"], (bundle or {}).get("fields", [])
                        )
                    metrics["quality"] = dict(
                        field_em=counts["correct"] / counts["truth"],
                        counts=counts,
                        critical=score.counts(True),
                        outcomes={o.path: o.status for o in score.outcomes},
                        document_em=score.document_em,
                        cer=score_transcript("study", gt, bundle).micro_cer(),
                        structure=_structure(gt, bundle, truth),
                    )
                return metrics
        finally:
            ctx.db.dispose()


def summarize(rows: list[dict[str, Any]], *, local_readers: bool = False) -> dict[str, Any]:
    conditions = LOCAL_READERS if local_readers else CONDITIONS
    baseline = next(iter(conditions))
    indexed = {(r["source"], r["condition"]): r for r in rows}
    sources = sorted({r["source"] for r in rows})
    if (
        not sources
        or len(indexed) != len(rows)
        or set(indexed) != {(i, c) for i in sources for c in conditions}
    ):
        raise ValueError("missing or duplicated observations")
    if len({(r["limit_units"], r["limit_s"], tuple(sorted(r["engines"].items()))) for r in rows}) != 1:
        raise ValueError("engine or budget drift")
    contrasts = {}
    totals = {}
    for name in conditions:
        group = [indexed[i, name] for i in sources]
        totals[name] = {
            "wall_s": percentiles([r["wall_s"] for r in group]),
            "used_units": sum(r["used_units"] for r in group),
            "completed": sum(r["status"] == "succeeded" for r in group),
            "document_em": sum(r["quality"]["document_em"] for r in group),
        }
        if local_readers:
            totals[name]["line_items"] = {
                column: {
                    key: sum(r["line_items"][column][key] for r in group)
                    for key in ("matched", "targets", "missing", "duplicate", "extra")
                }
                for column in ("name", "quantity", "amount")
            }
            totals[name]["calls"] = sum(sum(r["dispatches"].values()) for r in group)
            totals[name]["header_fields"] = {
                k: sum(r["quality"]["counts"][k] for r in group)
                for k in ("truth", "correct", "missing", "wrong", "inserted")
            }
            totals[name]["time_s"] = round(sum(r["wall_s"] for r in group), 3)
            totals[name]["review_items"] = sum(r["review_items"] for r in group)
        if name != baseline:
            contrasts[name] = paired_bootstrap(
                [
                    Pair(
                        str(i),
                        str(i),
                        indexed[i, baseline]["quality"]["field_em"],
                        indexed[i, name]["quality"]["field_em"],
                    )
                    for i in sources
                ],
                seed=107,
            )
    return dict(totals=totals, contrasts=holm(contrasts), default_changed=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=710776)
    parser.add_argument(
        "--local-readers",
        action="store_true",
        help="Compare balanced single Tesseract and automatic local routing with identical page budgets.",
    )
    args = parser.parse_args()
    try:
        preflight_readers(args.models)
    except RuntimeError as exc:
        parser.error(str(exc))
    conditions = LOCAL_READERS if args.local_readers else CONDITIONS
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    if args.local_readers:
        docs = [
            generate_invoice(args.seed + i, rows=n, vertical_sections=i in (2, 5, 7))
            for i, n in enumerate((7, 11, 13, 14, 17, 20, 23, 28))
        ]
    else:
        docs = [
            generate_invoice(args.seed, rows=36),
            generate_invoice(args.seed + 1, rows=38, vertical_sections=True, contradiction=True),
        ]
    frozen = [d.sha256 for d in docs]
    digest = hashlib.sha256(json.dumps(frozen).encode()).hexdigest()
    manifest = dict(
        inputs=frozen,
        code=tree_digest(ROOT / "src/omniocr", "*.py"),
        script=file_digest(Path(__file__)),
        profile=file_digest(ROOT / "configs/profiles/cpu.yaml"),
    )
    plan = Preregistration(
        "ade-local-readers-v2" if args.local_readers else "ade-invoice-pairs-v1",
        "Does local routing improve invoice field EM over balanced E09?"
        if args.local_readers
        else "Do more complex routes improve field EM over sequential E09?",
        "field_em",
        tuple(conditions),
        ("document", "field", "role", "structure"),
        {
            "options": COMMON,
            "conditions": conditions,
            "profile": manifest["profile"],
            "code": manifest["code"],
            "script": manifest["script"],
        },
        (
            "Development only. Report all field, line-item and dispatch counts "
            "without changing deployment policy."
        )
        if args.local_readers
        else "Development only. Retain sequential default.",
        digest,
        "dev",
    )
    registry = out / "registry.jsonl"
    register(registry, plan)
    manifest["started_at"] = datetime.now(UTC).isoformat()
    rows = []
    names = list(conditions)
    for i, doc in enumerate(docs):
        for name in names if i % 2 == 0 else reversed(names):
            file = out / f"run-{i}-{name}.json"
            if not file.exists():
                result = run_one(doc.pdf, "vat_invoice", name, args.models, doc.ground_truth)
                temp = file.with_suffix(".partial")
                temp.write_text(
                    json.dumps(dict(result, source=i, condition=name, plan=plan.digest()), sort_keys=True)
                )
                temp.replace(file)
            row = json.loads(file.read_text())
            if (row["plan"], row["source"], row["condition"]) != (plan.digest(), i, name):
                raise ValueError("unmatched checkpoint")
            rows.append(row)
            print(i, name, row["status"], row["dispatches"], row["wall_s"], flush=True)
    summary = summarize(rows, local_readers=args.local_readers)
    report = {"scope": "offline_cpu_generated_invoices_dev", "plan": plan.digest(), "rows": rows, **summary}
    if not (out / "report.json").exists():
        record_run(registry, plan.experiment_id, manifest, summary)
        with (out / "report.json").open("x") as f:
            json.dump(report, f, indent=2, sort_keys=True, allow_nan=False)
            f.write("\n")


if __name__ == "__main__":
    main()
