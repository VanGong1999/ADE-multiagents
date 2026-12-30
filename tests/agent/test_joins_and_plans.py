"""FR-38.3 deterministic joins over frozen targets; FR-27.2/38.1/38.2 plan compiler and successors;
FR-27.5 parallel width."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.agent_runtime.joins import BranchResult, JoinSpec, settle
from omniocr.agent_runtime.planner import (
    MAX_REPLANS,
    Delta,
    InvalidPlan,
    PlanRevision,
    append_successor,
    compile_default_plan,
    validate_plan,
)
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.engines.fixture import FixtureFaults
from omniocr.routing.modes import waves
from omniocr.storage.models import Job

pytestmark = pytest.mark.unit

P = ("physical_page:0", "physical_page:1")


def _r(rid: str, target: str, status: str = "ok", at: float = 1.0, **kw) -> BranchResult:  # type: ignore[no-untyped-def]
    return BranchResult(rid, target, status, at, **kw)  # type: ignore[arg-type]


def test_two_page_fixture_late_optional_never_completes_a_missing_page() -> None:
    spec = JoinSpec(1, "all_required", P, ("caption_region:7",), deadline_at=10.0)
    rep = settle(spec, [_r("a", P[0]), _r("b", "caption_region:7", at=11.0)])
    j = rep.to_json()
    assert j["accepted"] == [P[0]] and j["missing"] == [P[1]] and j["late"] == ["b"]
    assert j["uncertain"] == [{"target": "caption_region:7", "reason": "optional_missing"}]
    assert j["outcome"] == "partial"


def test_all_required_blank_counts_and_nothing_usable_fails() -> None:
    spec = JoinSpec(1, "all_required", P)
    assert settle(spec, [_r("a", P[0]), _r("b", P[1], "blank")]).outcome == "complete"
    assert settle(spec, [_r("a", P[0], "failed"), _r("b", P[1], "timeout")]).outcome == "failed"


def test_invalid_branch_results_are_rejected_with_reasons() -> None:
    spec = JoinSpec(1, "all_required", P, input_digests=((P[0], "d0"),))
    rep = settle(
        spec,
        [
            _r("u", P[0], committed=False),
            _r("s", P[0], scope_ok=False),
            _r("l", P[0], lease_ok=False),
            _r("x", "physical_page:9"),
            _r("d", P[0], input_digest="other"),
            _r("ok", P[0], input_digest="d0"),
            _r("dup", P[0], input_digest="d0"),
        ],
    )
    reasons = dict(rep.rejected)
    assert reasons == {
        "u": "uncommitted",
        "s": "scope_mismatch",
        "l": "stale_lease",
        "x": "unexpected_target",
        "d": "input_digest_mismatch",
    }
    assert rep.accepted == [P[0]] and rep.duplicate == ["ok"]  # ties break on result id: "dup" wins
    assert rep.missing == [P[1]]


def test_independent_evidence_counts_lineages_not_engines() -> None:
    spec = JoinSpec(1, "independent_evidence", ("amount",))
    same = settle(
        spec, [_r("a", "amount", lineage="L1", value="10"), _r("b", "amount", lineage="L1", value="10")]
    )
    assert same.used_lineages == {"amount": ["L1"]} and same.duplicate == ["b"]
    assert same.uncertain == [("amount", "single_lineage")]
    unknown = settle(spec, [_r("a", "amount", lineage="L1", value="10"), _r("b", "amount", value="10")])
    assert unknown.uncertain == [("amount", "single_lineage")] and unknown.duplicate == ["b"]
    agree = settle(
        spec, [_r("a", "amount", lineage="L1", value="10"), _r("b", "amount", lineage="L2", value="10")]
    )
    assert agree.accepted == ["amount"] and agree.outcome == "complete"
    conflict = settle(
        spec, [_r("a", "amount", lineage="L1", value="10"), _r("b", "amount", lineage="L2", value="19")]
    )
    assert conflict.uncertain == [("amount", "conflict")] and conflict.outcome == "review"


def test_independent_evidence_never_counts_absent_values_or_hides_duplicate_conflicts() -> None:
    spec = JoinSpec(1, "independent_evidence", ("amount",))
    empty = settle(spec, [_r("a", "amount", lineage="L1"), _r("b", "amount", lineage="L2", value=" ")])
    assert empty.missing == ["amount"] and empty.accepted == [] and empty.outcome == "review"
    assert empty.uncertain == [("amount", "no_comparable_text")]
    results = [
        _r(i, "amount", lineage=k, value=v)
        for i, k, v in (("a", "L1", "100"), ("b", "L1", "900"), ("c", "L2", "100"))
    ]
    conflict = settle(spec, results)
    assert conflict == settle(spec, reversed(results))
    assert conflict.uncertain == [("amount", "conflict")] and conflict.accepted == []
    with pytest.raises(ValueError, match="duplicate optional"):
        JoinSpec(1, "independent_evidence", (), ("amount", "amount"))


def test_structural_and_optional_joins() -> None:
    s = JoinSpec(1, "structural_continuation", ("edge:t1@0->1",), ("edge:t2@1->2",))
    rep = settle(s, [_r("a", "edge:t1@0->1"), _r("b", "edge:t2@1->2", "candidate")])
    assert rep.accepted == ["edge:t1@0->1"] and rep.uncertain == [("edge:t2@1->2", "candidate")]
    assert rep.outcome == "unresolved"
    o = JoinSpec(1, "optional_enrichment", ("doc",), ("summary",))
    assert settle(o, [_r("a", "doc")]).outcome == "degraded"


def test_spec_rejects_overlapping_or_unknown() -> None:
    with pytest.raises(ValueError):
        JoinSpec(1, "all_required", P, (P[0],))
    with pytest.raises(ValueError):
        JoinSpec(1, "majority_vote", P)  # type: ignore[arg-type]


_branch = st.builds(
    BranchResult,
    result_id=st.text("abcdef", min_size=1, max_size=4),
    target=st.sampled_from([*P, "physical_page:2", "opt"]),
    status=st.sampled_from(["ok", "blank", "failed", "timeout"]),
    at=st.floats(0, 20),
    committed=st.booleans(),
    lease_ok=st.booleans(),
    lineage=st.sampled_from([None, "L1", "L2"]),
    value=st.sampled_from([None, "1", "2"]),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(_branch, max_size=12, unique_by=lambda r: r.result_id), st.randoms(use_true_random=False))
def test_join_report_is_independent_of_arrival_order(results, rnd) -> None:  # type: ignore[no-untyped-def]
    for kind in ("all_required", "independent_evidence", "structural_continuation", "optional_enrichment"):
        spec = JoinSpec(3, kind, P, ("opt",), deadline_at=15.0)  # type: ignore[arg-type]
        shuffled = list(results)
        rnd.shuffle(shuffled)
        assert settle(spec, results).to_json() == settle(spec, shuffled).to_json()


# ---------------------------------------------------------------- plans


def _plan() -> PlanRevision:
    return compile_default_plan("job1", ["FIXTURE"], 5)


def _delta(plan: PlanRevision, target: str = "page:1", fp: str = "f1", **kw) -> Delta:  # type: ignore[no-untyped-def]
    base = dict(
        base_plan_revision=plan.revision,
        triggering_result_id="wi_verify",
        target_scope=target,
        action_type="repair",
        input_fingerprint=fp,
        proposed_budget=6,
        reason_code="COVERAGE_GAP",
        depends_on=("verify",),
    )
    return Delta(**{**base, **kw})  # type: ignore[arg-type]


def test_default_plan_is_valid_roundtrips_and_pins_joins() -> None:
    p = _plan()
    assert p.pattern == "deterministic_sequence" and p.parent_revision is None
    assert {(j.node_id, j.kind) for j in p.join_rules} == {
        ("reconcile", "all_required"),
        ("reconcile", "independent_evidence"),
    }
    again = PlanRevision.from_json(p.to_json())
    assert again == p and again.digest == p.digest


def test_legacy_plan_json_without_new_fields_still_loads() -> None:
    legacy = {k: v for k, v in _plan().to_json().items() if k in ("job_id", "revision", "engines", "nodes")}
    p = PlanRevision.from_json(legacy)
    assert p.join_rules == () and p.pattern == "deterministic_sequence"


def test_successor_appends_without_touching_earlier_nodes() -> None:
    p1 = _plan()
    p2 = append_successor(p1, _delta(p1))
    assert p2.revision == 2 and p2.parent_revision == 1 and p2.reason_code == "COVERAGE_GAP"
    assert p2.nodes[: len(p1.nodes)] == p1.nodes and len(p2.nodes) == len(p1.nodes) + 1
    assert p2.nodes[-1].required is False and p2.nodes[-1].depends_on == ("verify",)
    assert PlanRevision.from_json(p2.to_json()) == p2


def test_successor_guards() -> None:
    p1 = _plan()
    p2 = append_successor(p1, _delta(p1))
    with pytest.raises(InvalidPlan, match="STALE_BASE"):
        append_successor(p2, _delta(p1, fp="f2"))
    with pytest.raises(InvalidPlan, match="DUPLICATE_DELTA"):
        append_successor(p2, _delta(p2))
    p = p2
    for i in range(MAX_REPLANS - 1):
        p = append_successor(p, _delta(p, fp=f"g{i}"))
    with pytest.raises(InvalidPlan, match="REPLAN_LIMIT"):
        append_successor(p, _delta(p, fp="again"))
    with pytest.raises(InvalidPlan, match="unregistered action"):
        append_successor(p1, _delta(p1, action_type="shell"))
    with pytest.raises(InvalidPlan, match="budget"):
        append_successor(p1, _delta(p1, proposed_budget=10_000))
    with pytest.raises(InvalidPlan, match="unknown dependency"):
        append_successor(p1, _delta(p1, depends_on=("nope",)))
    with pytest.raises(InvalidPlan, match="exceeds job budget"):
        append_successor(p1, _delta(p1), budget_units=1)


def test_validation_rejects_bad_pattern_join_and_parent() -> None:
    import dataclasses

    p = _plan()
    with pytest.raises(InvalidPlan, match="pattern"):
        validate_plan(dataclasses.replace(p, pattern="free_chat"))
    bad_join = dataclasses.replace(p.join_rules[0], node_id="ghost")
    with pytest.raises(InvalidPlan, match="join on unknown node"):
        validate_plan(dataclasses.replace(p, join_rules=(bad_join,)))
    with pytest.raises(InvalidPlan, match="successor"):
        validate_plan(dataclasses.replace(p, revision=3, parent_revision=1))


def test_parallel_width_is_two_with_sequential_third() -> None:
    assert waves(["A", "B", "C"]) == [["A", "B"], ["C"]]
    assert waves(["A"]) == [["A"]] and waves([]) == []


# ---------------------------------------------------------------- through the pipeline


@pytest.mark.integration
def test_reconcile_publishes_page_join_with_frozen_targets(tmp_path: Path) -> None:
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(fail_pages={1}))
    app = _make_app(ctx)
    res = app.submit(generate(5, pages=2), "k")
    for _ in range(40):  # the failed page first gets one delayed successor (FR-38.2)
        ctx.runner().run_until_idle()
        with ctx.db.tenant_session(app.a.scope) as s:
            if s.execute(select(Job.status).where(Job.id == res.job_id)).scalar_one() != "running":
                break
        time.sleep(0.1)
    joins = {j["join_kind"]: j for j in _result(app, res.job_id, "reconcile")["joins"]}
    pages = joins["all_required"]
    assert pages["required_targets"] == list(P)
    assert pages["accepted"] == [P[0]] and pages["missing"] == [P[1]] and pages["outcome"] == "partial"
    ev = joins["independent_evidence"]
    assert ev["used_lineages"]["page_text:0"] == ["fixture"]
    assert {"target": "page_text:0", "reason": "single_lineage"} in ev["uncertain"]
    assert _result(app, res.job_id, "recognize")["routes"]["0"]["waves"] == [["FIXTURE"]]


def test_retry_scope_long_page_list_and_invalid_targets() -> None:
    from dataclasses import replace

    from omniocr.agent_runtime.planner import RetryTarget

    plan = compile_default_plan("job1", ["FIXTURE"], 150)
    targets = tuple(RetryTarget(i, "FIXTURE", "ENGINE_UNAVAILABLE") for i in range(150))
    d = _delta(
        plan,
        "pages:" + ",".join(str(i) for i in range(150)),
        action_type="recognize",
        proposed_budget=750,
        reason_code="PAGE_UNRECOGNIZED_TRANSIENT",
        depends_on=("recognize",),
        retry_targets=targets,
    )
    nxt = append_successor(plan, d)
    assert len(d.node_id) < 80 and nxt.delta_for(d.node_id) == d
    assert PlanRevision.from_json(nxt.to_json()) == nxt
    assert "retry_targets" not in _delta(plan).to_json()
    for bad in (
        targets[1],
        replace(targets[0], engine="E09"),
        replace(targets[0], reason="UNKNOWN_DELIVERY"),
    ):
        with pytest.raises(InvalidPlan, match="invalid OCR retry"):
            append_successor(plan, replace(d, retry_targets=(bad, *targets[1:])))
