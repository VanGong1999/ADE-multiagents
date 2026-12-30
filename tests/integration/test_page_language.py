"""Local language selection must respect page identity, overrides and replay."""

import pytest
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_auto_templates import merge
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.observability.deadletter import RerunRefused, replay_options
from omniocr.observability.replay import deterministic_replay
from omniocr.storage.models import RevisionRow

pytestmark = pytest.mark.integration


def test_script_policy_only_for_eligible_auto_requests(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)

    def normalized(**kw):
        return ctx.intake.normalize_options({"languages": "auto", "auto_template": True, **kw}, app.a.scope)

    options = normalized()
    assert options["script_policy"] == "latin-shapes-v1"
    assert options["languages"] == "chi_sim"
    assert replay_options(options)["languages"] == "auto"
    assert "script_policy" not in replay_options(options)
    assert "script_policy" not in normalized(languages="chi_sim")
    assert "script_policy" not in normalized(languages="eng")
    assert "script_policy" not in normalized(auto_template=False, schema={"template": "vat_invoice"})
    with pytest.raises(RerunRefused):
        replay_options(options | {"script_policy": "unknown"})
    ctx.db.dispose()


def test_mixed_pdf_retains_page_specific_decisions(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    doc = merge(purchase_receipt(760), purchase_receipt(762, english=True))
    base = {"auto_template": True, "dpi": 250, "native_text": "off", "repair": "off"}
    for lang in ("chi_sim", "auto"):
        job = app.submit(doc, "lang-" + lang, options=base | {"languages": lang})
        ctx.runner().run_until_idle()
        rec = _result(app, job.job_id, "recognize")
        decisions = [v["analysis"].get("script") for v in rec["routes"].values()]
        if lang == "chi_sim":
            assert decisions == [None, None]
        else:
            assert [s["language"] for s in decisions] == ["chi_sim", "eng"]
            assert rec["engines"]["1"]["E09"]["cache"] == "miss"
            assert rec["engines"]["0"]["E09"]["cache"] == "hit"
            assert all(route["waves"] == [["E09"]] for route in rec["routes"].values())
    ctx.db.dispose()


def test_english_receipt_automatic_tax_evidence_and_replay(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    doc = purchase_receipt(762, english=True)
    job = app.submit(
        doc, "eng", options={"languages": "auto", "dpi": "auto", "native_text": "off", "auto_template": True}
    )
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        ir = s.scalar(select(RevisionRow.ir).where(RevisionRow.job_id == job.job_id))
    by_name = {f["name"]: f for f in ir["fields"]}
    for name in ("tax_rate", "tax_amount", "total", "merchant", "receipt_no", "address", "subtotal"):
        field = by_name[name]
        expected = doc.ground_truth["fields"][name]
        assert field["raw"] == field["normalized"] == expected
        assert any(ir["document"]["text"][slice(*e["text_span"])] == expected for e in field["evidence"])
    assert by_name["total"]["disposition"] == "needs_review"
    assert deterministic_replay(ctx, app.a.scope, job.job_id, tmp_path / "again").equal
    ctx.db.dispose()


def test_page_language_correction_and_history(tmp_path, db):
    from fastapi.testclient import TestClient

    from omniocr.api.app import create_app

    ctx = build_context(tmp_path / "cpu", profile="cpu", dsn=db.dsn, app_role=db.app_role)
    app = _make_app(ctx)
    doc = merge(purchase_receipt(760), purchase_receipt(762, english=True))
    job = app.submit(
        doc,
        "manual",
        options={
            "auto_template": True,
            "dpi": 250,
            "languages": "chi_sim",
            "native_text": "off",
            "repair": "off",
        },
    )
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx), headers={"Authorization": f"Bearer {app.a.api_key}"}) as client:
        prefix = "/api/v1/jobs/"
        path = prefix + job.job_id
        before = client.get(path + "/result").json()

        def apply(url, pages, key="correct-lang"):
            return client.post(
                url + "/page-languages", json={"pages": pages}, headers={"Idempotency-Key": key}
            )

        res = apply(path, {"1": "eng"})
        assert res.status_code == 202, res.text
        new = res.json()["job_id"]
        ctx.runner().run_until_idle()
        assert apply(path, {"1": "eng"}).status_code == 200
        assert apply(path, {"1": "chi_sim+eng"}).status_code == 409
        assert apply(path, {"1": "eng"}, "stale").status_code == 409
        assert apply(path, {"5": "eng"}, "invalid").status_code == 409
        for invalid in [{}, {"-1": "eng"}, {"1": "shell"}, {"01": "chi_sim"}, {"0": True}]:
            assert apply(path, invalid).status_code == 422
        revised = client.get(prefix + new + "/result").json()
        listing = client.get("/api/v1/jobs?include_progress=true").json()["jobs"]
        assert next(j for j in listing if j["job_id"] == new)["language_summary"] == {
            "eng": 1,
            "chi_sim": 1,
            "chi_sim+eng": 0,
        }
        assert before["page_languages"]["1"]["language"] == "chi_sim"
        assert revised["page_languages"]["1"] == {"language": "eng", "source": "manual"}
        assert revised["page_languages"]["0"] == before["page_languages"]["0"]
        assert "Tax Rate: 6%" in revised["document"]["text"].splitlines()
        assert client.get(path + "/result").json()["document"] == before["document"]
        assert (
            client.post(
                prefix + new + "/page-languages",
                json={"pages": {"0": "eng"}},
                headers={"Authorization": f"Bearer {app.b.api_key}", "Idempotency-Key": "deny"},
            ).status_code
            == 404
        )
        assert apply(prefix + new, {"1": "inherit"}, "restore").status_code == 202
    ctx.db.dispose()
