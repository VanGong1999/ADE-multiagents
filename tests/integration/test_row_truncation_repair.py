"""FR-15/FR-36.3 (offline_real, E09): page-level OCR drops the first glyph of 开票日期 although the ink
word around it is mostly covered. The uncovered end becomes a coverage gap, the whole row is re-read
as a single line, and the accepted line replaces the truncated one for selection only."""

from __future__ import annotations

import json
import shutil

import pytest
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.storage.models import RevisionRow
from omniocr.storage.repo import Repo

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed"),
]


def test_truncated_label_row_is_reread_and_replaces_the_page_line(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = generate_invoice(44000, rows=4)
    app.register(doc)
    res = app.submit(
        doc,
        "row",
        options={
            "schema": {"template": "vat_invoice"},
            "engines": ["E09"],
            "languages": "chi_sim",
            "native_text": "off",
        },
    )
    app.ctx.runner().run_until_idle(max_steps=2000)
    repair = _result(app, res.job_id, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        record = json.loads(
            app.ctx.store.read(Repo(s, app.a.scope), repair["record_artifact_id"], include_hidden=True)[1]
        )
    rows = {d["diagnosis_id"] for d in record["diagnoses"] if "ROW_TRUNCATED" in d["reason_codes"]}
    [attempt] = [a for a in record["attempts"] if a["diagnosis_id"] in rows and a["status"] == "accepted"]
    assert attempt["reason"] == "gap_covered"
    assert attempt["evidence_change"]["row_chars_after"] > attempt["evidence_change"]["row_chars_before"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        [row] = s.execute(select(RevisionRow).where(RevisionRow.job_id == res.job_id)).scalars().all()
    atoms = row.ir["document"]["pages"][0]["atoms"]
    dated = [a for a in atoms if a["kind"] == "line" and "日期" in a["text"]]
    assert [a["text"].startswith("开票日期") for a in dated] == [True], [a["text"] for a in dated]
    fields = {f["name"]: f for f in row.ir["fields"]}
    assert fields["issue_date"]["normalized"] == doc.ground_truth["fields"]["issue_date"]
    used = {cid for a in atoms for cid in a["candidate_ids"]}
    truncated = [
        c
        for c in row.ir["document"]["candidates"]
        if c["granularity"] == "line" and c["text"].startswith("票日期")
    ]
    assert truncated and all(c["candidate_id"] not in used for c in truncated)


def test_longer_reread_with_changed_date_is_retained_but_not_selected(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from omniocr.storage.models import CandidateRow

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    engine = app.ctx.providers["E09"]
    recognize = engine.recognize

    def altered_roi(page, timeout_s):  # type: ignore[no-untyped-def]
        result = recognize(page, timeout_s)
        if page.roi is None:
            return result
        observations = [
            replace(o, text=o.text.translate(str.maketrans("0123456789", "1234567890")))
            for o in result.observations
        ]
        return replace(result, observations=observations)

    monkeypatch.setattr(engine, "recognize", altered_roi)
    doc = generate_invoice(44000, rows=4)
    res = app.submit(
        doc,
        "row-conflict",
        options={
            "schema": {"template": "vat_invoice"},
            "engines": ["E09"],
            "languages": "chi_sim",
            "native_text": "off",
        },
    )
    app.ctx.runner().run_until_idle(max_steps=2000)
    repair = _result(app, res.job_id, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        record = json.loads(
            app.ctx.store.read(Repo(s, app.a.scope), repair["record_artifact_id"], include_hidden=True)[1]
        )
        attempts = [a for a in record["attempts"] if a["reason"] == "existing_row_value_changed"]
        assert attempts and all(a["status"] == "rejected" for a in attempts)
        candidates = {cid for a in attempts for cid in a["candidate_ids"]}
        saved = s.scalars(select(CandidateRow).where(CandidateRow.id.in_(candidates))).all()
        assert candidates and {c.id for c in saved} == candidates
        final = s.scalars(select(RevisionRow).where(RevisionRow.job_id == res.job_id)).one()
        selected = {
            cid for p in final.ir["document"]["pages"] for a in p["atoms"] for cid in a["candidate_ids"]
        }
        assert candidates.isdisjoint(selected)
