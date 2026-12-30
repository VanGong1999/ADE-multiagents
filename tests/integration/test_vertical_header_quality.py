"""P4-F8: recover vertical party cues from synthetic invoice evidence, never from party position."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import cv2
import numpy as np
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
    pytest.mark.skipif(shutil.which("tesseract") is None, reason="local Tesseract is unavailable"),
]


@pytest.mark.parametrize(("engine", "native", "seed"), [("E09", "off", 44000), ("FIXTURE", "auto", 5)])
def test_vertical_party_cues_recover_field_roles_through_the_normal_pipeline(
    tmp_path: Path, engine: str, native: str, seed: int
) -> None:
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = generate_invoice(seed, rows=2, vertical_sections=True)
    app.register(doc)
    submitted = app.submit(
        doc,
        "vertical-cues",
        options={
            "schema": {"template": "vat_invoice"},
            "engines": [engine],
            "languages": "chi_sim",
            "native_text": native,
            "mode": "accurate",
        },
    )
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as session:
        revision = session.execute(
            select(RevisionRow).where(RevisionRow.job_id == submitted.job_id)
        ).scalar_one()
        result = revision.ir
    lines = [a for a in result["document"]["pages"][0]["atoms"] if a["kind"] == "line"]
    assert {"购买方信息", "销售方信息"} <= {a["text"] for a in lines}
    assert all(a["localization"] == "aligned" for a in lines if a["text"] in {"购买方信息", "销售方信息"})
    with app.ctx.db.tenant_session(app.a.scope) as session:
        _, png = app.ctx.store.read(
            Repo(session, app.a.scope), result["page_artifacts"]["0"], include_hidden=True
        )
    original = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    dpi = result["document"]["pages"][0]["render_dpi"]
    for truth in doc.ground_truth["pages"][0]["lines"]:
        if truth.get("writing_mode") != "vertical":
            continue
        x0, y0, x1, y1 = [v * dpi / 72 for v in truth["bbox_pt"]]
        left, top, right, bottom = (
            math.floor(x0 - 3),
            math.floor(y0 - 3),
            math.ceil(x1 + 3),
            math.ceil(y1 + 3),
        )
        # Independent original-pixel oracle, not the restacking detector or a font's whitespace box.
        ys, xs = np.nonzero(original[top:bottom, left:right] < 200)
        ink = (left + xs.min(), top + ys.min(), left + xs.max() + 1, top + ys.max() + 1)
        [cue] = [a for a in lines if a["text"] == truth["text"]]
        px, py = zip(*cue["polygon"], strict=True)
        observed = min(px), min(py), max(px), max(py)
        assert all(abs(a - b) <= 2 for a, b in zip(observed, ink, strict=True))
    fields = {f["name"]: f for f in result["fields"]}
    for name in ("buyer_name", "seller_name"):
        assert fields[name]["normalized"] == doc.ground_truth["fields"][name]
        assert fields[name]["evidence"]
    # The page candidate history survives the targeted repairs.
    assert any(
        ("名称:" in c["text"] or "名称：" in c["text"]) and c["raw_artifact_id"]
        for c in result["document"]["candidates"]
    )
    if native == "auto":
        return
    repair = _result(app, submitted.job_id, "repair")
    assert repair["accepted"] >= 2
    with app.ctx.db.tenant_session(app.a.scope) as session:
        record = json.loads(
            app.ctx.store.read(Repo(session, app.a.scope), repair["record_artifact_id"], include_hidden=True)[
                1
            ]
        )
    columns = [
        a for a in record["attempts"] if a["diagnosis_kind"] == "vertical_stack" and a["status"] == "accepted"
    ]
    assert len(columns) == 2
    for column in columns:
        mapping = column.get("coordinate_mapping")
        assert mapping and mapping["version"] and mapping["slots"]
        assert mapping["source_artifact_id"] and mapping["input_artifact_id"]
