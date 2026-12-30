"""Opt-in CPU recovery with always accessible, unchanged page evidence."""

import hashlib

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import _h, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory import dataset as ds
from omniocr.intake.service import OptionsRejected
from omniocr.observability.deadletter import RerunRefused, replay_options
from omniocr.observability.replay import deterministic_replay
from omniocr.sdk import Client

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("variant,reason", [("motion_blur", "horizontal"), ("stamp", "red_stamp")])
def test_recovery_provenance_and_new_revision(tmp_path, variant, reason):
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    data, truth, _, _ = ds._make(ds.PROFILES["augment12"][0], 570001, variant)
    with TestClient(create_app(ctx), headers=_h(app.a.api_key)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        opts = {"native_text": "off", "languages": "auto", "schema": {"template": "purchase_contract"}}
        first = sdk.submit(data, filename="scan.png", options=opts)["job_id"]
        ctx.runner().run_until_idle()
        orig = sdk.result(first)
        assert not orig["document"]["pages"][0].get("deskew")
        job = sdk.set_deskew(first, True, scan_recovery=True)["job_id"]
        ctx.runner().run_until_idle()
        assert sdk.job(job)["status"] == "succeeded"
        result = sdk.result(job)
        page = result["document"]["pages"][0]
        assert page["render_sha256"] == orig["document"]["pages"][0]["render_sha256"]
        report = page["deskew"]
        assert report["recovery"]["reason"] == reason
        assert report["ocr_sha256"] != page["render_sha256"]
        art = report["recovery_artifact_id"]
        uri = "/api/v1/artifacts/" + art
        assert hashlib.sha256(http.get(uri).content).hexdigest() == report["ocr_sha256"]
        _, viewer = _principal(app, "scan-guest", {"viewer"})
        assert http.get(uri, headers=_h(viewer)).status_code == 403
        assert art not in http.get(f"/api/v1/jobs/{job}/result", headers=_h(viewer)).text
        assert http.get(uri, headers=_h(app.b.api_key)).status_code == 404
        trace = _result(app, job, "recognize")
        assert trace["routes"]["0"]["analysis"]["deskew"]["recovery"] == report["recovery"]
        assert trace["engines"]["0"]["E09"]["cache"] == "miss"
        by = {f["name"]: f for f in result["fields"]}
        for key in ("contract_no", "amount"):
            assert by[key]["normalized"] == truth["fields"][key].replace(",", "")
            assert by[key]["disposition"] != "accepted" and by[key]["evidence"][0]["polygon"]
        assert deterministic_replay(ctx, app.a.scope, job, tmp_path / "again").equal
        assert sdk.result(first) == orig
        if variant == "stamp":
            reverted = sdk.set_deskew(job, False)["job_id"]
            ctx.runner().run_until_idle()
            assert not sdk.result(reverted)["document"]["pages"][0].get("deskew")
    ctx.db.dispose()


def test_recovery_policy_and_fallback(tmp_path):
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    for opts in (
        {"scan_recovery": 1},
        {"scan_recovery": True, "deskew": False},
        {"scan_recovery": True, "engines": ["FIXTURE"]},
    ):
        with pytest.raises(OptionsRejected):
            ctx.intake.normalize_options(opts, app.a.scope)
    stored = ctx.intake.normalize_options({"scan_recovery": True}, app.a.scope)
    assert replay_options(stored)["scan_recovery"]
    with pytest.raises(RerunRefused):
        replay_options(stored | {"scan_recovery_policy": "unknown"})
    job = app.submit(
        ds.synth.generate(53), "original", options={"scan_recovery": True, "native_text": "auto"}
    )
    ctx.runner().run_until_idle()
    p = _result(app, job.job_id, "render")["pages"][0]
    assert p["deskew"]["recovery"]["reason"] == "excluded"
    assert not p["deskew"].get("recovery_artifact_id")
    ctx.db.dispose()


def test_compound_and_legacy_have_separate_artifacts_and_replay(tmp_path):
    import cv2
    import numpy as np

    from omniocr.cv import fixtures as fx
    from omniocr.domain.scan_recovery import LEGACY, METHOD

    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    for opts in (
        {"scan_recovery_version": METHOD},
        {"scan_recovery": True, "scan_recovery_version": "future"},
    ):
        with pytest.raises(OptionsRejected):
            ctx.intake.normalize_options(opts, app.a.scope)
    raw = ds._render_page(ds.synth.generate(1042).pdf, 220)[:, :, ::-1].copy()
    frame = fx.stamp(fx.motion_blur(fx.rotate_bound(raw, -4)[0], 15), center=(0.25, 0.31))
    ok, image = cv2.imencode(".png", frame)
    assert ok
    options = {
        "native_text": "off",
        "languages": "auto",
        "schema": {"template": "purchase_contract"},
        "scan_recovery": True,
    }
    with TestClient(create_app(ctx), headers=_h(app.a.api_key)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        first = sdk.submit(
            image.tobytes(), filename="compound.png", options=options | {"scan_recovery_version": LEGACY}
        )["job_id"]
        ctx.runner().run_until_idle()
        v1 = sdk.result(first)
        assert v1["document"]["pages"][0]["deskew"]["recovery"]["method"] == LEGACY
        assert deterministic_replay(ctx, app.a.scope, first, tmp_path / "legacy").equal
        second = sdk.submit(image.tobytes(), filename="compound.png", options=options)["job_id"]
        ctx.runner().run_until_idle()
        v2 = sdk.result(second)
        p = v2["document"]["pages"][0]
        d = p["deskew"]
        r = d["recovery"]
        assert (
            r["method"] == METHOD
            and r["reason"] == "horizontal"
            and r["red_pixels"] > 0
            and r["length"] == 15
        )
        assert d["angle_ccw"] == pytest.approx(4, abs=0.4)
        assert len({d["original_sha256"], d["ocr_sha256"], p["render_sha256"]}) == 3
        for art, digest, shape in [
            (d["original_artifact_id"], d["original_sha256"], frame.shape[:2]),
            (d["recovery_artifact_id"], d["ocr_sha256"], (p["height_px"], p["width_px"])),
            (p["render_artifact_id"], p["render_sha256"], (p["height_px"], p["width_px"])),
        ]:
            data = http.get("/api/v1/artifacts/" + art).content
            assert hashlib.sha256(data).hexdigest() == digest
            pixels = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            assert pixels.shape[:2] == shape
            if art == d["original_artifact_id"]:
                assert np.array_equal(pixels, frame)
        assert deterministic_replay(ctx, app.a.scope, second, tmp_path / "current").equal
        assert sdk.result(first) == v1
        names = [f for f in v2["fields"] if f["name"] in {"party_a", "party_b", "signer"} and f["evidence"]]
        assert names
        for f in names:
            assert "COMPOUND_SCAN_NAME" in f["reasons"] and f["disposition"] == "needs_review"
            assert any(
                r["target"] == "field:" + f["name"] and "COMPOUND_SCAN_NAME" in r["reasons"]
                for r in v2["verification"]["reviews"]
            )
        assert all(f["disposition"] != "accepted" for f in v2["fields"] if f["critical"])
    ctx.db.dispose()


def test_faint_seal_contrast_uses_verified_variant_only_for_cpu_and_preserves_v2(tmp_path):
    import cv2
    from tools.evaluate_contract_layouts import contract

    from omniocr.cv import fixtures as fx
    from omniocr.domain.scan_recovery import COMPOUND, METHOD

    pdf = contract(["甲方：中原机械有限公司", "乙方：南方贸易有限公司", "签字人：林华"], "HT-2033-2453")
    clear = ds._render_page(pdf, 270)[:, :, ::-1].copy()
    seal = fx.stamp(clear, color=(32, 32, 222), center=(0.28, 0.34))
    page = fx.motion_blur(cv2.addWeighted(seal, 0.85, clear, 0.15, 0), 19)
    ok, data = cv2.imencode(".png", page)
    assert ok
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    opts = {
        "native_text": "off",
        "languages": "auto",
        "scan_recovery": True,
        "schema": {"template": "purchase_contract"},
    }
    with TestClient(create_app(ctx), headers=_h(app.a.api_key)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        old = sdk.submit(
            data.tobytes(), filename="before.png", options=opts | {"scan_recovery_version": COMPOUND}
        )["job_id"]
        ctx.runner().run_until_idle()
        previous = sdk.result(old)
        baseline = previous["document"]["pages"][0]
        assert baseline["deskew"]["recovery"]["method"] == COMPOUND
        assert not baseline["deskew"].get("recovery_artifact_id")
        job = sdk.set_deskew(old, True, scan_recovery=True, idempotency_key="upgrade-seal-v3")["job_id"]
        assert (
            sdk.set_deskew(old, True, scan_recovery=True, idempotency_key="upgrade-seal-v3")["job_id"] == job
        )
        ctx.runner().run_until_idle()
        result = sdk.result(job)
        current = result["document"]["pages"][0]
        assert previous["document_id"] == result["document_id"]
        unchanged = http.post(
            f"/api/v1/jobs/{job}/deskew",
            json={"enabled": True, "scan_recovery": True},
            headers={"Idempotency-Key": "repeat-seal-v3"},
        )
        assert unchanged.status_code == 409 and "DESKEW_UNCHANGED" in unchanged.text
        assert current["render_sha256"] == baseline["render_sha256"]
        report = current["deskew"]
        r = report["recovery"]
        assert r["method"] == METHOD and 0 < r["contrast"]["changed"] <= r["red_pixels"]
        assert _result(app, job, "recognize")["routes"]["0"]["analysis"]["deskew"]["recovery"] == r
        assert report["ocr_sha256"] != current["render_sha256"]
        assert any(f["normalized"] and f["evidence"] for f in result["fields"])
        assert all(f["disposition"] != "accepted" for f in result["fields"] if f["critical"])
        assert sdk.result(old) == previous
        for uid, ver in [(old, COMPOUND), (job, METHOD)]:
            assert deterministic_replay(ctx, app.a.scope, uid, tmp_path / ver).equal
    ctx.db.dispose()
