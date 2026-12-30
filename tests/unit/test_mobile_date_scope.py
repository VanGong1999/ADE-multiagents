"""Only an independently cited day on a permitted page justifies an extra local read."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA

from omniocr.domain.ir import Candidate
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider
from omniocr.repair.diagnose import mobile_date_regions


@pytest.mark.parametrize(
    "case",
    [
        "valid",
        "stale",
        "document",
        "stream",
        "sha",
        "span",
        "unexpected_page",
        "same",
        "missing",
        "no_conflict",
        "other_atom",
        "altered_raw",
        "outside",
        "month",
    ],
)
def test_recheck_requires_bound_day(case):
    lines = ["签约日期：2027年9月12日", "签约日期：2027年9月18日", "签约日期：2027年9月19日"]
    if case == "month":
        lines[1] = "签约日期：2027年9月"
    rev = Builder([[line] for line in lines]).build()
    for page in rev.pages:
        atom = next(a for a in page.atoms if a.kind == "line")
        cid = "c" + str(page.page_index)
        atom.candidate_ids.append(cid)
        rev.candidates.append(
            Candidate(
                candidate_id=cid,
                engine_id="E10",
                engine_version="test",
                attempt_id="test",
                page_index=page.page_index,
                granularity="line",
                text=atom.text,
                polygon=atom.polygon,
                localization="native",
            )
        )
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    f = next(field for field in result.fields if field["name"] == "sign_date")
    ids = {e["atom_id"] for e in f["evidence"]}
    eligible = {0, 1}
    if case == "valid":
        eligible.add(2)
    alt = f["alternatives"][0]
    ref = alt["citation"]
    if case == "outside":
        eligible.remove(1)
    if case == "stale":
        ref["revision"] = 99
    if case == "document":
        ref["document_id"] = "other"
    if case == "stream":
        ref["text_stream_id"] = "other"
    if case == "sha":
        ref["source_sha256"] = "1" * 64
    if case == "span":
        ref["text_span"] = [0]
    if case == "unexpected_page":
        ref["page_index"] = 0
    if case == "same":
        alt["value"] = f["normalized"]
    if case == "missing":
        alt.pop("citation")
    if case == "no_conflict":
        f["reasons"] = []
    if case == "other_atom":
        ref["atom_id"] = "other"
    if case == "altered_raw":
        alt["raw"] = "other"
    expected = [0, 1] if case == "valid" else [0]
    assert [d.page_index for d in mobile_date_regions(rev, eligible, ids, f)] == expected
