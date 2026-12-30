"""Offline-real run of the normal pipeline over approved internal documents (approval A2).

Read-only and local: each original is opened for reading only, Tesseract (E09) runs on CPU and the rules
extractor is the only extractor, so nothing can be sent out (uploads also have no approved-sample lineage,
which the egress policy denies on its own). The working directory under ``var/`` is deleted afterwards.
By default the report holds behaviour counts only. Optional local human reference files are matched
by digest. Reports contain no names, source paths, recognized text or field values.

    python tools/internal_eval.py [--invoices 29] [--contracts 10] [--out PATH]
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from sqlalchemy import select  # noqa: E402

from omniocr.app_context import AppContext, build_context  # noqa: E402
from omniocr.cli.main import _drive  # noqa: E402
from omniocr.config import active_approval  # noqa: E402
from omniocr.evaluation.fields import EVALUATOR_VERSION, FieldSpec, score_fields  # noqa: E402
from omniocr.evaluation.stats import Pair, holm, paired_bootstrap  # noqa: E402
from omniocr.extraction.parse import loads_strict  # noqa: E402
from omniocr.identity.service import IdentityService  # noqa: E402
from omniocr.storage.models import GraphRevisionRow, Job, RevisionRow  # noqa: E402

TEMPLATE = {"invoice": "vat_invoice", "contract": "purchase_contract"}
SUFFIX = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}
MAX_PER_KIND = 100


def _code(reason: str) -> str:
    return reason.split(":", 1)[0]


CONTRACT_FIELDS = {
    "amount": "money",
    "sign_date": "date",
    "party_a": "string",
    "party_b": "string",
    "signer": "string",
    "contract_no": "string",
}


def reading_diagnostics(field: dict[str, Any]) -> Counter[str]:
    """Count fields, not repeated proposals. Never expose literals or candidate IDs."""
    normalized = field.get("normalized") is not None
    evidence = bool(field.get("evidence"))
    alternatives = field.get("alternatives") or []
    return Counter(
        normalized=int(normalized),
        conflicts=int("FIELD_CONFLICT" in field.get("reasons", [])),
        with_evidence=int(evidence),
        unparsed_with_evidence=int(evidence and not normalized),
        unlocated_without_value=int(not evidence and not normalized),
        alternative_with_value=int(
            not normalized
            and any(alt.get("value") is not None and alt.get("citation") for alt in alternatives)
        ),
        month_precision=int((field.get("provenance") or {}).get("precision") == "month"),
    )


def annotated_counts(labels: dict[str, str | None], bundle: dict[str, Any] | None) -> dict[str, int]:
    """Only explicitly annotated fields count. A missing revision still incurs misses."""
    if (
        not isinstance(labels, dict)
        or not labels
        or not labels.keys() <= CONTRACT_FIELDS.keys()
        or any(v is not None and (not isinstance(v, str) or not v.strip()) for v in labels.values())
    ):
        raise ValueError("invalid contract annotation")
    fields = {f["name"]: f for f in (bundle or {}).get("fields", [])}
    predictions = {k: f.get("normalized") for k, f in fields.items()}
    text = (bundle or {}).get("document", {}).get("text", "")
    supported = {
        k: bool(f.get("raw"))
        and any(
            e.get("polygon") and e.get("text_span") and text[slice(*e["text_span"])] == f["raw"]
            for e in f.get("evidence", [])
        )
        for k, f in fields.items()
    }
    specs = [FieldSpec(k, CONTRACT_FIELDS[k], k == "amount") for k in labels]
    score = score_fields("local", labels, predictions, specs, supported)
    counts = score.counts()
    counts["conflicting"] = sum("FIELD_CONFLICT" in fields.get(k, {}).get("reasons", []) for k in labels)
    counts["located_uncontested_correct"] = sum(
        outcome.status == "correct"
        and bool(outcome.supported)
        and "FIELD_CONFLICT" not in fields[outcome.path].get("reasons", [])
        for outcome in score.outcomes
    )
    return counts


def run(
    rows: list[dict[str, Any]],
    var: Path,
    *,
    annotations: dict[str, dict[str, str | None]] | None = None,
    recovery: bool = False,
) -> dict[str, Any]:
    approvals = active_approval("A2")
    if approvals is None or not rows or len(rows) > approvals.budget.get("max_documents", 0):
        raise PermissionError("inactive or insufficient internal evaluation approval")
    try:
        ctx = build_context(var, profile="cpu", dsn=f"sqlite:///{var / 'eval.db'}")
        try:
            return _run(rows, ctx, annotations or {}, recovery)
        finally:
            ctx.db.dispose()
    except Exception:
        raise RuntimeError("local evaluation failed; details suppressed for internal data") from None


def _run(
    rows: list[dict[str, Any]], ctx: AppContext, annotations: dict[str, dict[str, str | None]], recovery: bool
) -> dict[str, Any]:
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("internal-eval").api_key)
    scope = ids.authenticate(ids.create_api_key(admin, ids.create_principal(admin, "eval", {"operator"})))
    out: dict[str, Any] = {}
    for kind in TEMPLATE:
        docs = [r for r in rows if r["kind"] == kind]
        jobs: Counter[str] = Counter()
        errors: Counter[str] = Counter()
        states: dict[str, Counter[str]] = {}
        reasons: Counter[str] = Counter()
        edges: Counter[str] = Counter()
        tables = Counter[str]()
        pages = supported = fields = critical_accepted = 0
        annotated = Counter[str]()
        measured = 0
        diagnostics: dict[str, Counter[str]] = {}
        started = time.monotonic()
        for i, r in enumerate(docs):
            if active_approval("A2") is None or r.get("lineage") != "internal":
                raise PermissionError("internal evaluation stopped")
            path = Path(r["path"])
            if path.is_symlink():
                raise PermissionError("unexpected symbolic link")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != r["sha256"]:
                raise PermissionError("source changed")
            res = ctx.intake.submit(
                scope,
                f"doc{SUFFIX[r['media_type']]}",
                io.BytesIO(data),
                f"{kind}-{i}",
                {
                    "schema": {"template": TEMPLATE[kind]},
                    "engines": ["E09"],
                    "languages": "auto" if recovery else "chi_sim",
                    **({"scan_recovery": True, "dpi": 250, "repair": "auto"} if recovery else {}),
                    "native_text": "off",  # measures E09 OCR, not the PDF text layer
                },
            )
            _drive(ctx, scope, res.job_id, max_steps=5000, timeout_s=900)
            with ctx.db.tenant_session(scope) as s:
                job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
                rev = s.execute(
                    select(RevisionRow).where(RevisionRow.document_id == job.document_id)
                ).scalar()
                g = s.execute(
                    select(GraphRevisionRow).where(GraphRevisionRow.document_id == job.document_id)
                ).scalar()
                jobs[job.status] += 1
                if job.error_code:
                    errors[_code(job.error_code)] += 1
                bundle = rev.ir if rev else None
                graph = g.graph if g else None
            if kind == "contract" and r["sha256"] in annotations:
                annotated.update(annotated_counts(annotations[r["sha256"]], bundle))
                measured += 1
            if bundle is None:
                continue
            pages += len(bundle["document"]["pages"])
            for page in bundle["document"]["pages"]:
                kinds = {a["atom_id"]: a["kind"] for a in page["atoms"]}
                for a in page["atoms"]:
                    if a["kind"] == "table":
                        tables["tables"] += 1
                        tables["straddling_lines"] += int(a["attributes"].get("straddling_lines") or 0)
                    elif a["kind"] == "line" and kinds.get(a.get("parent_id") or "") == "cell":
                        tables["lines_in_cells"] += 1
            for f in bundle["fields"]:
                if kind == "contract" and f["name"] in CONTRACT_FIELDS:
                    diag = diagnostics.setdefault(f["name"], Counter())
                    diag.update(reading_diagnostics(f))
                fields += 1
                states.setdefault(f["schema_path"], Counter())[f["disposition"]] += 1
                supported += bool(f.get("evidence"))
                reasons.update(_code(x) for x in f.get("reasons") or [])
                if f.get("critical") and f["disposition"] == "accepted":
                    critical_accepted += 1
            if graph is not None:
                edges.update(e["kind"] for e in graph["edges"])
        out[kind] = {
            "template": TEMPLATE[kind],
            "documents": len(docs),
            "pages": pages,
            "seconds": round(time.monotonic() - started, 1),
            "jobs": dict(jobs),
            "job_error_codes": dict(errors),
            "fields": fields,
            "field_diagnostics": diagnostics,
            "human_reference": {"evaluator": EVALUATOR_VERSION, "documents": measured, "counts": annotated}
            if measured
            else None,
            "fields_with_evidence": supported,
            "critical_auto_accepted": critical_accepted,
            "field_states": {k: dict(v) for k, v in sorted(states.items())},
            "reason_codes": dict(reasons.most_common()),
            "tables": dict(tables),
            "graph_edges": dict(edges),
        }
    return out


def _read_saved(directory: Path, source: str) -> dict[str, Any] | None:
    """Read one untouched automatic export. Never infer a filename from a model response."""
    if not re.fullmatch("[a-f0-9]{64}", source):
        raise ValueError("invalid source")
    path = directory / f"{source}.json"
    if directory.is_symlink() or not directory.is_dir() or path.is_symlink():
        raise ValueError("invalid export location")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("invalid export size")

    def unique(rows: list[tuple[str, Any]]) -> dict[str, Any]:
        values = dict(rows)
        if len(values) != len(rows):
            raise ValueError("ambiguous export")
        return values

    result: dict[str, Any] = json.loads(path.read_bytes(), object_pairs_hook=unique)
    doc = result["document"]
    fields = result["fields"]
    if (
        doc["source_sha256"] != source
        or type(doc["revision"]) is not int
        or doc["revision"] != 1
        or doc.get("parent_revision") is not None
        or not isinstance(fields, list)
        or len({f["name"] for f in fields}) != len(fields)
        or any(
            f.get("review") is not None or (f.get("provenance") or {}).get("kind") == "human_review"
            for f in fields
        )
    ):
        raise ValueError("not an original automatic export")
    return result


def _rates(counts: Counter[str]) -> dict[str, Any]:
    n, p = counts["truth"], counts["predicted"]
    return {
        **counts,
        "strict_em": counts["strict_correct"] / n if n else None,
        "normalized_em": counts["correct"] / n if n else None,
        "coverage": (n - counts["missing"]) / n if n else None,
        "unsupported_rate": counts["unsupported"] / p if p else None,
    }


def _agreement(
    first: dict[str, dict[str, str | None]], second: dict[str, dict[str, str | None]] | None
) -> dict[str, Any]:
    if second is None:
        return {"status": "single_reference"}
    if not isinstance(second, dict) or first.keys() != second.keys():
        raise ValueError("annotation sources differ")
    counts: dict[str, Counter[str]] = {}
    disputed = 0
    for source, truth in first.items():
        other = second[source]
        annotated_counts(other, None)
        disputed += int(truth != other)
        for name in truth.keys() | other.keys():
            field = counts.setdefault(name, Counter())
            if name not in truth or name not in other:
                field["single"] += 1
            elif truth[name] != other[name]:
                field["disagree"] += 1
            else:
                field["agree"] += 1
    return {
        "status": "pending_adjudication" if disputed else "exact_agreement",
        "disputed_documents": disputed,
        "fields": counts,
        "independence_verified": False,
    }


def score_saved(
    labels: dict[str, dict[str, str | None]],
    current: Path,
    baseline: Path | None = None,
    *,
    second_labels: dict[str, dict[str, str | None]] | None = None,
    source_groups: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Development diagnostics only. Match both arms against the same human reference set."""
    grant = active_approval("A2")
    if not grant or not 0 < len(labels) <= min(MAX_PER_KIND, grant.budget.get("max_documents", 0)):
        raise PermissionError("inactive or insufficient approval")
    arms = {"current": current}
    if baseline is not None:
        if current.resolve() == baseline.resolve():
            raise ValueError("identical export directories")
        arms["baseline"] = baseline
    if source_groups is not None and (
        baseline is None
        or not isinstance(source_groups, dict)
        or source_groups.keys() != labels.keys()
        or any(
            not isinstance(g, str) or not 0 < len(g) <= 128 or g.strip() != g or not g.isprintable()
            for g in source_groups.values()
        )
    ):
        raise ValueError("invalid paired source groups")
    for truth in labels.values():
        annotated_counts(truth, None)
    agreement = _agreement(labels, second_labels)
    summary: dict[str, Any] = {
        "scope": "development",
        "evaluator": EVALUATOR_VERSION,
        "documents": len(labels),
        "ocr_calls": 0,
        "reference": agreement,
    }
    if agreement["status"] == "pending_adjudication":
        return {
            **summary,
            "status": "pending_adjudication",
            "arms": {},
            "paired": {},
            "paired_statistics": {"status": "not_run"},
        }
    pairs: dict[str, list[Pair]] = {k: [] for k in (*CONTRACT_FIELDS, "document_em")}
    totals = {arm: Counter[str]() for arm in arms}
    by_field: dict[str, dict[str, Counter[str]]] = {arm: {} for arm in arms}
    paired: dict[str, Counter[str]] = {}
    for source, truth in labels.items():
        complete = truth.keys() == CONTRACT_FIELDS.keys()
        results: dict[str, dict[str, bool]] = {}
        for arm, directory in arms.items():
            if active_approval("A2") is None:
                raise PermissionError("stopped")
            bundle = _read_saved(directory, source)
            counts = annotated_counts(truth, bundle)
            totals[arm].update(counts)
            totals[arm]["missing_exports"] += int(bundle is None)
            totals[arm]["fully_annotated"] += int(complete)
            results[arm] = {
                "document_em": complete
                and bundle is not None
                and not (counts["missing"] or counts["wrong"] or counts["inserted"])
            }
            totals[arm]["whole_correct"] += int(results[arm]["document_em"])
            for name, value in truth.items():
                item = annotated_counts({name: value}, bundle)
                # Role swaps require access to the full reference, so report those only at document level.
                item.pop("role_errors")
                by_field[arm].setdefault(name, Counter()).update(item)
                results[arm][name] = bool(item["correct"] or (item["absent"] and bundle is not None))
        if baseline is not None:
            if source_groups is not None:
                for key in pairs:
                    eligible = complete if key == "document_em" else truth.get(key) is not None
                    if eligible:
                        pairs[key].append(
                            Pair(
                                source,
                                source_groups[source],
                                float(results["baseline"][key]),
                                float(results["current"][key]),
                            )
                        )
            for name in truth:
                a, b = results["baseline"][name], results["current"][name]
                transition = {
                    (True, True): "both_right",
                    (False, False): "both_wrong",
                    (False, True): "gained",
                    (True, False): "lost",
                }[a, b]
                paired.setdefault(name, Counter())[transition] += 1
    report = {}
    for arm, counts in totals.items():
        n = counts["fully_annotated"]
        report[arm] = {
            "fields": {k: _rates(v) for k, v in by_field[arm].items()},
            "all": _rates(counts),
            "document_em": counts["whole_correct"] / n if n else None,
        }
    stats: dict[str, Any] = {"status": "not_run"}
    if source_groups is not None:
        stats = {
            "status": "computed",
            "a": "baseline",
            "b": "current",
            "metric": "normalized_em_present_fields_and_complete_documents",
            "metrics": holm({k: paired_bootstrap(v) for k, v in pairs.items()}),
        }
    return {
        **summary,
        "status": "scored",
        "paired_statistics": stats,
        "arms": report,
        "paired": paired,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--invoices", type=int, default=29)
    ap.add_argument("--contracts", type=int, default=10)
    ap.add_argument("--out", default=str(REPO / "var/internal" / f"evaluation-{time.time_ns()}.json"))
    ap.add_argument("--contract-labels", type=Path, help="Local human annotations indexed by source SHA-256")
    ap.add_argument(
        "--recovery", action="store_true", help="Run the normal 250 DPI CPU scan recovery profile"
    )
    ap.add_argument("--saved-dir", type=Path, help="Score automatic JSON exports without running OCR")
    ap.add_argument("--baseline-dir", type=Path, help="Paired automatic exports for the same sources")
    ap.add_argument(
        "--source-groups", type=Path, help="Local source SHA to group mapping for cluster bootstrap"
    )
    ap.add_argument(
        "--second-contract-labels", type=Path, help="Second reference. Differences suspend scoring."
    )
    args = ap.parse_args()
    if args.source_groups and not args.baseline_dir:
        ap.error("--source-groups requires --baseline-dir")
    if args.second_contract_labels and not args.saved_dir:
        ap.error("--second-contract-labels requires saved mode")
    if (args.baseline_dir and not args.saved_dir) or (
        args.saved_dir and (not args.contract_labels or args.recovery)
    ):
        ap.error("saved mode requires --saved-dir and --contract-labels and excludes --recovery")
    limit = {"invoice": args.invoices, "contract": args.contracts}
    if not any(limit.values()) or not all(0 <= n <= MAX_PER_KIND for n in limit.values()):
        print(f"--invoices/--contracts must select documents, each count 0..{MAX_PER_KIND}", file=sys.stderr)
        return 2
    if active_approval("A2") is None:
        print("A2 approval missing, expired or kill-switched", file=sys.stderr)
        return 2
    manifest = REPO / "var" / "internal" / "manifest.jsonl"
    rows = [json.loads(x) for x in manifest.read_text(encoding="utf-8").splitlines() if x.strip()]
    if args.saved_dir:
        try:
            labels = loads_strict(args.contract_labels.read_bytes())
            permitted = {r["sha256"] for r in rows if r["kind"] == "contract" and r["lineage"] == "internal"}
            if not isinstance(labels, dict) or not labels.keys() <= permitted:
                raise ValueError("invalid source set")
            second = None
            if args.second_contract_labels:
                if args.second_contract_labels.samefile(args.contract_labels):
                    raise ValueError("identical label file")
                second = loads_strict(args.second_contract_labels.read_bytes())
                if not isinstance(second, dict):
                    raise ValueError("invalid label file")
            groups = None
            if args.source_groups:
                groups = loads_strict(args.source_groups.read_bytes())
                if not isinstance(groups, dict):
                    raise ValueError("invalid group file")
            report_saved = score_saved(
                labels, args.saved_dir, args.baseline_dir, second_labels=second, source_groups=groups
            )
            output = Path(args.out)
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(report_saved, sort_keys=True, indent=2) + "\n")
        except Exception:
            print("saved scoring refused, check grant, annotations and untouched exports", file=sys.stderr)
            return 2
        print(json.dumps({"documents": len(labels), "ocr_calls": 0, "status": report_saved["status"]}))
        return 0 if report_saved["status"] == "scored" else 3
    picked: list[dict[str, Any]] = []
    for kind in TEMPLATE:
        picked += sorted((r for r in rows if r["kind"] == kind), key=lambda r: r["sha256"])[: limit[kind]]
    try:
        refs = loads_strict(args.contract_labels.read_bytes()) if args.contract_labels else {}
    except (OSError, ValueError):
        print("unreadable or invalid local reference", file=sys.stderr)
        return 2
    if (
        not isinstance(refs, dict)
        or not refs.keys() <= {r["sha256"] for r in picked if r["kind"] == "contract"}
        or (args.contract_labels and not refs)
    ):
        print("annotation set does not match the selected contracts", file=sys.stderr)
        return 2
    var = Path(tempfile.mkdtemp(prefix="internal-eval-", dir=REPO / "var"))
    try:
        kinds = run(picked, var, annotations=refs, recovery=args.recovery)
    finally:
        shutil.rmtree(var, ignore_errors=True)
    report = {
        "approval": "A2",
        "scope": "offline_real",
        "observed_at": datetime.now(UTC).isoformat(),
        "engine": "E09 (Tesseract, CPU), rules extractor only, no egress",
        "selection": f"first {limit} by sha256 per kind from the A2 manifest",
        "kinds": kinds,
        "scan_recovery": args.recovery,
        "limits": [
            "Only explicit manual labels enter human_reference. Other counts do not measure accuracy.",
            "report holds counts and codes only; no file names, paths, text or values",
        ],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(json.dumps({k: {"docs": v["documents"], "jobs": v["jobs"]} for k, v in kinds.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
