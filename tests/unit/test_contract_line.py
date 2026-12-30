"""Reject changes of role, amount, punctuation, sign, and unsupported geometry."""

import pytest

from omniocr.repair.accept import NewLine, accept_party_line
from omniocr.repair.actions import Capabilities, cascade, rank
from omniocr.repair.amount import ambiguous_prefix, inserted_mark, leading_digit_candidate
from omniocr.repair.diagnose import Diagnosis
from omniocr.repair.projection import summary


@pytest.mark.parametrize("glyph", ["L", "l", "I"])
def test_stray_vertical_mark_is_not_a_digit_or_a_currency_rule(glyph):
    original = f"合同总金额：￥ 1{glyph}8,600.00"
    assert ambiguous_prefix(original) and inserted_mark(original) == glyph
    assert leading_digit_candidate(original, "18,600.00")
    assert leading_digit_candidate(original, "18600.00")
    for bad in ["118,600.00", "1,860.00", "18,600.05", "18,60.00", "-18,600.00", "18600", "18600.00元"]:
        assert not leading_digit_candidate(original, bad)
    for bad in [
        "合同编号:半1L8,600.00",
        "金额:-半1L8,600.00",
        "金额:半1L8,6.00",
        "金额:半1L8,600.00元",
        "金额:1L8,600.00",
        "金额:USD1L8,600.00",
        "金额:半1LL8,600.00",
        "金额:半1L8,600.00 2.00",
    ]:
        assert not ambiguous_prefix(bad)
        assert not leading_digit_candidate(bad, "18600.00")


def test_only_a_full_missing_party_at_the_diagnosed_line_can_be_restored():
    box = (20.0, 20.0, 620.0, 70.0)
    crop = (0, 0, 650, 90)

    def verdict(text, region=box, extra=False):
        line = NewLine("c", text, region, "local")
        return accept_party_line(box, crop, [line] * (2 if extra else 1), ["party_b"])

    good = "乙方：远大运输有限公司"
    assert verdict(good).accepted and verdict(good).evidence_change["role"] == "party_b"
    for bad in [
        "甲方：远大运输有限公司",
        "乙万：远大运输有限公司",
        "乙方：远大运输有限公局",
        "乙方代表：远大运输有限公司",
        "乙方：应向远大运输有限公司",
        "乙方：远大运输有限公司 电话:123",
        "乙方：甲方科技公司",
        "远大运输有限公司",
    ]:
        assert not verdict(bad).accepted
    assert not verdict(good, extra=True).accepted
    for wrong in [None, (20, 90, 620, 140), (0, 0, 650, 90), (80, 20, 160, 70), (20, 0, 620, 22)]:
        assert not verdict(good, wrong).accepted


def test_collapsed_line_uses_only_local_ocr_after_critical_fields_without_leaking_text():
    d = Diagnosis(
        "d",
        "party_line",
        0,
        (2, 2, 202, 35),
        [],
        {"observed_chars": 2, "source_candidate_id": "private"},
        "medium",
    )
    gap = Diagnosis("g", "missing_region", 0, (0, 0, 999, 999), [], {}, "high")
    critical = Diagnosis("a", "amount_digit", 0, (1, 1, 11, 12), [], {}, "high", critical_field=True)
    assert rank([gap, d, critical], {0: 1e6}) == [critical, d, gap]
    caps = Capabilities({"E09": "local", "other": "vendor"}, frozenset({"E09", "other"}))
    assert [a.kind for a in cascade(d, caps, {"vendor"})] == ["human_review"]
    action, review = cascade(d, caps, {"local"})
    assert action.params == dict(engine="E09", layout="line", variant="CONTRACT_LINE")
    assert review.kind == "human_review"
    record = dict(
        policy_version=action.policy_version,
        diagnoses=[d.to_json()],
        skipped_steps=[],
        attempts=[
            {
                "coordinate_mapping": {
                    "version": "contract-line-v1",
                    "source_artifact_id": "private",
                    "domain": [0, 0, 200, 60],
                },
                "evidence_change": {"role": "party_b", "reread_chars": 14},
            }
        ],
    )
    hidden = summary(record, show_geometry=False)
    assert "contract_line" not in hidden["attempts"][0] and "observed_chars" not in hidden["diagnoses"][0]
    full = summary(record, show_geometry=True)
    assert full["attempts"][0]["contract_line"]["scale"] == 0.8
    assert "private" not in str(full)


