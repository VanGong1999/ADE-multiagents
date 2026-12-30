"""Bounded setup, route projection and native punctuation handling."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from omniocr.engines import ppv5_setup as setup
from omniocr.intake.sandbox_worker import _text_layer
from omniocr.observability.trace import _local_route


class Response(BytesIO):
    def geturl(self) -> str:
        return "https://example.invalid/test"


def test_operator_fetch_does_not_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in setup.DIGESTS:
        monkeypatch.setitem(setup.DIGESTS, name, hashlib.sha256(name.encode()).hexdigest())
    request = Mock(side_effect=[Response(b"det"), Response(b"wrong"), Response(b"det"), Response(b"rec")])
    monkeypatch.setattr(setup, "urlopen", request)
    with pytest.raises(ValueError):
        setup.fetch_models(tmp_path)
    assert not list(tmp_path.iterdir())
    setup.fetch_models(tmp_path)
    setup.fetch_models(tmp_path)
    path = tmp_path / "ch_PP-OCRv5_rec_mobile.onnx"
    path.write_bytes(b"modified")
    with pytest.raises(ValueError):
        setup.fetch_models(tmp_path)
    assert path.read_bytes() == b"modified" and request.call_count == 4


def test_bounded_trace_and_no_provider_free_text() -> None:
    route = dict(
        notes=["cpu:parallel", "private"],
        mode="audit",
        selected=["E09", "E10"],
        calls_before=0,
        calls_after=2,
    )
    assert _local_route(route) == {"local_route": {"reason": "parallel", "scheduled": 2, "limit": 12}}
    for broken in [
        dict(notes=["cpu:private"]),
        dict(calls_after=True),
        dict(selected=["E09", "E02"]),
        dict(mode="fast"),
        dict(notes=["cpu:parallel", "cpu:detail"]),
        dict(calls_before=1),
    ]:
        assert _local_route(route | broken) == {}


@pytest.mark.parametrize(
    ("left", "bottom", "digit", "expected"),
    [
        (28, 0, "4", ["123，4"]),
        (60, 0, "4", ["123", "，", "4"]),
        (28, 18, "4", ["123", "，", "4"]),
        (28, 0, "元", ["123", "，", "元"]),
    ],
)
def test_font_runs_need_same_baseline_and_digit_neighbors(
    tmp_path: Path, left: int, bottom: int, digit: str, expected: list[str]
) -> None:
    rects = {(0, 0, 20, 10): "123", (23, 0, 25, 3): "，", (left, bottom, left + 8, bottom + 10): digit}
    page = Mock()
    tp = page.get_textpage.return_value
    tp.count_rects.return_value = 3
    tp.get_rect.side_effect = list(rects)
    tp.get_text_bounded.side_effect = lambda *rect: rects.get(rect, "123，4")
    info = _text_layer(page, [[1, 0, 0], [0, 1, 0]], str(tmp_path / "layer"))
    lines = json.loads(Path(info["text_path"]).read_text())["lines"]
    assert [line["text"] for line in lines] == expected
