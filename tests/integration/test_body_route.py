"""Content routing uses the original readings and the final transcript together."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_review_handoff import _admin, _h

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.intake.service import OptionsRejected
from omniocr.observability.deadletter import replay_options
from omniocr.observability.replay import deterministic_replay
from omniocr.operations.body_route import votes

pytestmark = pytest.mark.integration

CONTRACT = {"terms": ["采购合同", "合同编号"], "schema": {"template": "purchase_contract"}}
INVOICE = {"terms": ["发票号码", "开票日期"], "schema": {"template": "vat_invoice"}}


def test_no_cross_engine_or_cross_page_splicing():
    lines = [(0, "A", "采购 合同"), (1, "A", "合同编号"), (0, "B", "合同编号")]
    assert not votes([CONTRACT], lines)
    assert votes([CONTRACT], lines + [(0, "A", "合同编号：1001")])[0].rules == [0]


@pytest.mark.parametrize(
    "rule",
    [
        {**CONTRACT, "terms": ["合同", "采购合同"]},
        {**CONTRACT, "terms": ["金额", "金 额"]},
        {**CONTRACT, "terms": ["", "金额"]},
        {**CONTRACT, "schema": {"inline": {}}},
        {**CONTRACT, "schema": {"name": "only_latest"}},
        {**CONTRACT, "schema": {"name": "missing", "version": 1}},
        {**CONTRACT, "extra": "egress"},
    ],
)
def test_invalid_rule_is_rejected_at_admission(app, rule):
    with pytest.raises(OptionsRejected):
        app.ctx.intake.normalize_options({"body_rules": [rule]}, app.a.scope)


def test_pre_fusion_choice_conflict_and_replay(app, tmp_path):
    files = [
        ([INVOICE, CONTRACT], None),
        ([INVOICE], "NO_SIGNAL"),
        ([CONTRACT, {**INVOICE, "terms": ["甲方", "乙方"]}], "AMBIGUOUS"),
        ([{**INVOICE, "terms": ["甲方", "乙方"]}], "AMBIGUOUS"),
    ]
    jobs = []
    for n, (rules, _) in enumerate(files):
        jobs.append(app.submit(generate(405 + n, pages=2), f"body{n}", options={"body_rules": rules}))
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        for job, (_, reason) in zip(jobs, files, strict=True):
            result = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=_h(app.a.api_key)).json()
            route = result["body_route"]
            assert route["reason"] == reason
            if reason:
                assert result["partial"] and not result["fields"] and not route["atoms"]
            else:
                assert route["label"] == "purchase_contract"
                assert result["fields"] and route["pages"] == [{"page_index": 0, "rules": [1]}]
                lines = {a["atom_id"]: a["text"] for a in result["document"]["pages"][0]["atoms"]}
                assert all(
                    term in lines[key] for term, key in zip(CONTRACT["terms"], route["atoms"], strict=True)
                )
    assert deterministic_replay(app.ctx, app.a.scope, jobs[0].job_id, tmp_path / "body").equal


def test_replay_preserves_exact_published_version(app, tmp_path):
    reg = app.ctx.intake.schemas
    draft = reg.create_from_template(app.a.scope, "delivery_terms", "purchase_contract")
    reg.publish(_admin(app), draft["id"])
    request = {"body_rules": [{**CONTRACT, "schema": {"name": "delivery_terms", "version": 1}}]}
    normalized = app.ctx.intake.normalize_options(request, app.a.scope)
    assert replay_options(normalized)["body_rules"] == request["body_rules"]
    assert "body_pins" not in replay_options(normalized)
    with pytest.raises(OptionsRejected):
        app.ctx.intake.normalize_options(request, app.b.scope)
    job = app.submit(generate(19, pages=1), "registry-version", options=request)
    reg.publish(
        _admin(app), reg.create_from_template(app.a.scope, "delivery_terms", "purchase_contract")["id"]
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        data = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=_h(app.a.api_key)).json()
        assert data["body_route"]["label"] == "delivery_terms" and data["body_route"]["version"] == 1
        assert data["fields"] and data["body_route"]["digest"] == draft["digest"]
    assert deterministic_replay(app.ctx, app.a.scope, job.job_id, tmp_path / "registry").equal


def test_repair_cannot_promote_a_hold_or_reuse_stale_atom_ids(app):
    from tests.unit.extraction_helpers import Builder

    from omniocr.operations.body_route import Decision, Vote, after_repair, policy

    opts = app.ctx.intake.normalize_options({"body_rules": [CONTRACT]}, app.a.scope)
    pin = opts["body_pins"][0]
    matched = Decision(
        label=pin["name"],
        version=None,
        digest=pin["digest"],
        policy_sha256=policy(opts),
        pages=[Vote(page_index=0, rules=[0])],
        reason=None,
        atoms=["first", "second"],
    )
    revision = Builder([["无关内容"]]).build()
    held = after_repair(opts, revision, matched)
    assert not held.label and not held.atoms and held.reason == "NO_SIGNAL"
    assert after_repair(opts, Builder([["采购合同", "合同编号"]]).build(), held) == held


def test_identical_contract_headers_require_one_cover_and_no_unrelated_records():
    from omniocr.operations.body_route import same_contract
    from omniocr.operations.template_route import TemplateRoute, vote

    code = "合同编号：HT-2098-2154"
    cover = code + "\n甲方：示例一\n乙方：示例二\n签订地点：示例\n签订日期：示例"
    stamp = code + "\n甲方签章\n统一社会信用代码：示例\n法定代表人：示例\n签订日期：示例"

    def check(*texts):
        auto = TemplateRoute(
            label=None, reason="AMBIGUOUS", digest=None, pages=[vote(i, t) for i, t in enumerate(texts)]
        )
        return same_contract(list(texts), auto)

    assert check(cover, code + "\n第一章", stamp)
    for bad in [
        cover,
        stamp.replace("2154", "2155"),
        stamp.replace(code, ""),
        stamp + "\n营业执照",
        stamp + "\n开票日期",
        stamp + "\n" + code,
        stamp + "\n其他合同编号：ABC123456",
        stamp + "\n合同号：ABC123456",
        stamp + "\n协议编号：ABC123456",
        stamp + "\n注册资本",
    ]:
        assert not check(cover, bad)
