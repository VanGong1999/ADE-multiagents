"""Synthetic contract fixtures only. No online transport is used."""

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.synth import generate
from omniocr.engines.base import EngineError, PageInput
from omniocr.engines.contract import check_result, routing_capabilities
from omniocr.engines.mineru import MinerUProvider, parse_pipeline
from omniocr.intake.sandbox import run_worker
from omniocr.observability.replay import deterministic_replay

pytestmark = pytest.mark.integration

GRID = '<table><tr><td rowspan="2">名称</td><td>金额</td></tr><tr><td>1.23</td></tr></table>'


def response(html=GRID, version="2.6.4", page_size=None):
    text = {
        "type": "text",
        "lines": [{"bbox": [20, 10, 80, 20], "spans": [{"type": "text", "content": "示例"}]}],
    }
    table = {
        "type": "table",
        "bbox": [30, 34, 200, 52],
        "blocks": [{"type": "table_body", "lines": [{"spans": [{"type": "table", "html": html}]}]}],
    }
    page = {
        "page_idx": 0,
        "page_size": page_size or [595, 842],
        "preproc_blocks": [text, table],
        "discarded_blocks": [],
    }
    mid = {"_backend": "pipeline", "_version_name": "2.6.4", "pdf_info": [page]}
    return json.dumps(
        {"backend": "pipeline", "version": version, "results": {"sample": {"middle_json": json.dumps(mid)}}}
    ).encode()


def pin(tmp_path: Path):
    img = tmp_path / "img.png"
    Image.new("RGB", (595, 842), "white").save(img)
    return PageInput(img, 595, 842, 72, 0, "a" * 64, "chi_sim")


@pytest.mark.parametrize(
    "raw",
    [
        response('<table><tr><td onclick="x">1</td></tr></table>'),
        response('<table><tr><td rowspan="9000">x</td></tr></table>'),
        response("<table><tr></table>"),
        response(version="other"),
        response(page_size=[600, 841]),
        b"{}",
    ],
)
def test_drift_and_unsound_structure_rejected(tmp_path, raw):
    with pytest.raises(EngineError):
        parse_pipeline(raw, pin(tmp_path))


def test_transport_bound_to_input_bytes_and_live_switch(tmp_path, monkeypatch):
    p = pin(tmp_path)
    calls = []

    def submit(data, t):
        assert data.startswith(b"%PDF") and t <= 90
        calls.append(t)
        return response()

    allowed = {p.source_sha256: hashlib.sha256(p.image_path.read_bytes()).hexdigest()}
    provider = MinerUProvider(submit, allowed, lambda: True)
    result = provider.recognize(p, 120)
    assert result.scope == "mock"
    check_result(result, p, provider.capabilities())
    caps = routing_capabilities(provider.capabilities())
    assert "table" in caps and "cell_boxes" not in caps
    assert result.observations[-3].cell_position == (0, 0, 2, 1)
    assert all(not o.native_scores and not o.polygon for o in result.observations[-3:])
    monkeypatch.setattr("omniocr.engines.mineru.active_approval", lambda _: None)
    with pytest.raises(EngineError):
        MinerUProvider(submit, allowed, lambda: True, live=True).recognize(p, 120)
    p.image_path.write_bytes(b"bad")
    with pytest.raises(EngineError):
        provider.recognize(p, 120)
    assert calls == [90]


