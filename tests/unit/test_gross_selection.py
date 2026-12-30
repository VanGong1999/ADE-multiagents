"""Corroboration requires two complete page readings and a bound crop."""

from types import SimpleNamespace

import pytest
from tests.unit.test_amount_pair import IDS, sample
from tests.unit.test_gross_readings import AMOUNT, HEADER, NET, ROI

from omniocr.agent_runtime.retrieve import EvidenceQuery, retrieve
from omniocr.repair.mobile_band import price_reading
from omniocr.review.gross_readings import compare_gross
from omniocr.review.gross_selection import corroborated, gross_selection, selected_gross


def fixture():
    bundle = sample(HEADER.replace("叁", "参"), AMOUNT + NET)
    bundle["repair"] = {"price_bands": [ROI.copy()]}
    doc = bundle["document"]
    rows = doc["pages"][0]["atoms"]
    lines = [HEADER, AMOUNT + NET]
    boxes = [a["polygon"] for a in rows]
    matrix, pin = compare_gross(doc, rows, ROI, lines, boxes)
    band = price_reading(lines, boxes)
    return bundle, matrix, band, lines, pin


@pytest.mark.parametrize(
    "change",
    [
        "clean",
        "missing",
        "same_engine",
        "wrong_symbol",
        "wrong_section",
        "wrong_digit",
        "wrong_words",
        "first",
        "rate",
        "currency",
        "wrong_crop",
        "digits_gap",
        "extra_decimal",
        "tax_conflict",
        "words_conflict",
        "unreadable",
    ],
)
def test_verification_is_not_a_mobile_self_vote(change):
    _, matrix, band, lines, _ = fixture()
    rows = matrix["readings"]
    if change == "missing":
        rows.pop(0)
    if change == "same_engine":
        rows[0]["engine"] = "E10"
    if change == "wrong_symbol":
        rows[0]["marker_unclear"] = True
    if change == "wrong_section":
        rows[0]["section_unclear"] = True
    if change == "wrong_digit":
        rows[1]["digits"] = "123,457.00"
    if change == "wrong_words":
        rows[2]["words"] = "壹拾万元整"
    if change == "first":
        band["first_read"] = {"status": "mismatch"}
    if change == "rate":
        lines[-1] += "/月"
    if change == "currency":
        lines.append("美元")
    if change == "wrong_crop":
        matrix["crop_line"] = 1
    if change == "digits_gap":
        rows[0]["digits"] = "123, 456.00"
    if change == "extra_decimal":
        rows[0]["digits"] = "123.456.00"
    if change == "tax_conflict":
        band["tax_status"] = "mismatch"
    if change == "words_conflict":
        rows[0]["words_conflict"] = True
    if change == "unreadable":
        rows[2]["words_unreadable"] = True
    assert corroborated(matrix, band, lines) == (change == "clean")


@pytest.mark.parametrize(
    "change",
    [
        "good",
        "swapped",
        "unobserved",
        "no_band",
        "purged",
        "scope",
        "geometry",
        "attempt",
        "different_value",
        "wrong_version",
        "multiple_totals",
        "split",
        "source",
        "missing_candidate",
        "foreign",
        "extra_band",
        "hidden",
        "extra_tax",
    ],
)
def test_replay_of_bound_original(change):
    bundle, _, _, _, pin = fixture()
    proof = gross_selection(bundle, IDS, pin)
    observed = retrieve(bundle, EvidenceQuery(required=IDS))
    receipt = SimpleNamespace(
        coverage=dict(required=list(IDS), complete=True, selection_version=3, price_band_digest=pin),
        purged_at=None,
        handles=observed.handles(),
        digest=proof.digest,
    )
    doc = bundle["document"]
    rows = doc["pages"][0]["atoms"]
    if change == "swapped":
        receipt.coverage["required"].reverse()
    if change == "unobserved":
        receipt.handles.pop()
    if change == "no_band":
        receipt.coverage.pop("price_band_digest")
    if change == "purged":
        receipt.purged_at = True
    if change == "geometry":
        rows[1]["polygon"][0][0] += 3
    if change == "attempt":
        doc["candidates"][0]["attempt_id"] = "other"
    if change == "wrong_version":
        receipt.coverage["selection_version"] = 1
    if change == "multiple_totals":
        rows.append(dict(rows[0], atom_id="extra"))
    if change == "split":
        bundle["split"] = {"source_revision": 1}
    if change == "source":
        doc["text"] += "x"
        doc["text"] = "X" + doc["text"][1:]
    if change == "missing_candidate":
        doc["candidates"].pop()
    if change == "foreign":
        bundle["fields"][0]["unit"] = "USD"
    if change == "extra_band":
        bundle["repair"]["price_bands"].append(ROI)
    if change == "hidden":
        bundle["page_artifacts"].clear()
    if change == "extra_tax":
        doc["candidates"][2]["text"] += "，税额为120元"
    if change == "extra_tax":
        assert not gross_selection(bundle, IDS, pin)
    result = selected_gross(
        bundle,
        receipt,
        "123457.00" if change == "different_value" else "123456.00",
        pages={1} if change == "scope" else None,
    )
    assert bool(result) == (change == "good")
    if result:
        assert result.view["raw"] == "123,456.00"
        assert result.clause["atom_id"] == "a" and result.citation["atom_id"] == "b"
