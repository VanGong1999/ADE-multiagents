"""Paired CPU evaluation of the automatic page language setting on synthetic scans."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import select

from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.domain.script import METHOD
from omniocr.identity.service import IdentityService
from omniocr.intake.sandbox import run_worker
from omniocr.storage.models import Job, RevisionRow, WorkItem

KEYS = ("merchant", "receipt_no", "address", "subtotal", "tax_rate", "tax_amount", "total")
CASES: tuple[dict[str, bool], ...] = (
    {},
    {"swap": True},
    {"duplicate": True},
    {"conflict": True},
    {"missing_rate": True},
    {"swap": True, "duplicate": True},
)


def source(folder: Path, data: bytes, fmt: str) -> bytes:
    if fmt == "pdf":
        return data
    path = folder / "original.pdf"
    path.write_bytes(data)
    image = folder / "page.png"
    run_worker(["render", str(path), "application/pdf", "0", "250", "25000000", str(image)])
    if fmt == "png":
        return image.read_bytes()
    buf = io.BytesIO()
    with Image.open(image) as im:
        im.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


def grade(ir: dict[str, Any], truth: dict[str, Any]) -> dict[str, Any]:
    by = {f["name"]: f for f in ir["fields"]}
    scores = {}
    for key in KEYS:
        f = by.get(key, {})
        value = truth["fields"][key]
        raw = f.get("raw")
        if value is None:
            scores[key] = "false_fill" if raw is not None or f.get("normalized") is not None else "absent"
            continue
        located = any(
            e.get("polygon") and e.get("text_span") and ir["document"]["text"][slice(*e["text_span"])] == raw
            for e in f.get("evidence", [])
        )
        scores[key] = (
            "missing" if raw is None else "wrong" if raw != value else "exact" if located else "unlocated"
        )
    total = by.get("total", {})
    return dict(
        fields=scores,
        classified=ir["template_route"]["label"] == "purchase_receipt",
        normalized_total=total.get("normalized") == truth["fields"]["total"],
        total_held=total.get("normalized") is None and "RECEIPT_HOLD" in total.get("reasons", []),
        total_accepted=total.get("disposition") == "accepted",
    )


def summary(rows: list[dict[str, Any]], mode: str) -> dict[str, int]:
    results = [r[mode] for r in rows]
    states = [g for r in results for g in r["fields"].values()]
    return dict(
        pages=len(rows),
        classified=sum(r["classified"] for r in results),
        expected=sum(r["expected"] for r in rows),
        exact=states.count("exact"),
        wrong=states.count("wrong"),
        missing=states.count("missing"),
        unlocated=states.count("unlocated"),
        false_fills=states.count("false_fill"),
        language_match=sum(r[mode]["language"] == r["script"] for r in rows),
        clean_totals=sum(r[mode]["normalized_total"] and not r["conflict"] for r in rows),
        clean=sum(not r["conflict"] for r in rows),
        conflict_held=sum(r[mode]["total_held"] and r["conflict"] for r in rows),
        conflicts=sum(r["conflict"] for r in rows),
        auto_accepted=sum(r["total_accepted"] for r in results),
    )


def run(series: str) -> dict[str, Any]:
    start = 5201 if series == "development" else 7601
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="omni-script-") as tmp:
        root = Path(tmp)
        for i in range(12):
            fmt = ("pdf", "png", "jpeg")[i // 4]
            lang = "eng" if i % 2 else "chi_sim"
            params = CASES[i // 2]
            doc = purchase_receipt(start + i, english=lang == "eng", **params)
            payload = source(root, doc.pdf, fmt)
            rows.append(
                dict(
                    script=lang,
                    format=fmt,
                    conflict=bool(params.get("conflict")),
                    expected=sum(v is not None for v in doc.ground_truth["fields"].values()),
                    source=hashlib.sha256(payload).hexdigest(),
                    payload=payload,
                    truth=doc.ground_truth,
                )
            )
        for mode in ("chi_sim", "auto"):
            local = root / mode
            ctx = build_context(local, profile="cpu", dsn=f"sqlite:///{local}/jobs.db")
            try:
                ids = IdentityService(ctx.db)
                admin = ids.authenticate(ids.bootstrap("local").api_key)
                scope = ids.authenticate(
                    ids.create_api_key(admin, ids.create_principal(admin, "operator", {"operator"}))
                )
                version = ctx.providers["E09"].version()
                jobs = []
                for i, r in enumerate(rows):
                    job = ctx.intake.submit(
                        scope,
                        "sample." + r["format"],
                        io.BytesIO(r["payload"]),
                        f"control-{i}",
                        {"dpi": 250, "native_text": "off", "languages": mode, "auto_template": True},
                        batch_key="paired-synthetic-50",
                    )
                    jobs.append(job.job_id)
                ctx.runner().run_until_idle()
                with ctx.db.tenant_session(scope) as s:
                    for job_id, r in zip(jobs, rows, strict=True):
                        saved = s.get(Job, job_id)
                        assert saved and saved.status in {"succeeded", "partial"}
                        ir = s.scalar(select(RevisionRow.ir).where(RevisionRow.job_id == job_id))
                        info = s.scalar(
                            select(WorkItem.result).where(
                                WorkItem.job_id == job_id, WorkItem.node_id == "recognize"
                            )
                        )
                        assert ir and info
                        route = info["routes"]["0"]
                        assert route["waves"] == [["E09"]]
                        report = route["analysis"].get("script")
                        if mode == "auto":
                            assert report and report["method"] == METHOD
                        r[mode] = grade(ir, r["truth"]) | dict(
                            status=saved.status,
                            language=report["language"] if report else "chi_sim",
                            analysis=report,
                        )
            finally:
                ctx.db.dispose()
    for r in rows:
        del r["payload"], r["truth"]
    return dict(
        series=series,
        scope="synthetic paired CPU scans, native text disabled, 250 DPI PDF render, 12 files per batch",
        version=version,
        method=METHOD,
        start=start,
        rows=rows,
        totals={k: summary(rows, k) for k in ("chi_sim", "auto")},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series", choices=("development", "confirmation"))
    print(json.dumps(run(parser.parse_args().series), indent=2))
