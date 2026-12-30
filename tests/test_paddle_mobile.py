from pathlib import Path

import pytest

from omniocr.engines.paddle_mobile import decode, verified


def test_ctc_repeated_digits_and_spaces() -> None:
    assert decode([1, 1, 0, 1, 2, 3, 3], ["", "8", " ", "元"]) == "88 元"


def test_invalid_weights_rejected(tmp_path: Path) -> None:
    (tmp_path / "det.onnx").write_bytes(b"incomplete")
    with pytest.raises(ValueError, match="det.onnx"):
        verified(tmp_path, "det.onnx")


def test_download_rejects_wrong_content(tmp_path: Path) -> None:
    import httpx

    from omniocr.cli.models import install

    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"not a model"))
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError, match="det.onnx"):
        install(tmp_path, client)
    assert not list(tmp_path.iterdir())


def test_optional_local_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from omniocr.app_context import build_context

    monkeypatch.setenv("OMNIOCR_PADDLE_DIR", str(tmp_path / "absent"))
    ctx = build_context(tmp_path / "mock")
    try:
        assert "E04" not in ctx.providers
        assert not ctx.registry.get("E04").dispatchable
    finally:
        ctx.db.dispose()


def test_horizontal_order_keeps_adjacent_rows_and_duplicate_cells() -> None:
    from omniocr.engines.paddle_mobile import row_order

    def box(x: int, y: int) -> list[list[float]]:
        return [[x, y], [x + 20, y], [x + 20, y + 20], [x, y + 20]]

    rows = [
        ("20.00", box(100, 9)),
        ("键盘", box(12, 12)),
        ("2", box(60, 10)),
        ("2", box(60, 31)),
        ("鼠标", box(12, 32)),
        ("22.00", box(100, 30)),
    ]
    assert [text for text, _ in row_order(rows)] == ["键盘", "2", "20.00", "鼠标", "2", "22.00"]
    assert rows[0][0] == "20.00"
    assert row_order([]) == []


def test_doctor_rejects_missing_models_without_disclosing_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from omniocr.cli.main import main

    monkeypatch.setenv("OMNIOCR_PADDLE_DIR", str(tmp_path / "private-model-root"))
    code = main(["doctor", "--profile", "cpu"])
    output = capsys.readouterr().out
    assert code == 1 and "private-model-root" not in output
    assert not json.loads(output)["ok"]


def test_bilevel_recheck_cannot_change_money_or_substitute_text() -> None:
    from omniocr.engines.paddle_mobile import restores_letters

    assert restores_letters("计：295.95", "小计：295.95")
    assert restores_letters("地址：例路号三楼", "地址：示例路十八号三楼")
    assert not restores_letters("计：295.95", "小计：295.96")
    assert not restores_letters("总价：123", "总价：123万")
    assert not restores_letters("合同：三千", "合同：十三千")
    assert not restores_letters("乙方：示例商行", "甲方：示例电子商行")
    assert not restores_letters("计：295.95", "计：295.95")


def test_written_unit_requires_corroborating_ink_and_repeated_exact_reads() -> None:
    from omniocr.engines.paddle_mobile import repeated_unit

    box = [[0.0, 30.0], [90.0, 30.0], [90.0, 40.0], [0.0, 40.0]]
    other = [[x, y - 20] for x, y in box]
    original = "合同总价：人民币大写：叁万肆任伍佰元整；￥34500.00元。"
    found = original.replace("任", "仟")
    copy = "（大写：叁万肆仟伍佰元整）"
    source = (original, box)
    support = [(copy, other)]
    assert repeated_unit(source, [found, found, original], support) == (found, other)
    assert repeated_unit(source, [found], support) is None
    assert repeated_unit(source, [found, found], []) is None
    assert repeated_unit(source, [found, found], [(copy, box)]) is None
    assert repeated_unit(source, [found, found], support + [(copy.replace("伍", "陆"), other)]) is None
    assert repeated_unit(source, [found, found, found.replace("仟", "佰")], support) is None
    for wrong in (
        found.replace("34500", "34501"),
        found.replace("仟", "壹"),
        found + "。",
        found.replace("肆", "伍"),
    ):
        assert repeated_unit(source, [wrong, wrong], support) is None
    assert repeated_unit(source, [found, found, found.replace("伍", "陆")], support) is None
    assert repeated_unit((original.replace("任", "伪"), box), [found, found], support) is None
    for valid in ("拾", "佰", "零", "陆", "千", "负", "点"):
        assert repeated_unit((original.replace("任", valid), box), [found, found], support) is None
    # Even a contradictory printed numeric amount cannot determine this glyph.
    conflict = original.replace("34500", "31500")
    reread = conflict.replace("任", "仟")
    assert repeated_unit((conflict, box), [reread, reread], support) == (reread, other)


