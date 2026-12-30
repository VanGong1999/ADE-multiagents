"""Scope, geometry and two-row OCR provenance for malformed primary fields."""

from copy import deepcopy

import pytest
from tests.unit.test_amount_pair import sample

from omniocr.review.clues import located_price_check


def document():
    return sample(
        "4.5 本合同价格为人民币（大写）叁万零壹元整（￥30,0",
        "01）（含税），其中，不含税人民币贰万",
    )


@pytest.mark.parametrize(
    "case",
    [
        "page",
        "other",
        "band_scope",
        "absent",
        "split",
        "competing",
        "column",
        "other_block",
        "approximate",
        "order",
        "intervening",
        "qualifier",
        "missing_figure",
        "broken_words",
        "wrong_page",
    ],
)
def test_excludes_out_of_scope_and_ambiguous_rows(case):
    bundle = document()
    lines = bundle["document"]["pages"][0]["atoms"]
    first, last = lines
    if case == "absent":
        bundle["page_artifacts"] = {}
    if case == "split":
        bundle["split"] = {"ranges": [{"index": 0}]}
    if case == "competing":
        lines.extend(
            [{**r, "reading_order": i + 2, "atom_id": "extra" + str(i)} for i, r in enumerate(lines[:])]
        )
    if case == "column":
        last["polygon"] = [[x + 760, y] for x, y in last["polygon"]]
    if case == "other_block":
        last["parent_id"] = "another"
    if case == "approximate":
        first["localization"] = "approximate"
    if case == "order":
        last["reading_order"] = first["reading_order"]
    if case == "intervening":
        last["reading_order"] = 2
        lines.append({**first, "text": "其他条款", "atom_id": "extra", "reading_order": 1})
    if case == "qualifier":
        first["text"] = first["text"].replace("本合同价格", "预付款")
    if case == "missing_figure":
        last["text"] = last["text"][1:]
    if case == "broken_words":
        first["text"] = first["text"].replace("叁", "参")
    if case == "wrong_page":
        last["page_index"] = 4
    primary = "outside" if case in ("other", "band_scope") else "a"
    assert (
        located_price_check(
            bundle,
            primary,
            {"a"} if case == "band_scope" else set(),
            {5} if case in ("band_scope", "page") else {0},
        )
        is None
    )


@pytest.mark.parametrize(
    "change", ["reread", "raw", "text", "position", "id", "version", "parent", "attempt", "truncated"]
)
def test_do_not_advertise_unverified_shared_observations(change):
    bundle = document()
    doc = bundle["document"]
    original = deepcopy(doc)
    row = doc["candidates"][-1]
    if change == "reread":
        row["repair_accepted"] = True
    if change == "raw":
        row["raw_artifact_id"] = None
    if change == "text":
        row["text"] = row["text"].replace("01", "02")
    if change == "position":
        row["polygon"] = [[x + 900, y] for x, y in row["polygon"]]
    if change == "id":
        row["candidate_id"] = "bad-id"
    if change == "version":
        for candidate in doc["candidates"][-2:]:
            candidate["engine_version"] = "other"
    if change == "parent":
        row["page_index"] = 8
    if change == "attempt":
        for candidate in doc["candidates"][-2:]:
            candidate["attempt_id"] = "different"
    if change == "truncated":
        doc["candidates"].pop()
    check = located_price_check(bundle, "unrelated", {"a"}, {0})
    assert check and check[2]["page_sources"] == []
    assert check[2]["status"] == "match" and "selectable" not in check[2]
    assert doc["pages"] == original["pages"]


def test_decimal_fragment_disagreement_is_also_visible_without_a_draft():
    bundle = sample(last="16.00）（含税）")
    head, tail, check = located_price_check(bundle, "b", set(), {0})
    assert [head, tail] == ["a", "b"] and check["next_atom"] == tail
    assert check["status"] == "mismatch" and check["page_sources"] == ["E09", "E10"]
    assert not {"value", "selectable", "normalized"} & check.keys()
