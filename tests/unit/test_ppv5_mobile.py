"""Offline protocol, pixel transforms and field evidence for the local mobile CPU engine."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from tests.unit.test_contract_names import fields

from omniocr.domain.script import local_cpu_engines
from omniocr.engines import ppv5
from omniocr.engines import ppv5_worker as worker
from omniocr.engines.base import EngineError, EngineErrorCode, PageInput
from omniocr.fusion.align import Member, Region
from omniocr.fusion.arbitrate import arbitrate

BOX = [(1.0, 2.0), (132.0, 2.0), (132.0, 24.0), (1.0, 24.0)]
PRICE = "本合同价格（技术服务费用）为人民币（大写）壹万贰仟元整"
FIGURES = "（￥12,000.00）（含税）"


def test_ctc_repeats_blank_and_native_score() -> None:
    row = np.array([[0.1, 0.9, 0], [0.2, 0.8, 0], [0.99, 0, 0.01], [0.1, 0.7, 0.2], [0.1, 0.3, 0.6]])
    text, score = worker.decode(row, ["", "壹", "元"]) or ("", 0)
    assert text == "壹壹元" and score == pytest.approx((0.9 + 0.7 + 0.6) / 3)
    assert worker.decode(row[2:3], ["", "壹", "元"]) is None


@pytest.mark.parametrize(
    "row", [np.zeros((0, 2)), np.zeros((1, 3)), np.array([[0, np.nan]]), np.array([[0, 2]])]
)
def test_invalid_token_rows(row: np.ndarray) -> None:
    with pytest.raises(ValueError):
        worker.decode(row, ["", "A"])


def test_detect_maps_resized_box_to_original() -> None:
    img = np.zeros((1024, 2048, 3), dtype=np.uint8)
    model = Mock()
    prob = np.zeros((1, 1, 768, 1536), dtype=np.float32)
    prob[0, 0, 300:331, 600:901] = 0.9
    model.run.return_value = [prob]
    (box,) = worker.detect(img, model)
    np.testing.assert_allclose(box.mean(axis=0), [1000, 420], atol=0.5)
    assert worker.rectify(img, box).shape[0] == 48
    with pytest.raises(ValueError):
        worker.detect(img[:64], model)


@pytest.mark.parametrize(
    ("runtime", "score", "code"),
    [
        ("old", 0.8, EngineErrorCode.DRIFT),
        (worker.RUNTIME, True, EngineErrorCode.MALFORMED),
        (worker.RUNTIME, float("nan"), EngineErrorCode.MALFORMED),
        (worker.RUNTIME, 0.78, None),
    ],
)
def test_bound_native_observation(runtime: str, score: float, code: EngineErrorCode | None) -> None:
    msg = json.dumps(
        {
            "models": worker.DIGESTS,
            "runtime": runtime,
            "lines": [{"polygon": BOX, "text": "A", "score": score}],
        }
    ).encode()
    if code:
        with pytest.raises(EngineError) as exc:
            ppv5.observations(msg)
        assert exc.value.code == code
    else:
        (line,) = ppv5.observations(msg)
        assert line.polygon == BOX and line.granularity == "line"
        assert line.native_scores == [("ctc_token_max_mean", score, ppv5.SCALE)]


def test_stop_timeout_and_model_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ppv5.metadata, "version", lambda _: worker.RUNTIME)
    for task in worker.DIGESTS:
        (tmp_path / f"ch_PP-OCRv5_{task}_mobile.onnx").write_bytes(b"wrong")
    with pytest.raises(ppv5.MobileSetupError):
        ppv5.MobileCPU(tmp_path)
    monkeypatch.setattr(worker, "model_bytes", lambda *_: b"checked")
    reader = ppv5.MobileCPU(tmp_path)
    call = Mock(side_effect=subprocess.TimeoutExpired("test", 1))
    monkeypatch.setattr(subprocess, "run", call)
    page = PageInput(tmp_path / "p.png", 200, 100, 250, 0, "a" * 64, "chi_sim")
    with pytest.raises(EngineError) as exc:
        reader.recognize(page, 125)
    assert exc.value.code == EngineErrorCode.TIMEOUT
    assert call.call_args.kwargs["timeout"] == 90
    assert call.call_args.kwargs["env"]["CUDA_VISIBLE_DEVICES"] == ""
    reader.stop.touch()
    with pytest.raises(EngineError) as exc:
        reader.recognize(page, 10)
    assert exc.value.code == EngineErrorCode.DISABLED
    call.assert_called_once()


def test_cpu_only_routes() -> None:
    for ids in [["E09", "E10"], ["E10", "E09"], ["E10"]]:
        assert local_cpu_engines(ids)
    for other in [None, [], ["E09", "E02"], ["E10", "E10"], ["E10", "E04"], ["E03"]]:
        assert not local_cpu_engines(other)


@pytest.mark.parametrize("tail", ["。其中不含税价格人民币（大写）壹万", "，不含税价格为壹万"])
def test_separate_net_clause_is_held(tail: str) -> None:
    amount = fields(PRICE, FIGURES + tail)["amount"]
    assert amount["normalized"] == "12000.00" and amount["cny_check"]["status"] == "match"
    assert "CNY_NET_CONTINUATION" in amount["reasons"] and amount["disposition"] == "needs_review"
    mismatch = fields(PRICE, FIGURES.replace("12,", "13,") + tail)["amount"]
    assert mismatch["normalized"] is None and mismatch["cny_check"]["status"] == "mismatch"


@pytest.mark.parametrize("lead", ["首期付款", "合同价格（暂估）", "本合同价格（技术服务费用）首期"])
def test_no_partial_price(lead: str) -> None:
    f = fields(lead + "为人民币（大写）壹万贰仟元整", FIGURES + "，不含税价格为壹万")["amount"]
    assert f["normalized"] is None


def test_calendar_and_signing_role() -> None:
    f = fields("签署日期：2024-2.29")["sign_date"]
    assert f["normalized"] == "2024-02-29" and "DATE_MIXED_SEPARATORS" in f["reasons"]
    assert f["disposition"] == "needs_review"
    for line in ("签署日期：2023-2.29", "交货日期：2024-2.29", "签署日期：2024-2.29至2025-3.1"):
        assert fields(line)["sign_date"]["normalized"] is None


@pytest.mark.parametrize("valid", ["签署日期：2024.02.29", PRICE + FIGURES])
def test_spatial_tie_never_auto_accepts(valid: str) -> None:
    first = Member("a", "E09", "tesseract", "读数 123", BOX, 0)
    second = Member("b", "E10", "ppocrv5-mobile", valid, BOX, 1)
    result = arbitrate(Region("r", [first, second], "spatial"), accept=lambda _: True)
    assert result.chosen == ["b"] and result.alternatives[0]["text"] == first.text
    assert "printed_contract_tie_break" in result.reasons and result.status == "needs_review"
    assert arbitrate(Region("r", [first, second], "text_only")).chosen == ["a"]


def test_tax_mismatch_prevents_preference() -> None:
    first = Member("a", "E09", "tesseract", "读数 123", BOX, 0)
    second = Member(
        "b", "E10", "ppocrv5-mobile", PRICE + FIGURES + "，其中不含税价11000元，税额1001元", BOX, 1
    )
    decision = arbitrate(Region("r", [first, second], "spatial"))
    assert decision.chosen == ["a"] and "printed_contract_tie_break" not in decision.reasons
