from copy import deepcopy

import pytest
from tools.bench_reconcile import workload

from omniocr.agent_runtime.joins import BranchResult, JoinSpec, settle
from omniocr.pipeline.runner import reconcile


@pytest.mark.parametrize("status", ["not_applicable", "blank"])
def test_no_blank_text_vote_even_when_adapter_carried_a_value(status):
    spec = JoinSpec(1, "independent_evidence", ("total",))
    a = BranchResult("first", "total", "ok", 1, lineage="E09", value="1.00")
    b = BranchResult("second", "total", status, 2, lineage="E02", value="1.00")
    result = settle(spec, [b, a])
    assert result.outcome == "review" and result.used_lineages == {"total": ["E09"]}


@pytest.mark.parametrize("change", ["engine_id", "attempt_id", "page_index"])
def test_word_cannot_join_a_foreign_line(change):
    render, recog, candidates = workload(2)
    extra = deepcopy(candidates[1])
    extra["candidate_id"] = "foreign"
    extra[change] = {"engine_id": "E02", "attempt_id": "other", "page_index": 1}[change]
    candidates.insert(1, extra)
    revision = reconcile("test", render, recog, candidates, ["E09", "E02"])
    assert len(revision.candidates) == len(candidates)
    for page in revision.pages:
        words = [a for a in page.atoms if a.kind == "word"]
        assert len(words) == 24 * 6
        assert all("foreign" not in w.candidate_ids for w in words)
        for atom in page.atoms:
            assert revision.text[slice(*atom.text_span)] == atom.text
