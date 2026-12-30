"""Paired synthetic page-loss study with local E09. Inject failures before OCR, never on the wire."""

from __future__ import annotations

import io
import json
import time
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from sqlalchemy import select

from omniocr.app_context import build_context
from omniocr.data_factory.synth import SynthDoc, generate
from omniocr.engines.base import EngineError, EngineErrorCode, PageInput
from omniocr.identity.service import IdentityService
from omniocr.observability.trace import build_trace
from omniocr.storage.models import Job, RevisionRow

OPTIONS = {
    "engines": ["E09"],
    "schema": {"template": "purchase_contract"},
    "languages": "auto",
    "dpi": 250,
    "native_text": "off",
    "repair": "off",
}
CASES = [
    (None, 0, 0),
    (None, 1, 0),
    (EngineErrorCode.UNAVAILABLE, 0, 1),
    (EngineErrorCode.UNAVAILABLE, 1, 1),
    (EngineErrorCode.TIMEOUT, 0, 1),
    (EngineErrorCode.TIMEOUT, 1, 1),
    (EngineErrorCode.MALFORMED, 0, 1),
    (EngineErrorCode.UNAVAILABLE, 0, 2),
]


def run(doc: SynthDoc, case: int, enabled: bool) -> dict[str, Any]:
    code, page_index, count = CASES[case]
    with TemporaryDirectory() as tmp:
        ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
        try:
            ids = IdentityService(ctx.db)
            admin = ids.authenticate(ids.bootstrap("study").api_key)
            scope = ids.authenticate(
                ids.create_api_key(admin, ids.create_principal(admin, "runner", {"operator"}))
            )
            engine = ctx.providers["E09"]
            assert engine.version() and not getattr(engine, "remote", False)
            original = engine.recognize
            attempts: Counter[int] = Counter()

            def recognize(page: PageInput, timeout_s: float) -> Any:
                attempts[page.page_index] += 1
                if code and page.page_index == page_index and attempts[page_index] <= count:
                    raise EngineError(code, "simulated")
                return original(page, timeout_s)

            runner = ctx.runner()
            control = (
                nullcontext() if enabled else patch.object(runner, "_recognize_successor", return_value=None)
            )
            start = time.monotonic()
            with patch.object(engine, "recognize", side_effect=recognize), control:
                submitted = ctx.intake.submit(
                    scope, "sample.pdf", io.BytesIO(doc.pdf), "paired-study", OPTIONS
                )
                for _ in range(150):
                    runner.run_until_idle()
                    with ctx.db.tenant_session(scope) as session:
                        job = session.get(Job, submitted.job_id)
                        assert job
                        if job.status in {"queued", "running"}:
                            time.sleep(0.04)
                            continue
                        elapsed = time.monotonic() - start
                        trace = build_trace(session, job, "summary")
                        rev = session.scalar(select(RevisionRow).where(RevisionRow.job_id == job.id))
                        fields = {f["name"]: f for f in rev.ir["fields"]} if rev else {}
                        outcomes = [p for n in trace["nodes"] for p in n["page_outcomes"]]
                        scores = {}
                        for name in ("contract_no", "amount"):
                            field = fields.get(name, {})
                            value = field.get("normalized")
                            ev = field.get("evidence", [])
                            if "FIELD_CONFLICT" in field.get("reasons", []):
                                scores[name] = "conflict"
                            elif not value:
                                scores[name] = "missing"
                            elif value != doc.ground_truth["fields"][name].replace(",", ""):
                                scores[name] = "wrong"
                            elif not ev or not all(
                                e["polygon"] and e["page_index"] == 0 and e["source_sha256"] == doc.sha256
                                for e in ev
                            ):
                                scores[name] = "unlocated"
                            else:
                                scores[name] = "correct_located"
                        return dict(
                            version=engine.version(),
                            source=doc.sha256,
                            received_pages=sorted(
                                p["page_index"] for p in outcomes if p.get("received") is True
                            ),
                            status=job.status,
                            received=sum(p.get("received") is True for p in outcomes),
                            fields=scores,
                            attempts=[attempts[0], attempts[1]],
                            budget=trace["budget"],
                            elapsed_s=round(elapsed, 3),
                        )
                raise RuntimeError("job did not settle")
        finally:
            ctx.db.dispose()


def main() -> None:
    pairs = []
    modes = ["control", "scoped_retry"]
    for i, (code, page, count) in enumerate(CASES):
        doc = generate(48000 + i, pages=2)
        pair: dict[str, Any] = dict(
            seed=48000 + i,
            sha256=doc.sha256,
            fault=code.value if code else None,
            page_index=page if code else None,
            fail_first=count,
        )
        for mode in modes[:: (-1 if i % 2 else 1)]:
            pair[mode] = run(doc, i, mode == "scoped_retry")
        pairs.append(pair)
    summary = {}
    for mode in modes:
        rows = [p[mode] for p in pairs]
        summary[mode] = dict(
            documents=len(rows),
            pages=2 * len(rows),
            received=sum(r["received"] for r in rows),
            expected_fields=2 * len(rows),
            fields=dict(Counter(s for r in rows for s in r["fields"].values())),
            attempts=sum(sum(r["attempts"]) for r in rows),
            status=dict(Counter(r["status"] for r in rows)),
            p95_s=max(r["elapsed_s"] for r in rows),
        )
    print(
        json.dumps(
            dict(
                scope="synthetic development; CPU OCR, simulated provider faults; nearest-rank latency",
                options=OPTIONS,
                summary=summary,
                pairs=pairs,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