def test_routing_from_visible_tables_and_typed_cell_handoff(tmp_path):
    doc = generate_invoice(134, rows=2)
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(doc.pdf)
    png = tmp_path / "page.png"
    run_worker(["render", str(pdf), "application/pdf", "0", "200", "25000000", str(png)])
    digest = hashlib.sha256(png.read_bytes()).hexdigest()
    provider = MinerUProvider(lambda *_: response(), {doc.sha256: digest}, lambda: True)
    ctx = build_context(tmp_path / "state", mineru=provider)
    app = _make_app(ctx)
    job = app.submit(doc, "grid", options={"engines": ["E09", "E01"], "native_text": "off", "repair": "off"})
    ctx.runner().run_until_idle()
    result = _result(app, job.job_id, "recognize")
    route = result["routes"]["0"]
    assert route["analysis"]["strategy"] == "table" and route["analysis"]["stats"]["grid_count"] == 1
    assert route["selected"] == ["E01"] and route["waves"] == [["E01"]]
    assert len(result["engines"]["0"]["E01"]["table_cells"]) == 3
    with TestClient(create_app(ctx)) as client:
        data = client.get(
            f"/api/v1/jobs/{job.job_id}/result", headers={"Authorization": f"Bearer {app.a.api_key}"}
        ).json()
        cells = [
            a for a in data["document"]["pages"][0]["atoms"] if a["kind"] == "cell" and a["candidate_ids"]
        ]
        assert len(cells) == 3 and cells[0]["attributes"]["row_span"] == 2
        assert all(a["polygon"] is None and a["localization"] == "unavailable" for a in cells)
    ordinary = generate(661, pages=1)
    other = app.submit(
        ordinary, "other", options={"engines": ["E09", "E01"], "native_text": "off", "repair": "off"}
    )
    ctx.runner().run_until_idle()
    route = _result(app, other.job_id, "recognize")["routes"]["0"]
    assert route["analysis"]["stats"]["grid_count"] == 0 and route["selected"] == ["E09"]

    assert deterministic_replay(app.ctx, app.a.scope, job.job_id, tmp_path / "replay").equal
    # The same table at a different DPI is outside the approved render pair.
    restricted = app.submit(
        doc,
        "restricted",
        options={"engines": ["E09", "E01"], "dpi": 300, "native_text": "off", "repair": "off"},
    )
    ctx.runner().run_until_idle()
    decision = _result(app, restricted.job_id, "recognize")["routes"]["0"]
    assert decision["selected"] == ["E09"]
    assert {"engine": "E01", "reason": "outside_input_scope"} in decision["rejected"]
    assert deterministic_replay(app.ctx, app.a.scope, restricted.job_id, tmp_path / "limited").equal


@pytest.mark.parametrize("original", ["empty", "conflict", "unread"])
def test_matching_grid_retains_unresolved_readings(original):
    from omniocr.domain.ir import Atom, Candidate, DocumentRevision, PageIR
    from omniocr.grounding.tables import attach_provider_tables

    bbox = [(0, 0), (50, 0), (50, 20), (0, 20)]
    table = Atom(
        atom_id="table",
        kind="table",
        parent_id=None,
        page_index=0,
        reading_order=0,
        granularity="block",
        polygon=bbox,
        localization="native",
    )
    cell = Atom(
        atom_id="cell",
        kind="cell",
        parent_id="table",
        page_index=0,
        reading_order=0,
        granularity="cell",
        attributes=dict(row=0, col=0, row_span=1, col_span=1, content=original),
    )
    page = PageIR(
        page_index=0,
        width_px=100,
        height_px=100,
        render_dpi=72,
        render_artifact_id=None,
        render_sha256=None,
        outcome="ok",
        atoms=[table, cell],
    )
    block = Candidate(
        candidate_id="p",
        engine_id="E01",
        engine_version="2.6.4",
        attempt_id="a",
        page_index=0,
        granularity="block",
        text="",
        polygon=bbox,
        localization="native",
    )
    alt = block.model_copy(
        update=dict(
            candidate_id="v", granularity="cell", text="130", polygon=None, localization="unavailable"
        )
    )
    rev = DocumentRevision(
        document_id="d",
        revision=1,
        source_sha256="a" * 64,
        text_stream_id="s",
        text="",
        pages=[page],
        candidates=[block, alt],
    )
    recog = {"engines": {"0": {"E01": {"status": "ok", "table_cells": [["p", "v", 0, 0, 1, 1]]}}}}
    merged = attach_provider_tables(rev, recog, [], False).atom_index()["cell"]
    assert merged.candidate_ids == ["v"]
    assert merged.text == ("130" if original == "unread" else "")
    assert merged.attributes["content"] == ("text" if original == "unread" else "conflict")
    assert not cell.candidate_ids and cell.attributes["content"] == original

    # Only replace the source stream when the provider cells have a usable home.
    stream = table.model_copy(
        update=dict(
            atom_id="stream",
            kind="block",
            text="130",
            attributes={"table_stream": True},
            candidate_ids=["p"],
            text_span=(0, 3),
        )
    )
    inputs = rev.model_copy(
        update=dict(
            text="130",
            candidates=[block.model_copy(update={"text": "130"}), alt],
            pages=[page.model_copy(update={"atoms": [table, cell, stream]})],
        )
    )
    attached = attach_provider_tables(inputs, recog, [], False)
    assert ("stream" in attached.atom_index()) == (original != "unread")
    mismatch = {"engines": {"0": {"E01": {"status": "ok", "table_cells": [["p", "v", 0, 0, 1, 2]]}}}}
    disputed = attach_provider_tables(inputs, mismatch, [], False)
    assert disputed.atom_index()["stream"].text == "130"
    assert disputed.atom_index()["table"].attributes["grid_agreement"] is False
