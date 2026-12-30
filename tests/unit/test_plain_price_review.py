"""Consistent physical references, no inferred punctuation and no crop self-voting."""

from copy import deepcopy
from types import SimpleNamespace as NS

import pytest
from tests.unit.extraction_helpers import box
from tests.unit.test_amount_pair import IDS, sample
from tests.unit.test_contract_names import fields

from omniocr.extraction.grouped_price import wrapped_rows
from omniocr.repair.diagnose import mobile_regions
from omniocr.repair.mobile_band import numeric_lines, price_reading, valid_roi
from omniocr.review.amount_pair import amount_pair, band_agrees
from omniocr.review.gross_readings import compare_gross

HEAD = "4.6 本合同价格为人民币（大写）叁拾玖万捌仟柒佰壹拾伍元"
END = "）（含税）。"
REGION = dict(engine="E10", page_index=0, roi=[0, 0, 640, 109], atom_id="a", candidate_ids=["crop1", "crop2"])


def scan(lines):
    b = sample(*lines)
    b["repair"] = {"price_bands": [deepcopy(REGION)]}
    rows = b["document"]["pages"][0]["atoms"]
    boxes = [r["polygon"] for r in rows]
    check = price_reading(lines, boxes)
    comparison = compare_gross(b["document"], rows, REGION, lines, boxes)
    return b, {**check, "engine": "E10", "comparison_rows": comparison[0] if comparison else {}}


@pytest.mark.parametrize(
    "mark,decimal", [("整", ""), ("柒角正", ".70"), ("零肆分", "．04"), ("陆角叁分", ".63")]
)
@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_different_breaks(mark, decimal, n):
    left, right = "398715"[:n], "398715"[n:] + decimal
    lines = [HEAD + mark + "（￥" + left, right + END]
    b, band = scan(lines)
    assert band["digits"] == left + "\n" + right and band["status"] == "match"
    assert fields(*lines)["amount"]["normalized"] is None
    pair = amount_pair(b, IDS, "pinned")
    assert pair and pair.view["verification"] == "cross_checked"
    assert band_agrees(band, pair) and not band_agrees(None, pair)
    assert pair.view["value"] == "398715" + (decimal.replace("．", ".") or ".00")
    for ref, want in zip(pair.figures, ["￥" + left, right], strict=True):
        assert b["document"]["text"][slice(*ref["text_span"])] == want


@pytest.mark.parametrize(
    "problem",
    [
        "one_source",
        "shared_attempt",
        "same_raw",
        "missing_pin",
        "same_crop",
        "cross_page",
        "duplicate",
        "merged",
        "unavailable",
        "extra_currency",
        "other_record",
        "stale",
    ],
)
def test_ungrouped_origins(problem):
    lines = [HEAD + "整（￥398", "715" + END]
    b, _ = scan(lines)
    doc = b["document"]
    candidates = doc["candidates"]
    rows = doc["pages"][0]["atoms"]
    if problem == "one_source":
        for r in rows:
            r["candidate_ids"].pop()
    if problem == "same_raw":
        for c in candidates:
            c["raw_artifact_id"] = "shared"
    if problem == "shared_attempt":
        for c in candidates:
            c["attempt_id"] = "shared"
    if problem == "same_crop":
        b["repair"]["price_bands"][0]["candidate_ids"] = ["E100", "E101"]
    if problem == "cross_page":
        b["repair"]["price_bands"][0]["page_index"] = 1
    if problem == "duplicate":
        candidates.append(deepcopy(candidates[0]))
    if problem == "merged":
        rows.append({**rows[0], "atom_id": "z", "text": "other", "reading_order": 7})
    if problem == "unavailable":
        candidates[-1]["localization"] = "unavailable"
    if problem == "extra_currency":
        candidates[0]["text"] += "美元"
    if problem == "other_record":
        b["split"] = {"ranges": [{}]}
    if problem == "stale":
        doc["text"] = " " + doc["text"]
    assert amount_pair(b, IDS, None if problem == "missing_pin" else "verified") is None


@pytest.mark.parametrize(
    "problem",
    [
        "partial",
        "other_row",
        "duplicate",
        "no_e09",
        "different",
        "move_break",
        "uncertain",
        "marker",
        "words",
        "changed",
        "tax",
        "no_crop",
    ],
)
def test_matrix_or_crop_change_cannot_validate_a_pair(problem):
    lines = [HEAD + "零贰分（￥39", "8715.02" + END]
    b, band = scan(lines)
    proof = amount_pair(b, IDS, "pin")
    assert proof
    matrix = band["comparison_rows"]
    rows = matrix["readings"]
    if problem == "partial":
        matrix["status"] = "incomplete"
    if problem == "other_row":
        matrix["atom_id"] = "elsewhere"
    if problem == "duplicate":
        rows.append(rows[-1])
    if problem == "no_e09":
        rows[0]["engine"] = "E10"
    if problem == "different":
        rows[1]["digits"] = "39\n8715.20"
    if problem == "move_break":
        rows[2]["digits"] = "398\n715.02"
    if problem == "uncertain":
        rows[0]["section_unclear"] = True
    if problem == "marker":
        rows[1]["symbol"] = "Y"
    if problem == "words":
        rows[0]["words"] = "叁拾玖万捌仟柒佰壹拾伍元零壹分"
    if problem == "changed":
        band["digits"] = "39\n8715.20"
    if problem == "tax":
        band["tax_status"] = "mismatch"
    if problem == "no_crop":
        rows[-1].pop("regional")
    assert not band_agrees(band, proof)


