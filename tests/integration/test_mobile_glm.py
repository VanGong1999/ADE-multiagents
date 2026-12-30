"""Pinned GLM review with a distinct Mobile page reader and no network traffic."""

import struct

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_dual_ocr import reply
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import Api, _item, _principal
from tests.integration.test_scoped_glm import document

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.engines.contract_glm import ContractGLM, create_scope
from omniocr.engines.ppv5 import MobileCPU
from omniocr.intake.service import OptionsRejected

pytestmark = pytest.mark.integration


@pytest.fixture
def scoped(tmp_path, monkeypatch, request):
    purpose = getattr(request, "param", "page")
    path = tmp_path / "fresh.pdf"
    doc = document(path)
    private = tmp_path / "scope"
    create_scope(
        private,
        [path],
        18765,
        [1],
        10,
        price_bands=purpose == "amount",
        date_bands=purpose == "sign_date",
        dpi=250,
    )
    glm = ContractGLM(private)
    calls = []
    probes = []

    def init(self, folder):
        self.stop = folder / "disabled"

    monkeypatch.setattr(MobileCPU, "__init__", init)

    async def post(png, timeout):
        calls.append(struct.unpack(">II", png[16:24]))
        return reply(
            "签署日期：2040年1月28日"
            if purpose == "sign_date"
            else "服务报酬为人民币（大写）叁万零壹元整（￥30,001.00）"
        )

    monkeypatch.setattr(glm, "_post", post)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: True)
    ctx = build_context(tmp_path / "work", profile="authorized-existing", glm=glm, ppocr_models=tmp_path)

    def read(page, timeout_s):
        probes.append((page.page_index, page.dpi, page.languages))
        label = "签署日期：204-01-" if purpose == "sign_date" else "服务报酬为人民币（大写）"
        return EngineResult(
            "E10",
            "test",
            [RawObservation("line", label, [(100, 220), (630, 220), (630, 277), (100, 277)])],
            b"{}",
            "application/json",
            "mock",
            lineage="ppocrv5-mobile",
        )

    monkeypatch.setattr(ctx.providers["E10"], "version", lambda: "test")
    monkeypatch.setattr(ctx.providers["E10"], "recognize", read)
    try:
        yield _make_app(ctx), doc, glm, calls, probes
    finally:
        ctx.db.dispose()


OPTIONS = dict(engines=["E10", "E02"], schema={"template": "purchase_contract"}, languages="auto")


@pytest.mark.parametrize("scoped", ["page", "amount", "sign_date"], indirect=True)
def test_mobile_first_and_only_granted_page_or_band(scoped):
    app, doc, glm, calls, probes = scoped
    ctx = app.ctx
    job = app.submit(doc, "pinned-mobile", options=OPTIONS)
    ctx.runner().run_until_idle()
    rec = _result(app, job.job_id, "recognize")
    assert probes == [(0, 250, "chi_sim"), (1, 250, "chi_sim")]
    assert set(rec["engines"]["0"]) == {"E10"}
    assert len(calls) == 1 and not glm.active()
    if not (glm.grant.price_bands or glm.grant.date_bands):
        assert rec["routes"]["1"]["waves"] == [["E10"], ["E02"]]
        assert calls[0][1] > 600 and rec["engines"]["1"]["E02"]["status"] == "ok"
        return
    name = "amount" if glm.grant.price_bands else "sign_date"
    band = "price_band" if name == "amount" else "date_band"
    assert calls[0][1] < 600 and set(rec["engines"]["1"]) == {"E10"}
    report = _result(app, job.job_id, "repair")
    assert [row["page_index"] for row in report[band + "s"]] == [1]
    _, key = _principal(app, "check", {"reviewer"})
    item = _item(app, job.job_id, "field:" + name)
    with TestClient(create_app(ctx)) as http:
        api = Api(http, job.document_id)
        detail = api.item(key, item).json()
        assert detail["source_field"]["normalized"] is None
        query = (
            {"fields": [name]}
            if not detail["missing_source"]
            else {"adjacent": 2, "pages": [1], "atoms": [report[band + "s"][0]["atom_id"]]}
        )
        evidence = api.evidence(key, query, item).json()
        assert [h[band]["engine"] for h in evidence["hits"] if band in h] == ["E02"]
        assert api.item(app.b.api_key, item).status_code == 404