def test_business_label_reread_never_repairs_the_identifier():
    from omniocr.engines.paddle_mobile import restores_letters

    printed = "统一社会信用代码：TEST123456789ABCDE"
    assert restores_letters("统社会信代码：TEST123456789ABCDE", printed)
    assert not restores_letters("统社会信代码：TEST123456789ABCDF", printed)
    assert not restores_letters("统社会信代码：TEST123456789ABCD", printed[:-1])
    assert not restores_letters("统社会信代码：企业一部", "统一社会信用代码：企业一部")
    assert not restores_letters("文号：测试发[2026]3号", "文号：测试发〔2026〕3号")


def test_worker_decodes_only_one_size_matched_internal_png(tmp_path):
    from PIL import Image

    from omniocr.cv.decode import DecodeError, rendered_bgr

    f = tmp_path / "page.png"
    im = Image.new("RGB", (8, 6), (1, 2, 3))
    im.save(f)
    assert rendered_bgr(f, 8, 6)[0, 0].tolist() == [3, 2, 1]
    with pytest.raises(DecodeError, match="INVALID_RENDER"):
        rendered_bgr(f, 7, 6)
    with pytest.raises(DecodeError, match="PIXEL_LIMIT"):
        rendered_bgr(f, 5001, 5000)
    im.save(f, format="JPEG")
    with pytest.raises(OSError):
        rendered_bgr(f, 8, 6)
    im.save(f, format="PNG", save_all=True, append_images=[Image.new("RGB", (8, 6), "black")])
    with pytest.raises(DecodeError, match="INVALID_RENDER"):
        rendered_bgr(f, 8, 6)


def test_no_detected_boxes_skips_recognition_model(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    import numpy as np
    from PIL import Image

    from omniocr.engines import paddle_mobile

    path = tmp_path / "blank.png"
    Image.new("RGB", (64, 64), "white").save(path)
    det = Mock()
    det.get_inputs.return_value = [SimpleNamespace(name="input")]
    det.run.return_value = [np.zeros((1, 1, 64, 64), np.float32)]
    runtime = SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=Mock(return_value=det))
    monkeypatch.setitem(sys.modules, "onnxruntime", runtime)
    read = Mock(return_value=b"detector")
    monkeypatch.setattr(paddle_mobile, "verified", read)
    assert paddle_mobile.infer(tmp_path, path, 64, 64) == []
    read.assert_called_once_with(tmp_path, "det.onnx")
    runtime.InferenceSession.assert_called_once()


def test_detector_receives_one_contiguous_normalized_tensor(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    import cv2
    import numpy as np

    from omniocr.cv import decode as raster
    from omniocr.engines import paddle_mobile

    pixels = np.random.default_rng(240).integers(0, 256, (129, 257, 3), dtype=np.uint8)
    original = pixels.copy()
    monkeypatch.setattr(raster, "rendered_bgr", lambda *args: pixels)
    monkeypatch.setattr(paddle_mobile, "verified", lambda *args: b"model")
    det = Mock()
    det.get_inputs.return_value = [SimpleNamespace(name="x")]
    det.run.return_value = [np.zeros((1, 1, 128, 256), np.float32)]
    runtime = SimpleNamespace(SessionOptions=SimpleNamespace, InferenceSession=Mock(return_value=det))
    monkeypatch.setitem(sys.modules, "onnxruntime", runtime)
    assert paddle_mobile.infer(tmp_path, tmp_path / "image.png", 257, 129) == []
    data = det.run.call_args.args[1]["x"]
    assert data.flags.c_contiguous and data.dtype == np.float32 and data.shape == (1, 3, 128, 256)
    expected = cv2.resize(original, (256, 128)).astype(np.float32) / 255
    expected -= np.array([0.485, 0.456, 0.406], np.float32)
    expected /= np.array([0.229, 0.224, 0.225], np.float32)
    np.testing.assert_array_equal(data, expected.transpose(2, 0, 1)[None])
    np.testing.assert_array_equal(pixels, original)


@pytest.mark.parametrize("width", [8, 319, 320, 321, 2048])
def test_line_input_preserves_float_bits_and_zero_padding(width):
    import numpy as np

    from omniocr.engines.paddle_mobile import _line_input

    crop = np.random.default_rng(width).integers(0, 256, (48, width, 3), dtype=np.uint8)
    expected = np.zeros((1, 3, 48, max(320, width)), np.float32)
    expected[0, :, :, :width] = crop.transpose(2, 0, 1).astype(np.float32) / 127.5 - 1
    result = _line_input(crop)
    assert result.flags.c_contiguous
    np.testing.assert_array_equal(result.view(np.uint32), expected.view(np.uint32))
