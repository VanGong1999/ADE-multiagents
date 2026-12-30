"""Paired local development evaluation. Only the PDF, never reference values, enters intake."""

from __future__ import annotations

import io
import json
import math
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.evaluation.stats import Pair, paired_bootstrap
from omniocr.extraction.long_tables import row_metrics
from omniocr.extraction.providers import RulesProvider
from omniocr.identity.service import IdentityService
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES

COLUMNS = ("name", "quantity", "unit_price", "amount")
CASES = [
    {},
    {"swap": True},
    {"duplicate": True},
    {"missing_rate": True},
    {"conflict": True},
    {"english": True},
    {"english": True, "swap": True, "duplicate": True},
    {"english": True, "conflict": True},
]
ROUTES = ("auto", "off", "off250")


def score(truth: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    fields = {f["name"]: f for f in result["fields"]}
    expected = truth["fields"]
    observed = {k: f["raw"] for k, f in fields.items()}
    missing = [k for k, v in expected.items() if v is not None and observed.get(k) != v]
    empty = [k for k, v in expected.items() if v is None]
    critical = ["subtotal", "tax_amount", "total"]
    if expected["tax_rate"]:
        critical.append("tax_rate")
    items = sorted({f["item"]["index"] for f in fields.values() if f.get("item")})
    rows = row_metrics(
        [tuple(observed.get(f"line_items[{i}].{k}") for k in COLUMNS) for i in items],
        [tuple(r[k] for k in COLUMNS) for r in truth["line_items"]],
    )
    doc = result["document"]
    atoms = {a["atom_id"]: a for p in doc["pages"] for a in p["atoms"]}
    citations = 0
    for f in fields.values():
        if f.get("raw") is None:
            continue
        if any(
            e["atom_id"] in atoms
            and e["page_index"] == atoms[e["atom_id"]]["page_index"]
            and e.get("text_span")
            and doc["text"][slice(*e["text_span"])] == f["raw"]
            for e in f["evidence"]
        ):
            citations += 1
    hold = [k for k, f in fields.items() if "RECEIPT_HOLD" in f["reasons"]]
    return dict(
        errors=missing,
        critical=len(critical),
        critical_correct=sum(k not in missing for k in critical),
        absent=len(empty),
        false_fills=sum(observed.get(k) is not None for k in empty),
        critical_exact=all(k not in missing for k in critical),
        rows=rows,
        cited=citations,
        raw_fields=sum(v is not None for v in observed.values()),
        holds=hold,
        conflict=truth["conflict"],
        conflict_held=truth["conflict"] and "total" in hold,
        unsafe_conflict=truth["conflict"] and fields["total"]["normalized"] is not None,
        critical_reviews=sum(f["critical"] and f["disposition"] != "accepted" for f in fields.values()),
        rate=observed.get("tax_rate"),
        expected_rate=expected["tax_rate"],
    )


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    times = sorted(r["ms"] for r in rows)
    done = [r for r in rows if "critical" in r]
    metrics = {
        k: sum(r[k] for r in done)
        for k in [
            "critical_correct",
            "critical",
            "absent",
            "false_fills",
            "critical_exact",
            "cited",
            "raw_fields",
            "unsafe_conflict",
            "conflict",
            "conflict_held",
            "critical_reviews",
        ]
    }
    for key in ["matched", "truth_rows", "predicted_rows", "duplicates", "order_errors"]:
        metrics[key] = sum(r["rows"][key] for r in done)
    return {
        **metrics,
        "attempts": len(times),
        "failed": len(rows) - len(done),
        "held_docs": sum(bool(r["holds"]) for r in done),
        "row_precision": metrics["matched"] / metrics["predicted_rows"]
        if metrics["predicted_rows"]
        else None,
        "row_recall": metrics["matched"] / metrics["truth_rows"] if metrics["truth_rows"] else None,
        "p50_ms": times[math.ceil(0.5 * len(times)) - 1],
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1],
    }


def main() -> int:
    records = []
    for i, params in enumerate(CASES):
        source = purchase_receipt(i, **params)
        for route in ROUTES:
            with tempfile.TemporaryDirectory() as tmp:
                ctx = build_context(Path(tmp) / "cpu", profile="cpu", dsn=f"sqlite:///{tmp}/state.db")
                ids = IdentityService(ctx.db)
                admin = ids.authenticate(ids.bootstrap("receipt").api_key)
                key = ids.create_api_key(admin, ids.create_principal(admin, "operator", {"operator"}))
                scope = ids.authenticate(key)
                with TestClient(create_app(ctx)) as client:
                    start = time.monotonic()
                    job = ctx.intake.submit(
                        scope,
                        "sample.pdf",
                        io.BytesIO(source.pdf),
                        "receipt",
                        {
                            "native_text": "auto" if route == "auto" else "off",
                            "languages": "eng" if params.get("english") else "chi_sim",
                            "schema": {"template": "purchase_receipt"},
                            "dpi": 250 if route == "off250" else 200,
                        },
                    )
                    ctx.runner().run_until_idle()
                    res = client.get(
                        f"/api/v1/jobs/{job.job_id}/result", headers={"Authorization": f"Bearer {key}"}
                    )
                    ms = round(1000 * (time.monotonic() - start))
                    metrics = (
                        score(source.ground_truth, res.json())
                        if res.status_code == 200
                        else {"error": res.status_code}
                    )
                    records.append(
                        dict(
                            seed=i,
                            source=source.sha256,
                            variant=params,
                            route=route,
                            languages="eng" if params.get("english") else "chi_sim",
                            ms=ms,
                            **metrics,
                        )
                    )
                ctx.db.dispose()
    results = {mode: summary([r for r in records if r["route"] == mode]) for mode in ROUTES}
    scans = {(r["source"], r["route"]): r for r in records if "critical_exact" in r}
    pairs = []
    for (source, mode), r in scans.items():
        if mode == "off" and (other := scans.get((source, "off250"))):
            # All generated layouts share a family. Do not turn variants into independent evidence.
            pairs.append(
                Pair(
                    source, "purchase-receipt-v1", float(r["critical_exact"]), float(other["critical_exact"])
                )
            )
    grouped = paired_bootstrap(pairs)
    if grouped["status"] == "insufficient_evidence":
        # A single template cannot estimate between-template variance.
        grouped.update(ci95=None, p_value=None)
    report = dict(
        schema_sha256=compile_schema(TEMPLATES["purchase_receipt"]).digest,
        extractor=RulesProvider.version,
        ocr=TesseractCliProvider().version(),
        paired_exact_200_to_250=grouped,
        scope="offline_real",
        split="synthetic-development",
        profile="cpu",
        dpi={route: 250 if route == "off250" else 200 for route in ROUTES},
        time="intake to result, cold document cache",
        external_calls=0,
        api_cost=0,
        energy=None,
        tokens=None,
        human_review_time=None,
        summary=results,
        records=records,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(s["failed"] or s["unsafe_conflict"] for s in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