@pytest.mark.parametrize(
    "change",
    [
        dict(dpi=200),
        dict(mode="balanced"),
        dict(native_text="auto"),
        dict(languages="fra"),
        dict(high_res_roi=True),
        dict(page_parallelism=2),
        dict(engines=["E02", "E10"]),
        dict(engines=["E10", "E09", "E02"]),
        dict(scan_recovery=True),
    ],
)
def test_pinned_pair_does_not_enable_other_routes(scoped, change):
    app, _, _, calls, probes = scoped
    with pytest.raises(OptionsRejected):
        app.ctx.intake.normalize_options(OPTIONS | change, app.a.scope)
    assert not calls and not probes


@pytest.mark.parametrize("reason", ["disabled", "changed", "memory"])
def test_grant_or_resource_loss_does_not_change_approved_reader(scoped, monkeypatch, reason, tmp_path):
    app, doc, glm, calls, probes = scoped
    if reason == "changed":
        doc = type(doc)(doc.pdf + b"\n% unrelated source\n", {})
    job = app.submit(doc, "no-broadening", options=OPTIONS)
    if reason == "disabled":
        glm.stop.touch()
    if reason == "memory":
        monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: False)
    app.ctx.runner().run_until_idle()
    rec = _result(app, job.job_id, "recognize")
    assert not calls and len(probes) == 2
    assert all(result["E10"]["status"] == "ok" for result in rec["engines"].values())
    if reason == "memory":
        assert rec["engines"]["1"]["E02"]["status"] == "failed"
    else:
        assert rec["routes"]["1"]["selected"] == ["E10"]


def test_scoped_and_local_only_jobs_do_not_share_egress(scoped):
    app, doc, glm, calls, probes = scoped
    job = app.submit(
        doc, "plain-mobile", options=OPTIONS | {"engines": ["E10"], "dpi": 250, "native_text": "off"}
    )
    app.ctx.runner().run_until_idle()
    rec = _result(app, job.job_id, "recognize")
    assert len(probes) == 2 and not calls and glm.active()
    assert all(set(row) == {"E10"} for row in rec["engines"].values())


