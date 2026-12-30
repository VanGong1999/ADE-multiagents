"""FR-37.6 context policy experiment invariants on a small offline corpus."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import context_eval  # noqa: E402

pytestmark = pytest.mark.integration


def test_context_policies_are_paired_scoped_and_replayable(tmp_path: Path) -> None:
    out = tmp_path / "ctx.json"
    assert context_eval.main(["--docs", "3", "--out", str(out)]) == 0
    r = json.loads(out.read_text(encoding="utf-8"))
    assert r["documents"] == 3 and r["scope"] == "mock"
    for budget, policies in r["policies"].items():
        n = {m["targets"] for m in policies.values()}
        assert len(n) == 1 and n.pop() > 0, budget  # every policy sees the same targets
        for name, m in policies.items():
            assert m["out_of_scope_leaks"] == 0 and m["nondeterministic_assemblies"] == 0, (budget, name)
            assert m["images"] == 0 and not m["assembly_errors"], (budget, name)
        mini, jit, full = policies["minimal"], policies["minimal_jit"], policies["full_window"]
        assert mini["citation_errors"] == 0 and mini["required_group_missing_rate"] == 0
        assert mini["input_tokens_upper_bound"]["sum"] < jit["input_tokens_upper_bound"]["sum"]
        assert jit["input_tokens_upper_bound"]["sum"] < full["input_tokens_upper_bound"]["sum"]
        # the 2- and 6-page documents: evidence outside the task's page scope is denied
        scoped = policies["scoped_jit"]
        assert scoped["permission_denials"] > 0 and scoped["citation_errors"] == scoped["permission_denials"]
    tight = r["policies"]["tight"]["full_window"]
    assert tight["pointers"] + tight["omitted"] > 0
    c = r["compaction"]
    assert c["offloaded"] > 0 and c["protected_offloaded"] == 0
    assert c["rehydrate_missing"] == 0 and c["decision_input_mismatch"] == 0
    assert c["revoked_reported"] + c["changed_reported"] == c["revoked_expected"] > 0
    rp = r["replay"]
    assert rp["reproduced"] > 0 and rp["digest_mismatch"] == rp["not_exactly_reproducible"] == 0
    assert rp["deleted_not_exactly_reproducible"] == rp["reproduced"] and rp["deleted_reproduced"] == 0
    assert "document" not in json.dumps(r["policies"])  # counts only
