"""P4-F8: 全电发票 party boxes name both parties with a bare 名称; only the vertical section label
(购买方信息 / 销售方信息, one upright glyph per row) says whose it is.

Mock: the fixture engine reads the labels as tall lines and grounding scopes each 名称 by the nearest
vertical cue to its left; without the cues the roles stay ambiguous. Offline real (E09): tesseract
shreds each label into one-glyph lines; repair diagnoses the column, the worker restacks the glyphs
into one line (exact per-glyph back-mapping), the read is accepted only with the worker's glyph count,
and the shredded fragments are marked superseded."""

from __future__ import annotations

import copy
import json
import shutil
from typing import Any

import numpy as np
import pypdfium2 as pdfium
import pytest
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.cv.vertical import restack
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.synth import SynthDoc
from omniocr.extraction.context import Unit
from omniocr.extraction.grounding import Labels
from omniocr.extraction.providers import _after_label
from omniocr.grounding.vertical import map_back
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES
from omniocr.storage.models import RevisionRow
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration
E09 = {
    "schema": {"template": "vat_invoice"},
    "engines": ["E09"],
    "languages": "chi_sim",
    "native_text": "off",
}
needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")


def _run(tmp_path: Any, doc: SynthDoc, options: dict[str, Any]) -> tuple[Any, Any, Any]:
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    app.register(doc)
    res = app.submit(doc, "vsec", options=options)
    app.ctx.runner().run_until_idle(max_steps=2000)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        [row] = s.execute(select(RevisionRow).where(RevisionRow.job_id == res.job_id)).scalars().all()
    return app, res, row


def _box(a: dict[str, Any]) -> tuple[float, float, float, float]:
    xs, ys = [p[0] for p in a["polygon"]], [p[1] for p in a["polygon"]]
    return min(xs), min(ys), max(xs), max(ys)


def _evidence_x(row: Any, name: str) -> float:
    atoms = {a["atom_id"]: a for a in row.ir["document"]["pages"][0]["atoms"]}
    f = {x["name"]: x for x in row.ir["fields"]}[name]
    [ev] = f["evidence"]
    return _box(atoms[ev["atom_id"]])[0]


def test_vertical_cue_scopes_shared_name_label_mock(tmp_path) -> None:  # type: ignore[no-untyped-def]
    doc = generate_invoice(5, rows=3, vertical_sections=True)
    _, _, row = _run(tmp_path, doc, {"schema": {"template": "vat_invoice"}, "engines": ["FIXTURE"]})
    fields = {f["name"]: f for f in row.ir["fields"]}
    for name in ("buyer_name", "seller_name"):
        assert fields[name]["raw"] == doc.ground_truth["fields"][name], fields[name]
        assert fields[name]["disposition"] != "accepted"
    cues = {
        a["text"]: _box(a)
        for a in row.ir["document"]["pages"][0]["atoms"]
        if a["kind"] == "line" and a["text"] in ("购买方信息", "销售方信息")
    }
    assert cues["购买方信息"][2] < _evidence_x(row, "buyer_name") < cues["销售方信息"][0]
    assert cues["销售方信息"][2] < _evidence_x(row, "seller_name")


def test_without_the_vertical_cues_the_roles_stay_ambiguous(tmp_path) -> None:  # type: ignore[no-untyped-def]
    doc = generate_invoice(5, rows=3, vertical_sections=True)
    gt = copy.deepcopy(doc.ground_truth)
    for page in gt["pages"]:
        page["lines"] = [ln for ln in page["lines"] if ln.get("writing_mode") != "vertical"]
    _, _, row = _run(
        tmp_path,
        SynthDoc(doc.pdf, gt),
        {"schema": {"template": "vat_invoice"}, "engines": ["FIXTURE"], "native_text": "off"},
    )
    fields = {f["name"]: f for f in row.ir["fields"]}
    for name in ("buyer_name", "seller_name"):
        assert fields[name]["raw"] is None, fields[name]
        assert any(r.startswith("ROLE_AMBIGUOUS") for r in fields[name]["reasons"]), fields[name]


