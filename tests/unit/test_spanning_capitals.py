"""Two literal uppercase spans may check only one fully printed gross number."""

from __future__ import annotations

import pytest
from tests.unit.test_contract_names import fields

from omniocr.extraction.contract_price import spanning_capitals

ROLE = "2.1.3 本合同价格（技术服务费用）为人民币（大写）"
UPPER = "壹万贰仟叁佰肆拾伍元陆角柒分"
NUMBER = "（￥12,345.67元）（含税）"
NET = "。其中不含税价格人民币（大写）壹万"


@pytest.mark.parametrize("cut", [2, 6, 9, 10, 12])
def test_two_adjacent_literals_check_exact_digits(cut: int) -> None:
    a, b = ROLE + UPPER[:cut], UPPER[cut:] + NUMBER + NET
    f = fields(a, b)["amount"]
    assert f["normalized"] == "12345.67" and f["raw"] == "￥12,345.67元", f
    check = f["cny_check"]
    assert check["version"] == 2 and check["status"] == "match"
    assert check["raw"] == UPPER[:cut] and check["continuation"]["raw"] == UPPER[cut:]
    assert check["computed"] == f["normalized"]
    assert f["disposition"] == "needs_review" and {"CNY_WORDS_WRAPPED", "CNY_NET_CONTINUATION"} <= set(
        f["reasons"]
    )
    refs = [check["citation"], check["continuation"]["citation"], f["evidence"][0]]
    assert all(
        left["text_span"][1] <= right["text_span"][0] for left, right in zip(refs, refs[1:], strict=False)
    )


def test_conflicting_words_cannot_validate_a_figure() -> None:
    f = fields(ROLE + UPPER[:-3], UPPER[-3:] + NUMBER.replace("345", "355"))["amount"]
    assert f["cny_check"]["status"] == "mismatch" and f["normalized"] is None
    assert "CNY_WORDS_MISMATCH" in f["reasons"]


@pytest.mark.parametrize("lead", ["首期付款", "其中不含税", "合同价格（暂定）", "保证金", "技术服务费单价"])
def test_wrong_role_is_not_a_payment_total(lead: str) -> None:
    assert spanning_capitals(lead + "为人民币（大写）" + UPPER[:5], UPPER[5:] + NUMBER) is None


def test_printed_title_does_not_conflict_with_literal_amount():
    f = fields("金额核对 / 跨行原文", ROLE + UPPER[:9], UPPER[9:] + NUMBER)["amount"]
    assert f["normalized"] == "12345.67" and "FIELD_CONFLICT" not in f["reasons"]
    assert not f.get("alternatives")


@pytest.mark.parametrize("variant", ["same", "changed", "doubled"])
def test_hd_pair_stops_at_separate_net_clause(variant):
    from omniocr.repair.mobile_band import price_reading

    digits = {"same": NUMBER, "changed": NUMBER.replace("345", "355"), "doubled": NUMBER.replace(",", ".")}[
        variant
    ]
    rows = ["2.1 合同价格", ROLE + UPPER[:9], UPPER[9:] + digits + NET, "元整（￥10,000.00元），税率另列"]
    proof = price_reading(rows)
    assert proof and proof["computed"] == "12345.67"
    assert proof["status"] == {"same": "match", "changed": "mismatch", "doubled": "ambiguous"}[variant]
    assert "10,000" not in proof["digits"]
    if variant != "doubled":
        assert proof["words"] == UPPER[:9] + "\n" + UPPER[9:] and proof["role"] == "gross"


@pytest.mark.parametrize("cut", [0, 1, 2])
def test_uncertain_group_is_displayed_without_numeric_repair(cut):
    from omniocr.extraction.grouped_price import damaged_group
    from omniocr.repair.mobile_band import price_reading
    from omniocr.review.clues import split_comparison

    digits = "345.67"
    first = ROLE + UPPER + "（￥12." + digits[:cut]
    second = digits[cut:] + "）（含税），本合同价格包括相关服务"
    assert split_comparison(first, second) is None
    shown = damaged_group(first, second)
    assert shown and shown["status"] == "ambiguous" and shown["computed"] == "12345.67"
    assert shown["head"] == "￥12." + digits[:cut] and shown["tail"] == digits[cut:]
    assert not set(shown).intersection({"raw", "normalized", "value"})
    proof = price_reading([first, second])
    assert proof and proof["digits"] == "12." + digits[:cut] + "\n" + digits[cut:] and "role" not in proof
    assert fields(first, second)["amount"]["normalized"] is None


@pytest.mark.parametrize(
    "tail", ["5.67）（含税）", "45.67）（不含税）", "45.67）（含税）至期末", "45.67）（含税），另付定金"]
)
def test_uncertain_group_rejects_truncated_or_qualified_figure(tail):
    from omniocr.extraction.grouped_price import damaged_group

    assert damaged_group(ROLE + UPPER + "（￥12.3", tail) is None


