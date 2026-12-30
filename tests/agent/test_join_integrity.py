"""Receipt ambiguity and mandatory independent evidence fail closed."""

from dataclasses import replace
from itertools import permutations

import pytest

from omniocr.agent_runtime.joins import BranchResult, JoinSpec, settle

pytestmark = pytest.mark.unit
SPEC = JoinSpec(1, "independent_evidence", ("id",), ("memo",), deadline_at=10)
FIRST = BranchResult("r1", "id", "ok", 1, lineage="source", value="Q1")


@pytest.mark.parametrize("lineage", ["source ", " ", "source"])
def test_required_single_origin_cannot_finish(lineage):
    report = settle(SPEC, [FIRST, replace(FIRST, result_id="r2", lineage=lineage)])
    assert report.outcome == "review"
    assert report.used_lineages["id"] == ["source"]


@pytest.mark.parametrize("at", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_time_cannot_authorize_evidence(at):
    with pytest.raises(ValueError):
        replace(SPEC, deadline_at=at)
    report = settle(SPEC, [FIRST, replace(FIRST, result_id="other", lineage="other", at=at)])
    assert report.rejected == [("other", "invalid_timestamp")] and not report.accepted


@pytest.mark.parametrize("pairs", [(("id", "a"), ("id", "b")), (("other", "x"),), (("id", ""),)])
def test_digest_must_have_one_declared_target(pairs):
    with pytest.raises(ValueError):
        replace(SPEC, input_digests=pairs)


def test_reused_receipt_cannot_multiply_independent_votes_even_out_of_order():
    rows = (FIRST, replace(FIRST, lineage="other"), replace(FIRST, result_id="r3", lineage="third"))
    for order in permutations(rows):
        report = settle(SPEC, order)
        assert report.rejected == [("r1", "result_id_conflict")]
        assert report.used_lineages["id"] == ["third"] and report.outcome == "review"


def test_late_or_stale_replay_cannot_invalidate_accepted_receipts():
    other = replace(FIRST, result_id="other", lineage="second")
    rows = [FIRST, other, replace(FIRST, at=11, value="Q2"), replace(other, lease_ok=False)]
    report = settle(SPEC, rows)
    assert report.accepted == ["id"] and report.outcome == "complete"
    assert report.late == ["r1"] and report.rejected == [("other", "stale_lease")]
