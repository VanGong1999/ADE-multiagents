"""Phase-4 exit evaluation: rules extraction (E01) and relations (E07 graph) on synthetic invoices.

Runs the normal pipeline offline in its own var directory. Two OCR scopes are reported separately and
never pooled: ``fixture`` (the synthetic fixture engine replays the generator's text layout - this
isolates extraction and relations from OCR) and ``tesseract`` (offline real OCR with E09 on the rendered
synthetic PDFs). No network, no model calls. The report holds counts and metrics only, no document text.

E02 (DeepSeek chat) was measured live under approval A4 (docs/audit/evidence/live/deepseek-extract-eval
.json); E03-E06 need an authorized VLM route and are NOT_RUN; E08 (human review) needs reviewers and a
blind-review protocol and is NOT_RUN - the FR-38.5 decision path is verified by tests, not measured.

    python tools/phase4_eval.py [--docs 8] [--scopes fixture,tesseract] [--out PATH]
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from sqlalchemy import select  # noqa: E402

from omniocr.app_context import build_context  # noqa: E402
from omniocr.data_factory.invoice import generate_invoice  # noqa: E402
from omniocr.extraction.long_tables import row_metrics  # noqa: E402
from omniocr.identity.service import IdentityService  # noqa: E402
from omniocr.storage.models import GraphRevisionRow, Job, RevisionRow  # noqa: E402

SCALARS = ("invoice_code", "invoice_no", "issue_date", "buyer_name", "seller_name", "tax_rate", "total")
NUMERIC = {"total", "amount_ex_tax", "tax_amount"}
KV_LABELS = {
    "发票代码": "invoice_code",
    "发票号码": "invoice_no",
    "购买方名称": "buyer_name",
    "销售方名称": "seller_name",
}
CRITICAL = ("invoice_code", "invoice_no", "total")
MAX_DOCS = 20


def _same(name: str, got: Any, want: str) -> bool:
    if got is None:
        return False
    if name in NUMERIC:
        try:
            return Decimal(str(got).replace(",", "")) == Decimal(want.replace(",", ""))
        except InvalidOperation:
            return False
    return str(got) == want


def _graph_scores(graph: dict[str, Any], truth: dict[str, Any], acc: dict[str, Any]) -> None:
    nodes = {n["node_id"]: n for n in graph["nodes"]}
    kv: dict[str, str] = {}
    for e in graph["edges"]:
        if e["kind"] == "key_value":
            label = (nodes[e["src"]].get("label") or "").rstrip("：: ")
            kv.setdefault(label, nodes[e["dst"]].get("label") or "")
    for label, field in KV_LABELS.items():
        slot = acc["kv"]
        slot["expected"] += 1
        got = kv.get(label)
        slot["correct" if got == truth["fields"][field] else "missing" if got is None else "wrong"] += 1
    want = {
        (truth["tables"][t["continuation_of"]]["page_index"], t["page_index"])
        for t in truth["tables"]
        if t["continuation_of"] is not None
    }
    got_pairs = set()
    for e in graph["edges"]:
        if e["kind"] == "continues":
            src, dst = nodes[e["src"]].get("page_index"), nodes[e["dst"]].get("page_index")
            got_pairs.add((src, dst))
    c = acc["continuation"]
    c["tp"] += len(want & got_pairs)
    c["fp"] += len(got_pairs - want)
    c["fn"] += len(want - got_pairs)


def _prf(c: dict[str, int]) -> dict[str, float | None]:
    p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else None
    r = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else None
    f = 2 * p * r / (p + r) if p and r else (0.0 if p is not None and r is not None else None)
    return {"precision": p, "recall": r, "f1": f}


def run_scope(scope_name: str, docs: list[Any], var: Path) -> dict[str, Any]:
    profile = "mock" if scope_name == "fixture" else "cpu"
    engines = ["FIXTURE"] if scope_name == "fixture" else ["E09"]
    ctx = build_context(var / scope_name, profile=profile)
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap(f"p4-eval-{scope_name}").api_key)
    scope = ids.authenticate(ids.create_api_key(admin, ids.create_principal(admin, "eval", {"operator"})))
    fields: dict[str, dict[str, int]] = {n: {"correct": 0, "wrong": 0, "missing": 0} for n in SCALARS}
    acc: dict[str, Any] = {
        "kv": {"expected": 0, "correct": 0, "wrong": 0, "missing": 0},
        "continuation": {"tp": 0, "fp": 0, "fn": 0},
    }
    rows = {"truth_rows": 0, "matched": 0, "missing": 0, "duplicates": 0, "inserted": 0, "order_errors": 0}
    tables = {"tables": 0, "lines_in_cells": 0, "straddling_lines": 0}
    states: dict[str, int] = {}
    critical_auto_accepted = 0
    jobs: dict[str, int] = {}
    for i, d in enumerate(docs):
        (ctx.fixture_dir / f"{d.sha256}.json").write_text(json.dumps(d.ground_truth, ensure_ascii=False))
        res = ctx.intake.submit(
            scope,
            "invoice.pdf",
            io.BytesIO(d.pdf),
            f"{scope_name}-{i}",
            # the scope measures OCR: the synthetic PDFs carry a text layer the pipeline would otherwise read
            {
                "schema": {"template": "vat_invoice"},
                "engines": engines,
                "languages": "chi_sim",
                "native_text": "off",
            },
        )
        ctx.runner().run_until_idle(max_steps=2000)
        with ctx.db.tenant_session(scope) as s:
            job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
            jobs[job.status] = jobs.get(job.status, 0) + 1
            rev = s.execute(select(RevisionRow).where(RevisionRow.document_id == job.document_id)).scalar()
            g = s.execute(
                select(GraphRevisionRow).where(GraphRevisionRow.document_id == job.document_id)
            ).scalar()
            bundle = rev.ir if rev else None
            graph = g.graph if g else None
        truth = d.ground_truth
        if bundle is None:
            for n in SCALARS:
                fields[n]["missing"] += 1
            rows["truth_rows"] += len(truth["line_items"])
            rows["missing"] += len(truth["line_items"])
            continue
        for page in bundle["document"]["pages"]:
            kinds = {a["atom_id"]: a["kind"] for a in page["atoms"]}
            for a in page["atoms"]:
                if a["kind"] == "table":
                    tables["tables"] += 1
                    tables["straddling_lines"] += int(a["attributes"].get("straddling_lines") or 0)
                elif a["kind"] == "line" and kinds.get(a.get("parent_id") or "") == "cell":
                    tables["lines_in_cells"] += 1
        by = {f["name"]: f for f in bundle["fields"]}
        for n in SCALARS:
            f = by.get(n)
            got = f.get("normalized") if f else None
            fields[n][
                "missing" if got is None else "correct" if _same(n, got, truth["fields"][n]) else "wrong"
            ] += 1
            if f:
                states[f["disposition"]] = states.get(f["disposition"], 0) + 1
                if n in CRITICAL and f["disposition"] == "accepted":
                    critical_auto_accepted += 1
        items: dict[int, dict[str, Any]] = {}
        for f in bundle["fields"]:
            if f.get("schema_path") in ("line_items[].name", "line_items[].amount") and f.get("item"):
                it = items.setdefault(f["item"]["index"], {})
                it[f["schema_path"].rsplit(".", 1)[1]] = f.get("normalized")
        predicted = [(it.get("name"), _num(it.get("amount"))) for _, it in sorted(items.items())]
        expected = [(t["name"], _num(t["amount"])) for t in truth["line_items"]]
        m = row_metrics(predicted, expected)
        rows["truth_rows"] += len(expected)
        for k in ("matched", "missing", "duplicates", "inserted", "order_errors"):
            rows[k] += int(m[k])
        if graph is not None:
            _graph_scores(graph, truth, acc)
    ctx.db.dispose()
    n_fields = sum(sum(v.values()) for v in fields.values())
    correct = sum(v["correct"] for v in fields.values())
    wrong = sum(v["wrong"] for v in fields.values())
    return {
        "profile": profile,
        "engines": engines,
        "jobs": jobs,
        "scalar_fields": {
            "per_field": fields,
            "expected": n_fields,
            "exact_match": correct / n_fields if n_fields else None,
            "wrong_published": wrong,
        },
        "line_items": rows
        | {
            "row_recall": rows["matched"] / rows["truth_rows"] if rows["truth_rows"] else None,
        },
        "relations": {
            "kv": acc["kv"]
            | {
                "exact_match": acc["kv"]["correct"] / acc["kv"]["expected"] if acc["kv"]["expected"] else None
            },
            "continuation": acc["continuation"] | _prf(acc["continuation"]),
        },
        "tables": tables,
        "field_states": states,
        "critical_auto_accepted": critical_auto_accepted,
    }


def _num(v: Any) -> str | None:
    if v is None:
        return None
    try:
        return format(Decimal(str(v).replace(",", "")), "f")
    except InvalidOperation:
        return str(v)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=44000)
    ap.add_argument("--scopes", default="fixture,tesseract")
    ap.add_argument("--out", default=str(REPO / "docs/audit/evidence/phase-4/extraction-eval.json"))
    args = ap.parse_args()
    if not 1 <= args.docs <= MAX_DOCS:
        print(f"--docs must be 1..{MAX_DOCS}", file=sys.stderr)
        return 2
    names = args.scopes.split(",")
    if len(set(names)) != len(names) or not set(names) <= {"fixture", "tesseract"}:
        ap.error("--scopes must list distinct fixture or tesseract scopes")
    docs = [generate_invoice(args.seed + i, rows=4 if i % 2 == 0 else 40) for i in range(args.docs)]
    var = Path(tempfile.mkdtemp(prefix="p4-eval-", dir=REPO / "var"))
    try:
        scopes = {s: run_scope(s, docs, var) for s in names}
    finally:
        shutil.rmtree(var, ignore_errors=True)
    report = {
        "observed_at": datetime.now(UTC).isoformat(),
        "inputs": {
            "synthetic_invoices": len(docs),
            "seeds": [args.seed, args.seed + args.docs - 1],
            "rows_per_doc": "4 (single page) / 40 (continued table) alternating",
            "multi_page_docs": sum(1 for d in docs if len(d.ground_truth["pages"]) > 1),
        },
        "experiments": {
            "E01": {"status": "RUN", "method": "rules over pipeline IR", "scopes": scopes},
            "E02": {"status": "NOT_RUN", "reason": "offline evaluator does not call an external model"},
            "E03-E06": {"status": "NOT_RUN", "reason": "no authorized VLM / ROI vision route"},
            "E07": {"status": "RUN", "note": "relations metrics are reported inside each E01 scope"},
            "E08": {
                "status": "NOT_RUN",
                "reason": "needs human reviewers and a blind-review protocol; reported apart from E01-E07",
            },
        },
        "limits": [
            "synthetic data only; metrics are not production accuracy and do not unlock auto-accept",
            "fixture scope replays generator text, so it measures extraction/relations, not OCR",
            "Line-item recall is reported against all truth rows, including missing results.",
        ],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({k: v["scalar_fields"]["exact_match"] for k, v in scopes.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
