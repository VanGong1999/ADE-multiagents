"""A terminal numeric mark is attached to the physical amount line only."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from omniocr.intake.sandbox_worker import _text_layer


@pytest.mark.parametrize(
    "variant",
    [
        "comma",
        "dot",
        "list",
        "far",
        "column",
        "above",
        "drop",
        "text",
        "too_wide",
        "superscript",
        "different_size",
    ],
)
def test_isolated_glyph_at_margin(tmp_path, variant):
    previous = "（￥" if variant != "list" else "第"
    mark = "．" if variant == "dot" else "，"
    x = 98 if variant == "far" else 83
    y = 22 if variant == "superscript" else 19
    width = 7 if variant == "too_wide" else 2
    next_x = 44 if variant == "column" else 10
    next_y = {"above": 45, "drop": -32}.get(variant, 0)
    next_h = 20 if variant == "different_size" else 10
    tail = "其他" if variant == "text" else "123.00"
    runs = {
        (10, 20, 52, 30): previous,
        (54, 20, 78, 30): "38",
        (x, y, x + width, y + 3): mark,
        (next_x, next_y, next_x + 44, next_y + next_h): tail,
    }
    page = Mock()
    tp = page.get_textpage.return_value
    tp.count_rects.return_value = len(runs)
    tp.get_rect.side_effect = list(runs)
    tp.get_text_bounded.side_effect = lambda *key: runs.get(
        key, previous + "38" + (mark if key[2] > 78 else "")
    )
    info = _text_layer(page, [[1, 0, 0], [0, 1, 0]], str(tmp_path / "pdf"))
    rows = json.loads(Path(info["text_path"]).read_text())["lines"]
    assert rows[-1]["text"] == tail
    if variant in ("comma", "dot"):
        assert len(rows) == 2 and rows[0]["text"] == previous + "38" + mark
        assert rows[0]["polygon"][2] == [85, 19]
    else:
        assert [r["text"] for r in rows] == [previous + "38", mark, tail]
