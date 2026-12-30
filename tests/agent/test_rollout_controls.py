"""FR-31.4: one approved case drives two separately versioned loops (product and evaluator), each a
preregistered offline-first rollout with an independent approver; promotion makes calibration bound
to the replaced ref stale and an authorized rollback restores it."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from omniocr.calibration.scores import Bucket
from omniocr.calibration.upper_bound import CalibrationRecord, acceptance_gate
from omniocr.data_factory.synth import generate
from omniocr.domain.ids import TenantScope
from omniocr.evaluation.rollout import ArmResult, RolloutError, RolloutLedger, RolloutPlan
from omniocr.identity.service import IdentityService
from omniocr.memory.cases import CaseService

pytestmark = pytest.mark.integration

PRODUCT_V1, PRODUCT_V2 = "product:skill.contract_signer@1", "product:skill.contract_signer@2"
EVAL_V1, EVAL_V2 = "evaluator:rubric.signer@1", "evaluator:rubric.signer@2"


def _approved_case(app) -> tuple[dict[str, Any], TenantScope]:  # type: ignore[no-untyped-def]
    op = app.a.scope
    boot = TenantScope(op.tenant_id, op.workspace_id, op.principal_id, frozenset({"admin"}), None)
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.create_api_key(boot, ids.create_principal(boot, "rollout-admin", {"admin"})))
    cases = CaseService(app.ctx.db)
    job = app.submit(generate(3), "rollout-trace")
    app.ctx.runner().run_until_idle()
    c = cases.collect(
        op,
        {
            "task_bucket": "CONTRACT_SIGNER",
            "source_kind": "review_feedback",
            "source_group": "prod-contracts",
            "symptom": "FIELD_MISSING_LABEL_VARIANT",
        },
    )
    fix = {"target": "skill", "ref": "skill.contract_signer@2", "summary": "accept printed label variant"}
    for to, body in (
        ("reproduced", {"trace_ref": job.job_id}),
        ("attributed", {"root_cause": "LABEL_VARIANT_GAP"}),
        ("fixture_written", {"fixture_ref": "fixture-signer@1"}),
        ("proposed", {"candidate_fix": fix}),
        ("rerun_passed", {"rerun": {"fixture_ref": "fixture-signer@1", "before": "fail", "after": "pass"}}),
    ):
        c = cases.advance(op, c["id"], to, body, c["etag"])
    c = cases.advance(admin, c["id"], "approved", {}, c["etag"])
    assert c["status"] == "approved" and c["change_target"] == "product"
    return c, admin


def _arm(product: str, evaluator: str, primary: float, tables: float = 0.9, n: int = 120) -> ArmResult:
    return ArmResult(product, evaluator, "sha256:dev-set-1", n, primary, {"tables": tables, "zh": 0.8})


def _plan(case_id: str, side: str) -> RolloutPlan:
    refs = {
        "product": (PRODUCT_V1, PRODUCT_V2, EVAL_V1),
        "evaluator": (EVAL_V1, EVAL_V2, PRODUCT_V1),
    }[side]
    return RolloutPlan(
        rollout_id=f"ro-{side}",
        case_id=case_id,
        side=side,  # type: ignore[arg-type]
        baseline_ref=refs[0],
        candidate_ref=refs[1],
        fixed_ref=refs[2],
        primary_metric="field_f1",
        min_delta=0.0 if side == "product" else -1.0,
        protected_slices=("tables", "zh"),
        max_slice_regression=0.01,
        proposer="op",
    )


def test_product_and_evaluator_loops_rollout_and_rollback(app, tmp_path) -> None:  # type: ignore[no-untyped-def]
    case, _admin = _approved_case(app)
    ledger = RolloutLedger(tmp_path / "rollouts.jsonl", {"product": PRODUCT_V1, "evaluator": EVAL_V1})

    product = _plan(case["id"], "product")
    with pytest.raises(RolloutError) as e:
        ledger.register(replace(product, fixed_ref="product:skill.other@9"))
    assert e.value.code == "ONE_SIDE_ONLY"
    evaluator = _plan(case["id"], "evaluator")
    ledger.register(product)
    ledger.register(evaluator)
    with pytest.raises(RolloutError) as e:
        ledger.register(replace(product, min_delta=-0.5))
    assert e.value.code == "PLAN_IMMUTABLE"

    with pytest.raises(RolloutError) as e:
        ledger.evaluate(
            "ro-product", "shadow", _arm(PRODUCT_V1, EVAL_V1, 0.8), _arm(PRODUCT_V2, EVAL_V1, 0.85), "ci"
        )
    assert e.value.code == "OFFLINE_FIRST"
    mixed = ledger.evaluate(
        "ro-product", "offline", _arm(PRODUCT_V1, EVAL_V1, 0.8), _arm(PRODUCT_V2, EVAL_V2, 0.9), "ci"
    )
    assert mixed["verdict"] == "fail" and "arm_refs_do_not_match_plan" in mixed["reasons"]

    ledger2 = RolloutLedger(tmp_path / "r2.jsonl", {"product": PRODUCT_V1, "evaluator": EVAL_V1})
    ledger2.register(product)
    regress = ledger2.evaluate(
        "ro-product",
        "offline",
        _arm(PRODUCT_V1, EVAL_V1, 0.8),
        _arm(PRODUCT_V2, EVAL_V1, 0.85, tables=0.85),
        "ci",
    )
    assert regress["reasons"] == ["slice_regressed:tables"]
    short = ledger2.evaluate(
        "ro-product", "offline", _arm(PRODUCT_V1, EVAL_V1, 0.8), _arm(PRODUCT_V2, EVAL_V1, 0.85, n=100), "ci"
    )
    assert "denominator_mismatch" in short["reasons"]

    ledger3 = RolloutLedger(tmp_path / "r3.jsonl", {"product": PRODUCT_V1, "evaluator": EVAL_V1})
    ledger3.register(product)
    ledger3.register(evaluator)
    ok = ledger3.evaluate(
        "ro-product", "offline", _arm(PRODUCT_V1, EVAL_V1, 0.8), _arm(PRODUCT_V2, EVAL_V1, 0.85), "ci"
    )
    assert ok["verdict"] == "pass"
    shadow = ledger3.evaluate(
        "ro-product", "shadow", _arm(PRODUCT_V1, EVAL_V1, 0.8), _arm(PRODUCT_V2, EVAL_V1, 0.85), "ci"
    )
    assert shadow["verdict"] == "blocked" and shadow["reasons"] == ["no_approved_window"]
    rescored = ledger3.evaluate(
        "ro-evaluator", "offline", _arm(PRODUCT_V1, EVAL_V1, 0.8), _arm(PRODUCT_V1, EVAL_V2, 0.78), "ci"
    )
    assert rescored["verdict"] == "pass"

    for who in ("op", "ci"):
        with pytest.raises(RolloutError) as e:
            ledger3.approve("ro-product", who)
        assert e.value.code == "SELF_APPROVAL"
    with pytest.raises(RolloutError) as e:
        ledger3.promote("ro-product", "release-mgr")
    assert e.value.code == "NOT_APPROVED"

    record = CalibrationRecord(
        "cal-1",
        "field_correct",
        Bucket(engine_version="E09", route="general", language="eng", scenario="balanced"),
        True,
        frozenset({"dev"}),
        frozenset({"cal"}),
        frozenset({"test"}),
        tuple((0, 3) for _ in range(1200)),
        0.8,
        bound_to=frozenset({PRODUCT_V1, EVAL_V1}),
    )
    bucket = record.bucket
    assert acceptance_gate(record, bucket, active_refs=frozenset(ledger3.active().values())).allowed

    ledger3.approve("ro-product", "reviewer-2")
    ledger3.promote("ro-product", "release-mgr")
    assert ledger3.active() == {"product": PRODUCT_V2, "evaluator": EVAL_V1}
    stale = acceptance_gate(record, bucket, active_refs=frozenset(ledger3.active().values()))
    assert not stale.allowed and stale.reasons == [f"calibration_stale:{PRODUCT_V1}"]
    with pytest.raises(RolloutError) as e:
        ledger3.promote("ro-evaluator", "release-mgr")
    assert e.value.code == "NOT_APPROVED"

    with pytest.raises(RolloutError) as e:
        ledger3.rollback("ro-product", "release-mgr", "release-mgr", "SLICE_REGRESSION")
    assert e.value.code == "SELF_APPROVAL"
    ledger3.rollback("ro-product", "release-mgr", "reviewer-2", "SLICE_REGRESSION")
    assert ledger3.active() == {"product": PRODUCT_V1, "evaluator": EVAL_V1}
    assert acceptance_gate(record, bucket, active_refs=frozenset(ledger3.active().values())).allowed
    kinds = [e["kind"] for e in ledger3._entries()]
    assert kinds.count("promote") == 1 and kinds[-1] == "rollback"
