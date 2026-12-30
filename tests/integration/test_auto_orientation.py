"""FR-02/03: detect only supported directions, carry pixels and let a human override them."""

from contextlib import closing

import numpy as np
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_auto_templates import merge
from tests.integration.test_page_turns import rotated_pdf
from tests.integration.test_review_handoff import _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate
from omniocr.exports.service import render_searchable_pdf
from omniocr.intake.sandbox import run_worker
from omniocr.intake.service import OptionsRejected
from omniocr.observability.replay import deterministic_replay
from omniocr.sdk import Client
from omniocr.storage.models import Artifact, PageRow

pytestmark = pytest.mark.integration


def test_auto_orientation_metadata_replay_and_manual_override(tmp_path):
    ctx = build_context(tmp_path / "jobs", profile="cpu")
    app = _make_app(ctx)
    parts = [purchase_receipt(seed=30110 + i) for i in range(3)]
    data = merge(rotated_pdf(parts[0], 90), parts[1], rotated_pdf(parts[2], 180)).pdf
    for opts in ({"auto_orient": "true"}, {"auto_orient": 1}, {"auto_orient": True, "page_turns": {"0": 90}}):
        with pytest.raises(OptionsRejected):
            ctx.intake.normalize_options(opts, app.a.scope)
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        options = {"auto_template": True, "languages": "auto", "dpi": "auto", "auto_orient": True}
        submitted = sdk.submit(data, filename="scan.pdf", options=options, batch_key="rotation-source-0001")
        job = submitted["job_id"]
        ctx.runner().run_until_idle()
        result = sdk.result(job)
        pages = result["document"]["pages"]
        assert [p["applied_turn"] for p in pages] == [270, 0, 180]
        summary = {"checked": 3, "corrected": 2, "unresolved": 0}
        assert result["orientation_summary"] == summary
        query = {"include_progress": True, "batch_id": submitted["batch_id"]}
        jobs = http.get("/api/v1/jobs", headers={"Authorization": f"Bearer {app.a.api_key}"}, params=query)
        assert jobs.json()["jobs"][0]["orientation_summary"] == summary
        _, viewer = _principal(app, "summary-viewer", {"viewer"})
        restricted = http.get("/api/v1/jobs", headers={"Authorization": f"Bearer {viewer}"}, params=query)
        assert "orientation_summary" not in restricted.json()["jobs"][0]
        assert all(any(a["localization"] == "native" for a in p["atoms"]) for p in pages)
        with ctx.db.tenant_session(app.a.scope) as s:
            rows = s.scalars(select(PageRow).where(PageRow.job_id == job).order_by(PageRow.page_index)).all()
            for row, page in zip(rows, pages, strict=True):
                base = row.render_meta["unturned_artifact_id"]
                assert bool(base) == bool(page["applied_turn"])
                if base:
                    original = s.get(Artifact, base)
                    assert original.kind == "render_original" and not original.visible
                    assert original.sha256 == page["orientation"]["original_sha256"]
                    assert s.get(Artifact, row.render_artifact_id).parent_artifact_id == base
                else:
                    assert page["orientation"]["original_sha256"] == page["render_sha256"]
        derived, _ = render_searchable_pdf(result, data, "application/pdf")
        with closing(pdfium.PdfDocument(derived)) as pdf:
            for i in range(3):
                with closing(pdf[i]) as display:
                    assert display.get_rotation() == 0
        assert deterministic_replay(ctx, app.a.scope, job, tmp_path / "replay").equal
        reverted = sdk.turn_pages(job, {0: 90})["job_id"]
        ctx.runner().run_until_idle()
        after = sdk.result(reverted)["document"]["pages"]
        assert [p["applied_turn"] for p in after] == [0, 0, 180]
        assert after[0]["render_sha256"] == pages[0]["orientation"]["original_sha256"]
        assert all(not p.get("orientation") for p in after)
        assert sdk.result(job) == result


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_automatic_pdf_high_res_read_matches_visible_ink(tmp_path, angle):
    src = tmp_path / "source.pdf"
    src.write_bytes(rotated_pdf(generate(404), angle).pdf)
    out = tmp_path / "page.png"
    args = ["render", str(src), "application/pdf", "0", "200", "25000000", str(out)]
    meta = run_worker([*args, "auto"])
    assert meta["orientation"]["clockwise"] == 360 - angle
    with Image.open(out) as page, Image.open(meta["unturned_path"]) as source:
        assert np.array_equal(np.asarray(page), np.rot90(np.asarray(source), angle // 90))
        full = np.array(page.convert("L"))
    ys, xs = np.where(full < 100)
    x, y = int(xs.min()) - 8, int(ys.min()) - 8
    target = full[y : y + 100, x : x + 380]
    crop = tmp_path / "crop.png"
    result = run_worker(
        [
            "roi_pixel_turn",
            str(src),
            "0",
            "200",
            "400",
            *map(str, (x, y, x + 380, y + 100)),
            "4500000",
            str(crop),
            str(360 - angle),
        ]
    )
    assert result["roi_to_base"] == [[0.5, 0, x], [0, 0.5, y], [0, 0, 1]]
    with Image.open(crop) as image:
        check = np.asarray(image.convert("L").resize((380, 100)))
    assert np.count_nonzero(check < 100) > 200
    assert np.mean(np.abs(check.astype(float) - target)) < 22


def test_visual_orientation_pins_model_input_and_replay(tmp_path):
    import json

    from omniocr.storage.models import Invocation
    from omniocr.storage.repo import Repo

    ctx = build_context(tmp_path / "jobs", profile="cpu")
    app = _make_app(ctx)
    source = rotated_pdf(purchase_receipt(seed=814503), 270)
    job = app.submit(
        source,
        "read",
        options={
            "native_text": "off",
            "auto_orient": True,
            "languages": "auto",
            "auto_template": True,
            "dpi": "auto",
        },
    ).job_id
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        artifact = s.scalar(
            select(Invocation.result_artifact_id).where(
                Invocation.job_id == job, Invocation.tool == "ocr.recognize"
            )
        )
        _, raw = ctx.store.read(Repo(s, app.a.scope), artifact, include_hidden=True)
        payload = json.loads(raw)
        assert payload["input_variant"] == payload["request_variant"] == "cv01-numeric-v1-cw90"
    assert deterministic_replay(ctx, app.a.scope, job, tmp_path / "replay").equal
