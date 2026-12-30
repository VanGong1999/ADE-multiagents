"""FR-23.2/FR-14: a ruled table on a synthetic PDF becomes table/cell atoms through the normal job path,
with text lines re-parented into their cells and the blank cell never reported as text."""

from __future__ import annotations

import shutil

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import ruled_table
from omniocr.storage.models import RevisionRow

pytestmark = pytest.mark.integration


def test_ruled_table_reaches_result_as_cell_grid(app) -> None:
    doc = ruled_table(5)
    app.register(doc)
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}", "Idempotency-Key": "tbl"}
        r = c.post("/api/v1/jobs", headers=h, files={"file": ("t.pdf", doc.pdf, "application/pdf")})
        assert r.status_code == 202, r.text
        app.ctx.runner().run_until_idle()
        res = c.get(f"/api/v1/jobs/{r.json()['job_id']}/result", headers=h)
    assert res.status_code == 200, res.text
    atoms = res.json()["document"]["pages"][0]["atoms"]
    tables = [a for a in atoms if a["kind"] == "table"]
    assert len(tables) == 1
    assert (tables[0]["attributes"]["rows"], tables[0]["attributes"]["cols"]) == (4, 3)
    cells = {(a["attributes"]["row"], a["attributes"]["col"]): a for a in atoms if a["kind"] == "cell"}
    assert len(cells) == 12
    assert cells[(0, 0)]["attributes"]["content"] == "text" and "Item" in cells[(0, 0)]["text"]
    blank = cells[(3, 2)]
    assert blank["text"] == "" and blank["attributes"]["content"] == "empty"
    by_id = {a["atom_id"]: a for a in atoms}
    header_line = next(a for a in atoms if a["kind"] == "line" and "Item" in a["text"])
    assert by_id[header_line["parent_id"]]["kind"] == "cell"


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_tesseract_table_is_reread_without_rules_and_split_into_cells(tmp_path, ubuntu_reader) -> None:  # type: ignore[no-untyped-def]
    """P4-F5 (offline_real, E09): row OCR across the rules leaves cells unread; one rules-erased ROI
    re-read is accepted because more cells hold localized text, the page-level lines inside the crop
    are superseded for selection (kept as candidates), and rows are split into cells by word boxes."""
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = ruled_table(5)
    res = app.submit(doc, "k", options={"engines": ["E09"], "native_text": "off"})
    app.ctx.runner().run_until_idle()
    repair = _result(app, res.job_id, "repair")
    assert repair["accepted"] == 1 and repair["exit_reason"] == "evidence_sufficient"
    assert repair["verification"]["coverage"]["0"]["status"] == "complete"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        [row] = s.execute(select(RevisionRow).where(RevisionRow.job_id == res.job_id)).scalars().all()
    page = row.ir["document"]["pages"][0]
    atoms = page["atoms"]
    cells = {(a["attributes"]["row"], a["attributes"]["col"]): a for a in atoms if a["kind"] == "cell"}
    by_id = {a["atom_id"]: a for a in atoms}
    in_cell = [a for a in atoms if a["kind"] == "line" and by_id[a["parent_id"]]["kind"] == "cell"]
    filled = {by_id[a["parent_id"]]["atom_id"] for a in in_cell}
    assert len(filled) == 11 and cells[(3, 2)]["attributes"]["content"] == "empty"
    squash = [ln["text"].replace(" ", "") for ln in doc.ground_truth["pages"][0]["lines"]]
    read = [a["text"].replace(" ", "") for a in atoms if a["kind"] == "line"]
    assert sorted(read) == sorted(squash), read
    used = {cid for a in atoms for cid in a["candidate_ids"]}
    superseded = [
        c
        for c in row.ir["document"]["candidates"]
        if c["granularity"] == "line"
        and c["text"] == ("Consulting services" if ubuntu_reader else "Consulting Services")
    ]
    assert superseded and all(c["candidate_id"] not in used for c in superseded)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
def test_invoice_table_reread_keeps_total_once_and_retains_excluded_candidates(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from omniocr.data_factory.invoice import generate_invoice
    from omniocr.storage.models import CandidateRow

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = generate_invoice(915, rows=5)
    result = app.submit(
        doc,
        "margin",
        options={
            # This regression needs Tesseract’s initial unread cells even when Paddle is installed.
            "engines": ["E09"],
            "native_text": "off",
            "dpi": 200,
            "languages": "auto",
            "schema": {"template": "vat_invoice"},
        },
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx), headers={"Authorization": f"Bearer {app.a.api_key}"}) as c:
        base = f"/api/v1/jobs/{result.job_id}"
        r = c.get(base + "/result")
        assert r.status_code == 200, r.text
        report = c.get(base + "/repairs?detail=summary").json()["machine"]
        table = next(d for d in report["diagnoses"] if d["kind"] == "table_unread")
        attempt = next(
            a
            for a in report["attempts"]
            if a["diagnosis_id"] == table["diagnosis_id"] and a["status"] == "accepted"
        )
        assert attempt["roi"][3] > table["region"][3]
        assert attempt["table_scope"]["inside_lines"] > 0
        document = r.json()["document"]
    lines = [a for a in document["pages"][0]["atoms"] if a["kind"] == "line"]
    titles = [a["text"] for a in lines if a["parent_id"].startswith("p0-tbl")]
    assert titles[0] == "序号" and titles[2] == "数量" and titles[3].startswith("金额")
    assert [a["text"][:2] for a in lines[-4:]] == ["合计", "合计", "税率", "价税"]
    for a in lines:
        start, end = a["text_span"]
        assert document["text"][start:end] == a["text"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        records = [
            r.data
            for r in s.scalars(select(CandidateRow).where(CandidateRow.job_id == result.job_id))
            if r.data.get("repair_attempt_id") == attempt["attempt_id"]
        ]
    assert len(records) == attempt["candidate_count"]
    rejected = [r for r in records if r["granularity"] == "line" and not r["repair_accepted"]]
    assert len(rejected) == attempt["table_scope"]["excluded_lines"]
    active = {cid for a in lines for cid in a["candidate_ids"]}
    assert not active.intersection(r["candidate_id"] for r in rejected)
    assert all(r["raw_artifact_id"] for r in rejected)
    assert not set(lines[-4]["candidate_ids"]).intersection(r["candidate_id"] for r in records)