def test_tesseract_review_hint_uses_only_a_single_native_word_score():
    from omniocr.domain.ir import Candidate, NativeScore
    from omniocr.pipeline.runner import _weak_word

    raw = NativeScore(engine_id="E09", name="tesseract_word_conf", scale="tesseract_conf_0_100", value=0)
    word = Candidate(
        engine_id="E09",
        candidate_id="a",
        engine_version=None,
        attempt_id="local",
        page_index=0,
        granularity="word",
        text="海",
        polygon=None,
        localization="unavailable",
        native_scores=[raw],
    )
    assert _weak_word(word)
    for patch in [
        {"engine_id": "E01"},
        {"granularity": "line"},
        {"native_scores": []},
        {"native_scores": [raw, raw]},
    ]:
        assert not _weak_word(word.model_copy(update=patch))
    for patch in [
        {"name": "other"},
        {"scale": "unverified"},
        {"engine_id": "E01"},
        {"value": -1},
        {"value": 40},
        {"value": 100},
    ]:
        assert not _weak_word(word.model_copy(update={"native_scores": [raw.model_copy(update=patch)]}))


def test_only_contract_total_can_extend_the_ambiguous_currency_read():
    assert ambiguous_prefix("合同总金额：站L19,567.29")
    assert leading_digit_candidate("合同总金额：站L19,567.29", "19567.29")
    for line in [
        "总金额:站L19,567.29",
        "合同总金额:-站L19,567.29",
        "合同总金额:站L19,567.29元",
        "合同总金额:站L19,567.29 2.00",
    ]:
        assert not ambiguous_prefix(line)


def test_alternative_requires_exact_label_one_weak_character_and_same_location():
    from omniocr.repair.name import alternate_name

    box = (10, 10, 240, 60)

    def check(alt, ranges=((1, 2),), reread=box):
        return alternate_name("signer", "签字人:胡文", alt, ranges, box, reread)

    assert check("签字人:胡斌") == ("胡斌", 1)
    for line in (
        "签字人:胡文",
        "签字人:王强",
        "签字人:胡斌文",
        "乙方:胡斌",
        "签字人:胡斌 甲方:李晓",
        "签字人：胡斌",
    ):
        assert check(line) is None
    assert check("签字人:胡斌", ranges=((0, 1),)) is None
    assert check("签字人:胡斌", reread=(10, 50, 240, 100)) is None


def test_ambiguous_scan_prefix_must_preserve_every_digit():
    original = "金额：闻L118,169.14"
    assert ambiguous_prefix(original)
    assert leading_digit_candidate(original, "118169.14")
    for text in ("1118169.14", "18169.14", "118169.15", "118,169.14元", "-118169.14"):
        assert not leading_digit_candidate(original, text)
    for text in ("价税合计：闻L118,169.14", "金额：闻I118,169.14", "金额：闻L-118,169.14"):
        assert not ambiguous_prefix(text)


def test_grouped_zero_prefix_only_allows_a_full_separately_observed_reading():
    original = "合同金额：半L07,340.19"
    assert ambiguous_prefix(original)
    assert leading_digit_candidate(original, "107,340.19")
    for raw in ("107,340.18", "207,340.19", "107340.19", "107,340.19元", "-107,340.19", "1,107,340.19"):
        assert not leading_digit_candidate(original, raw)
    for line in (
        "合计：半L07,340.19",
        "金额：半I07,340.19",
        "金额：半L07340.19",
        "金额：半L17,340.19",
        "金额：半L07,340.18",
    ):
        assert not leading_digit_candidate(line, "107,340.19")
    assert not leading_digit_candidate("金额：半L17,340.19", "117,340.19")
