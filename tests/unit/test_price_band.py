import hashlib
from datetime import UTC, datetime

import cv2
import numpy as np
import pytest

from omniocr.engines.base import EngineError, PageInput
from omniocr.engines.contract_glm import ContractGLM, Grant
from omniocr.repair.price_band import paired_reading, price_cue


@pytest.mark.parametrize(
    "tail,status",
    [("（¥12,000.00）", "match"), ("（小写：￥120.00元）", "mismatch"), ("（￥12，000．00）", "match")],
)
def test_banded_readings_are_literal_and_do_not_establish_ownership(tail, status):
    result = paired_reading(["报酬为人民币（大写）壹万贰仟元整", tail])
    assert result and result["status"] == status and result["digits"] in tail
    assert result["computed"] == "12000.00"
    assert "value" not in result


@pytest.mark.parametrize(
    "body",
    [
        "尾款人民币壹万贰仟元整（￥12000.00）",
        "人民币壹万贰仟元整（￥12000.00万元）",
        "人民币壹万贰仟元整（￥12000.00）另计￥9",
        "人民币壹万贰仟元整（12000.00）",
        "人民币壹万贰仟元整（￥12,00.00）",
        "人民币壹万贰仟元整（￥12000.00%）",
        "人民币壹万贰仟元整预付（￥12000.00）",
        "人民币壹万仟元整（￥12000.00）",
        "美元壹万贰仟元整（￥12000.00）",
        "人民币壹万贰仟元整（￥12000.00）" * 2,
    ],
)
def test_no_ambiguous_or_qualified_band_pair(body):
    assert paired_reading([body]) is None


def test_price_cue_prefers_printed_amount_over_generic_contract_label():
    assert price_cue("合同价款为人民币（大写）")[0] > price_cue("合同价款")[0]
    assert not price_cue("违约金按合同价款的6%计算")


@pytest.mark.parametrize(
    "change", ["original", "crop", "whole", "granted_full", "dimensions", "expired", "other_page", "rotated"]
)
def test_reject_unbound_glm_band_before_reservation(tmp_path, monkeypatch, change):
    folder = tmp_path / "permit"
    folder.mkdir(mode=0o700)
    source = np.zeros((240, 320, 3), np.uint8)
    source[90:110, 90:180] = 255
    original = cv2.imencode(".png", source)[1].tobytes()
    digest = hashlib.sha256(original).hexdigest()
    now = int(datetime.now(UTC).timestamp())
    grant = Grant(
        scope="internal:glm-ocr:single-raster-v1",
        port=18765,
        starts=now,
        expires=now + 120,
        price_bands=change != "granted_full",
        pages={"a" * 64: {"1": digest}},
    )
    (folder / "permit.json").write_text(grant.model_dump_json())
    provider = ContractGLM(folder)

    async def fail(*args):
        pytest.fail("unauthorized send")

    monkeypatch.setattr(provider, "_post", fail)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: True)
    path = tmp_path / "r.png"
    height = 240 if change == "whole" else 150
    cv2.imwrite(str(path), source[:height])
    if change == "crop":
        path.write_bytes(original)
    if change == "original":
        original += b"changed"
    if change == "expired":
        provider.stop.touch()
    page = PageInput(
        path,
        320,
        height,
        200,
        0 if change == "other_page" else 1,
        "a" * 64,
        "chi_sim",
        roi=(0, 0, 320, height),
        page_size=(320, 500 if change == "dimensions" else 240),
        input_variant="turn" if change == "rotated" else "original",
    )
    with pytest.raises(EngineError):
        provider.recognize_band(page, original, 30)
    assert not provider.ledger.exists()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("违约金人民币（大写）伍万元整（￥50,000.00）", {"status": "region_only"}),
        ("税率为9%，人民币（大写）伍万元整（￥50,000.00）", {"status": "region_only"}),
        ("人民币（大写）伍万元整（￥50,000.00）/月", {"status": "region_only"}),
        ("人民币（大写）手写遮挡（￥50,000.00）", {"status": "unpaired", "digits": "50,000.00"}),
        ("人民币（大写）手写遮挡（￥50,000）", None),
        ("银行账号 1234567", None),
    ],
)
def test_inconclusive_reads_are_not_promoted_to_checks(text, expected):
    from omniocr.repair.price_band import regional_reading

    assert regional_reading([text]) == expected


@pytest.mark.parametrize(
    "prefix,suffix",
    [
        ("履约保 证\n金", ""),
        ("", "（履约保证金）"),
        ("", "／月"),
        ("", "，不含税"),
        ("预 付", ""),
        ("", "至下期"),
    ],
)
def test_segmented_or_postposed_qualifiers_show_image_only(prefix, suffix):
    from omniocr.repair.price_band import regional_reading

    for words in ["伍万元整", "字迹模糊"]:
        assert regional_reading([f"{prefix}人民币（大写）{words}（￥50,000.00）{suffix}"]) == {
            "status": "region_only"
        }


def test_price_limit_is_region_only_even_when_words_match_digits():
    from omniocr.repair.price_band import regional_reading

    for label in ("本项目费用限额为", "本合同最高金额", "本合同预算上限", "合同金额不得超过"):
        lines = [label + "人民币（大写）壹仟贰佰元整", "（￥1,200.00元）（含税）"]
        assert paired_reading(lines) is None
        assert regional_reading(lines) == {"status": "region_only"}