@pytest.mark.parametrize(
    "tail",
    [
        "815.22）（不含税）",
        "815.2",
        "81.5.22",
        "8 15.22",
        "815.220",
        "815..22",
        "815. 22",
        "8.15.22",
        "815",
        "815.21",
    ],
)
def test_never_fabricate_precision(tail):
    top = HEAD + "贰角贰分（￥398"
    pair = wrapped_rows(top, tail + END)
    assert not pair or pair["status"] != "match"
    assert not amount_pair(sample(top, tail + END), IDS, None)


@pytest.mark.parametrize(
    "layout",
    [
        "open",
        "detached",
        "reversed",
        "far",
        "misaligned",
        "other_column",
        "missing",
        "foreign",
        "digits_gap",
        "incomplete",
    ],
)
def test_tax_marker_locations(layout):
    lines = [HEAD + "整（￥39", "8715）", "（含税"]
    polygons = [box(12, 10, 580, 32), box(13, 39, 96, 60), box(92, 39, 161, 60)]
    if layout == "open":
        lines = [lines[0], lines[1] + lines[2]]
        polygons = polygons[:2]
    if layout == "reversed":
        lines[1:] = lines[1:][::-1]
        polygons[1:] = polygons[1:][::-1]
    if layout == "far":
        polygons[2] = box(400, 39, 470, 60)
    if layout == "misaligned":
        polygons[2] = box(92, 69, 161, 91)
    if layout == "other_column":
        polygons[1] = box(671, 39, 750, 60)
    if layout == "missing":
        lines[2] = "（税"
    if layout == "foreign":
        lines.append("预付美元")
        polygons.append(box(12, 71, 200, 93))
    if layout == "digits_gap":
        lines[1] = "87 15）"
    if layout == "incomplete":
        lines[1] = "8）"
    check = price_reading(lines, polygons)
    assert check["status"] == "region_only" and "role" not in check
    if layout in {"open", "detached", "reversed"}:
        assert check["computed"] == "398715.00" and check["digits"] == "39\n8715"
        expected = {"open": [1, 2], "reversed": [1, 3, 2], "detached": [1, 2, 3]}
        assert numeric_lines(lines, check["digits"], polygons) == expected[layout]
    else:
        assert "digits" not in check


@pytest.mark.parametrize(
    "case",
    [
        "adjust",
        "within",
        "wrong_column",
        "other_block",
        "off_page",
        "far",
        "wrong_label",
        "wrong_page",
        "bad_candidate",
    ],
)
def test_region_shift_retains_original_budget_and_alignment(case):
    head = HEAD + "整（￥398"
    end = "715" + END
    if case == "wrong_label":
        end = "715）（不含税）"
    y = 590 if case == "within" else 648
    if case == "far":
        y = 745
    x = 1300 if case == "wrong_column" else 45
    atoms = []
    candidates = []
    for i, (text, polygon) in enumerate([(head, box(45, 475, 1100, 540)), (end, box(x, y, x + 355, y + 66))]):
        key = str(i)
        atoms.append(
            NS(
                atom_id=key,
                parent_id="other" if i and case == "other_block" else "block",
                polygon=polygon,
                kind="line",
                text=text,
                text_span=[1, 3],
                localization="native",
                candidate_ids=[key],
                reading_order=i,
            )
        )
        bottom = 1000 if case == "off_page" else y + 85
        peer = box(x, y + 3, x + 356, bottom) if i else polygon
        if case == "bad_candidate":
            peer = box(x + 310, y, x + 640, y + 85)
        candidates.append(
            NS(
                candidate_id=key,
                engine_id="E09",
                granularity="line",
                page_index=1 if case == "wrong_page" else 0,
                localization="native",
                polygon=peer,
            )
        )
    page = NS(atoms=atoms, width_px=3400, height_px=2150, page_index=0, render_dpi=200)
    [region] = mobile_regions(NS(pages=[page], candidates=candidates), {0}, set(), signing=False)
    rect = list(map(int, region.region))
    assert valid_roi(rect) and rect[3] - rect[1] == 323
    assert rect[1] <= 475 and rect[3] >= 540
    if case == "adjust":
        assert rect[3] >= y + 85
    else:
        assert rect[1] == 399