def test_oversize_is_a_per_page_authorization_without_downsampling(tmp_path, monkeypatch, capsys):
    import json
    import random

    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    from omniocr.cli.main import main
    from omniocr.engines.contract_glm import Grant

    pdf = tmp_path / "mixed.pdf"
    folder = tmp_path / "grant"
    c = Canvas(str(pdf), pagesize=(504, 468), invariant=1)
    c.drawString(10, 100, "Agreement")
    c.showPage()
    image = Image.frombytes("RGB", (1400, 1300), random.Random(116).randbytes(1400 * 1300 * 3))
    c.drawImage(ImageReader(image), 0, 0, 504, 468)
    c.save()
    assert main(["glm-scope", str(pdf), "--port", "18765", "--out", str(folder), "--oversize-bands"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["whole_pages"] == summary["regional_pages"] == 1
    glm = ContractGLM(folder)
    grant = glm.grant
    [source] = grant.pages
    first, last = grant.pages[source].values()
    assert grant.dpi == 200 and grant.whole_pages == {source: ["0"]}
    for number, raster, whole in [(0, first, True), (1, last, False)]:
        assert glm.permits_input(number, source, raster) is whole
        assert glm.permits_band(number, source, raster) is not whole
        assert glm.permits_date_band(number, source, raster) is not whole
    assert not glm.permits_input(0, source, last)
    assert not glm.permits_band(1, source, first)
    for wrong in ({}, {source: ["1", "0"]}, {source: ["2"]}, {"f" * 64: ["0"]}):
        with pytest.raises(ValueError):
            Grant.model_validate(grant.model_dump() | {"whole_pages": wrong})
    glm.path.write_text(grant.model_copy(update={"whole_pages": {source: ["1"]}}).model_dump_json())
    assert not glm.active()


@pytest.mark.parametrize("flag", ["price_bands", "date_bands"])
def test_region_only_grant_cannot_be_widened(tmp_path, flag):
    with pytest.raises(ValueError, match="cannot widen"):
        create_scope(
            tmp_path / "scope", [tmp_path / "x.pdf"], 18765, [], 5, oversize_bands=True, **{flag: True}
        )


@pytest.mark.parametrize(
    "case",
    ["linked", "mismatch", "other_page", "different_polygon", "other_text", "self", "no_digest", "mixed"],
)
def test_glm_only_compares_mobile_with_an_independent_original(case):
    from omniocr.repair.price_band import reading_digest
    from omniocr.review.clues import compare_price_line

    header = "4.5 本合同含税总金额为人民币（大写）叁万零壹元整"
    suffix = "（￥30,001.00）（含税）"
    lines = [header + suffix]
    if case == "mismatch":
        suffix = suffix.replace("001", "007")
    atoms = []
    candidates = []
    for i, text in enumerate([header, suffix]):
        pts = [[0, i * 30], [100, i * 30], [100, i * 30 + 26], [0, i * 30 + 26]]
        atoms.append(
            dict(
                kind="line",
                atom_id=str(i),
                page_index=0,
                text=text,
                reading_order=i,
                polygon=pts,
                localization="native",
                parent_id="p",
                candidate_ids=[str(i)],
            )
        )
        candidates.append(
            dict(
                engine_id="E10",
                candidate_id=str(i),
                page_index=0,
                text=text,
                granularity="line",
                polygon=pts,
                localization="native",
            )
        )
    region = dict(page_index=0, roi=[0, 0, 125, 90], atom_id="0", digest=reading_digest(lines))
    if case == "other_page":
        candidates[-1]["page_index"] = 1
    if case == "other_text":
        candidates[-1]["text"] = "x"
    if case == "different_polygon":
        candidates[0]["polygon"] = None
    if case == "self":
        region["engine"] = "E10"
    if case == "no_digest":
        region.pop("digest")
    if case == "mixed":
        candidates[0]["engine_id"] = "E09"
    doc = dict(pages=[dict(page_index=0, atoms=atoms)], candidates=candidates)
    first = compare_price_line(doc, atoms, region, "30001.00", lines)
    if case in {"linked", "mismatch"}:
        assert (
            first
            and first["engine"] == "E10"
            and first["status"] == ("match" if case == "linked" else "mismatch")
        )
    else:
        assert first is None


def test_mobile_without_scope_never_loads_shared_providers(tmp_path, monkeypatch, capsys):
    from omniocr.cli.main import main

    def unexpected():
        pytest.fail("unscoped shared provider lookup")

    monkeypatch.setattr("omniocr.engines.local_mineru.approved_mineru", unexpected)
    monkeypatch.setattr("omniocr.engines.paired_local.approved_pair", unexpected)
    args = ["serve", "--profile", "authorized-existing", "--ppocr-models", str(tmp_path)]
    assert main(args) == 2
    assert "MOBILE_REQUIRES_GLM_SCOPE" in capsys.readouterr().out


@pytest.mark.parametrize("scoped", ["page", "sign_date"], indirect=True)
def test_v1_grant_remains_readable_by_previous_workers(scoped):
    import json

    _, _, glm, _, _ = scoped
    payload = json.loads(glm.path.read_bytes())
    assert payload["scope"] == "internal:glm-ocr:single-raster-v1"
    assert "whole_pages" not in payload
    assert glm.active()


def test_timeout_pauses_bound_pages_for_replacement_worker(scoped, monkeypatch):
    from omniocr.observability.trace import build_trace
    from omniocr.storage.models import Job

    app, doc, glm, calls, _ = scoped

    async def timeout(png, seconds):
        calls.append(len(png))
        raise TimeoutError

    monkeypatch.setattr(glm, "_post", timeout)
    first = app.submit(doc, "timeout-first", options=OPTIONS)
    app.ctx.runner("first").run_until_idle()
    assert glm.stop.exists() and len(calls) == 1
    # A new provider must read the durable stop, even when no breaker state is shared.
    recovered = ContractGLM(glm.folder)
    monkeypatch.setattr(recovered, "_post", timeout)
    app.ctx.providers["E02"] = recovered
    later = app.submit(doc, "after-timeout", options=OPTIONS)
    app.ctx.runner("replacement").run_until_idle()
    assert len(calls) == len(glm.ledger.read_text().splitlines()) == 1
    with app.ctx.db.tenant_session(app.a.scope) as session:
        assert session.get(Job, first.job_id).status == "partial"
        job = session.get(Job, later.job_id)
        assert job.status == "succeeded"
        nodes = build_trace(session, job, "summary")["nodes"]
        pages = {r["page_index"]: r for node in nodes for r in node["page_routes"]}
        assert pages[0]["skipped"] == [{"engine": "E02", "reason": "outside_input_scope"}]
        assert pages[1]["skipped"] == [{"engine": "E02", "reason": "scope_inactive"}]
        assert all(p["selected"] == ["E10"] for p in pages.values())