@pytest.mark.parametrize(
    "case",
    [
        "reverse",
        "forward",
        "far",
        "overlap",
        "extra",
        "other",
        "nocurrency",
        "incomplete",
        "missing",
        "wrong_column",
        "empty",
    ],
)
def test_physical_tax_suffix_is_not_a_second_vote(case):
    from omniocr.repair.mobile_band import price_reading

    def box(x, y, w):
        return [[x, y], [x + w, y], [x + w, y + 20], [x, y + 20]]

    digit = UPPER[9:] + NUMBER[:-4]
    rows = [ROLE + UPPER[:9], "（含税）" + NET, digit]
    polygons = [box(20, 0, 700), box(335, 33, 400), box(20, 35, 310)]
    if case == "forward":
        rows[1:] = rows[1:][::-1]
        polygons[1:] = polygons[1:][::-1]
    if case == "far":
        polygons[1] = box(540, 33, 400)
    if case == "wrong_column":
        polygons[0] = box(500, 0, 700)
    if case == "overlap":
        polygons[1] = box(250, 35, 400)
    if case == "extra":
        rows.append("其他")
        polygons.append(box(300, 35, 28))
    if case == "other":
        rows[1] = "（不含税）" + NET
    if case == "nocurrency":
        rows[2] = digit.replace("￥", "")
    if case == "incomplete":
        rows[2] = digit[:-1]
    if case == "missing":
        polygons = []
    if case == "empty":
        polygons[0] = []
    original = rows[:]
    value = price_reading(rows, polygons)
    assert rows == original
    if case in ("reverse", "forward"):
        assert value and value["status"] == "match" and value["aligned"] == "tax_suffix"
        assert value["digits"] == "12,345.67" and "normalized" not in value
    else:
        assert not value or value["status"] == "region_only"


@pytest.mark.parametrize(
    "case", ["same", "different", "unseen", "mobile", "other_section", "wrong_block", "unobserved", "net"]
)
def test_dual_grouped_cross_check(case):
    from omniocr.review.clues import compare_price_line

    a = ROLE + UPPER + "（￥12,3"
    b = "45.67元）（含税）"
    atoms = [
        dict(
            atom_id=str(i),
            kind="line",
            parent_id="b",
            text=t,
            page_index=0,
            localization="native",
            reading_order=i,
            candidate_ids=[str(i)],
            polygon=[[0, y], [200, y], [200, y + 20], [0, y + 20]],
        )
        for i, (t, y) in enumerate([(a, 10), (b, 35)])
    ]
    if case == "different":
        atoms[1]["text"] = b.replace("45", "46")
    if case == "net":
        atoms[1]["text"] = b.replace("含税", "不含税")
    if case == "wrong_block":
        atoms[1]["parent_id"] = "c"
    candidates = [
        dict(
            candidate_id=atom["atom_id"], engine_id="E09", page_index=0, granularity="line", text=atom["text"]
        )
        for atom in atoms
    ]
    if case == "mobile":
        candidates[0]["engine_id"] = "E10"
    if case == "unobserved":
        candidates[1]["text"] = "other"
    doc = {"pages": [{"page_index": 0, "atoms": atoms}], "candidates": candidates}
    region = {"engine": "E10", "page_index": 0, "roi": [0, 0, 400, 100], "atom_id": "0"}
    band = [a if case != "other_section" else a.replace("2.1.3", "2.1.4"), b]
    result = compare_price_line(doc, atoms[:1] if case == "unseen" else atoms, region, "12,3\n45.67", band)
    if case in ("same", "different"):
        assert result and result["status"] == result["words_status"] == (
            "match" if case == "same" else "mismatch"
        )
        assert result["start_atom"] == "0" and result["atom_id"] == "1"
    else:
        assert result is None


def test_ambiguous_multiple_row_pairs_have_no_markers():
    from omniocr.repair.mobile_band import numeric_lines

    rows = ["（￥12.3", "45.67）（含税）"]
    assert numeric_lines(rows, "12.3\n45.67") == [1, 2]
    assert numeric_lines(rows * 2, "12.3\n45.67") == []
    assert numeric_lines(rows, "12,3\n45.67") == []
    assert numeric_lines(rows, "12.3\n5.67") == []


@pytest.mark.parametrize(
    "variant", ["other_column", "too_low", "same_top", "malformed", "currency_after", "overlap_ok"]
)
def test_hd_strict_neighbor(variant):
    from omniocr.repair.mobile_band import price_reading

    rows = [ROLE + UPPER[:9], UPPER[9:] + NUMBER]

    def rect(x, y):
        return [[x, y], [x + 500, y], [x + 500, y + 20], [x, y + 20]]

    polygons = [rect(10, 10), rect(10, 36)]
    if variant == "other_column":
        polygons[1] = rect(510, 37)
    if variant == "too_low":
        polygons[1] = rect(12, 80)
    if variant == "same_top":
        polygons[1] = rect(12, 10)
    if variant == "malformed":
        polygons[1] = rect(12, float("nan"))
    if variant == "currency_after":
        rows.append("（￥99.00）")
        polygons.append(rect(12, 65))
    value = price_reading(rows, polygons)
    if variant == "overlap_ok":
        assert value and value["status"] == "match"
    else:
        assert not value or value["status"] == "region_only"