@needs_tesseract
def test_e09_shredded_labels_are_restacked_and_scope_the_parties(tmp_path) -> None:  # type: ignore[no-untyped-def]
    doc = generate_invoice(5, rows=3, vertical_sections=True)
    app, res, row = _run(tmp_path, doc, E09)
    repair = _result(app, res.job_id, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        record = json.loads(
            app.ctx.store.read(Repo(s, app.a.scope), repair["record_artifact_id"], include_hidden=True)[1]
        )
    stacks = [d for d in record["diagnoses"] if d["kind"] == "vertical_stack"]
    assert len(stacks) == 2 and all(d["evidence"]["cell"] for d in stacks)
    reads = [a for a in record["attempts"] if a["diagnosis_id"] in {d["diagnosis_id"] for d in stacks}]
    assert [(a["status"], a["reason"], a["params"]["variant"]) for a in reads] == [
        ("accepted", "column_read", "VSTACK")
    ] * 2
    assert all(a["evidence_change"]["chars"] == [a["evidence_change"]["glyphs"]] for a in reads)

    page = row.ir["document"]["pages"][0]
    scale = page["width_px"] / doc.ground_truth["pages"][0]["width_pt"]
    gray, _ = _page(doc, round(scale * 72))
    assert gray.shape[1] == page["width_px"]
    gt_cues = {
        ln["text"]: [v * scale for v in ln["bbox_pt"]]
        for ln in doc.ground_truth["pages"][0]["lines"]
        if ln.get("writing_mode") == "vertical"
    }
    lines = [a for a in page["atoms"] if a["kind"] == "line" and a["polygon"]]
    for text, gt_box in gt_cues.items():
        [cue] = [a for a in lines if a["text"] == text]
        box = _box(cue)
        # The PDF font box includes side bearings and descent. Compare with the rendered ink
        # of the corresponding ground-truth label, independently of the repair slot map.
        left, top = int(gt_box[0]) - 2, int(gt_box[1]) - 2
        region = gray[top : int(gt_box[3]) + 3, left : int(gt_box[2]) + 3]
        ys, xs = np.where(region < 200)
        ink_box = (left + xs.min(), top + ys.min(), left + xs.max() + 1, top + ys.max() + 1)
        assert all(abs(box[i] - ink_box[i]) <= 2 for i in range(4)), (text, box, ink_box)
        assert not cue["attributes"].get("superseded_by")
        inside = [
            a
            for a in lines
            if a is not cue
            and _box(a)[0] >= box[0] - 4
            and _box(a)[2] <= box[2] + 4
            and _box(a)[1] >= box[1] - 4
            and _box(a)[3] <= box[3] + 4
        ]
        assert inside and all(a["attributes"].get("superseded_by") for a in inside)
    buyer_cue = _box(next(a for a in lines if a["text"] == "购买方信息"))
    seller_cue = _box(next(a for a in lines if a["text"] == "销售方信息"))
    assert buyer_cue[2] < _evidence_x(row, "buyer_name") < seller_cue[0]
    assert seller_cue[2] < _evidence_x(row, "seller_name")
    fields = {f["name"]: f for f in row.ir["fields"]}
    assert all(fields[n]["disposition"] != "accepted" for n in ("buyer_name", "seller_name"))


@needs_tesseract
def test_e09_plain_invoice_raises_no_vertical_stack(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, res, _ = _run(tmp_path, generate_invoice(44000, rows=4), E09)
    repair = _result(app, res.job_id, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        record = json.loads(
            app.ctx.store.read(Repo(s, app.a.scope), repair["record_artifact_id"], include_hidden=True)[1]
        )
    assert not [d for d in record["diagnoses"] if d["kind"] == "vertical_stack"]


def _page(doc: SynthDoc, dpi: int) -> tuple[np.ndarray, float]:  # type: ignore[type-arg]
    img = pdfium.PdfDocument(doc.pdf)[0].render(scale=dpi / 72).to_pil().convert("L")
    return np.array(img), dpi / 72


@pytest.mark.parametrize("dpi", [150, 200, 300])
def test_restack_maps_every_glyph_back_to_its_ink(dpi: int) -> None:
    doc = generate_invoice(6, rows=2, vertical_sections=True)
    gray, k = _page(doc, dpi)
    for ln in doc.ground_truth["pages"][0]["lines"]:
        if ln.get("writing_mode") != "vertical":
            continue
        x0, y0, x1, y1 = ln["bbox_pt"]
        cx0, cy0 = int((x0 - 4) * k), int((y0 - 6) * k)
        crop = gray[cy0 : int((y1 + 6) * k), cx0 : int((x1 + 4) * k)]
        r = restack(crop)
        assert not isinstance(r, str), r
        assert len(r.slots) == len(ln["text"])
        whole = map_back(r.slots, 0, r.strip.shape[1])
        assert whole is not None
        got = (whole[0] + cx0, whole[1] + cy0, whole[2] + cx0, whole[3] + cy0)
        assert all(abs(got[i] - ln["bbox_pt"][i] * k) <= 3 * k for i in range(4)), (got, ln["bbox_pt"])
        for sx0, sx1, gx0, gy0, gx1, gy1 in r.slots:
            assert (r.strip[:, sx0:sx1] < 128).sum() == (crop[gy0:gy1, gx0:gx1] < 128).sum()
            assert map_back(r.slots, sx0 + 1, sx1 - 1) == (gx0, gy0, gx1, gy1)


def test_restack_refuses_a_data_column_and_a_text_row() -> None:
    doc = generate_invoice(6, rows=4, vertical_sections=True)
    gray, k = _page(doc, 200)
    table = doc.ground_truth["tables"][0]
    rows = [c for c in table["cells"] if c["col"] == 0 and c["row"] >= 2]
    assert len(rows) >= 3
    lines = {ln["text"]: ln["bbox_pt"] for ln in doc.ground_truth["pages"][0]["lines"]}
    first, last = lines[rows[0]["text"]], lines[rows[-1]["text"]]
    top, bottom = int((first[1] - 4) * k), int((last[3] + 4) * k)
    column = gray[top:bottom, int((first[0] - 4) * k) : int((first[2] + 30) * k)]
    assert restack(column) == "not_vertical_stack"
    name = next(t for t in lines if t.startswith("名称："))
    b = lines[name]
    row = gray[int((b[1] - 3) * k) : int((b[3] + 3) * k), int((b[0] - 3) * k) : int((b[2] + 3) * k)]
    assert isinstance(restack(row), str)


def test_keyed_cell_values_stop_at_the_next_key_and_skip_header_cells() -> None:
    schema = compile_schema(TEMPLATES["vat_invoice"])
    labels = Labels(schema)
    party = Unit(
        "c1", 0, "cell", "名称：华东精密仪器有限公司 纳税人识别号：9175859157929", "t", 0, 1, 1, True
    )
    assert _after_label(party, None, "名称", labels, keyed=True) == [("华东精密仪器有限公司", "c1")]
    header = Unit("c2", 0, "cell", "金额（元）", "t", 0, 3, 2, True)
    assert _after_label(header, None, "金额", labels, keyed=True) == []
