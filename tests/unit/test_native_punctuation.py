import json

from omniocr.intake.sandbox_worker import _text_layer


def test_short_punctuation_joins_line_without_bridging_columns(tmp_path, monkeypatch):
    runs = [
        (0, 10, 32, 18, "合同编号"),
        (33, 11, 35, 14, "："),
        (39, 11, 51, 17, "HT"),
        (52, 13, 54, 14, "-"),
        (56, 11, 76, 17, "2026"),
        (79, 11, 80, 12, "."),
        (81, 11, 91, 17, "01"),
        (105, 12, 107, 13, "-"),
        (108, 11, 120, 17, "10"),
        (0, 0, 32, 8, "次行"),
    ]

    class Page:
        def get_textpage(self):
            return self

        def count_rects(self):
            return len(runs)

        def get_rect(self, index):
            return runs[index][:4]

        def get_text_bounded(self, left, bottom, right, top):
            return "".join(
                t for x, y, r, b, t in runs if left <= x and bottom <= y and right >= r and top >= b
            )

        def close(self):
            pass

    path = tmp_path / "result"
    _text_layer(Page(), [[1, 0, 0], [0, 1, 0]], str(path))
    lines = json.loads(path.with_suffix(".text.json").read_text())["lines"]
    assert lines[0]["text"] == "合同编号：HT-2026.01"
    assert lines[0]["polygon"][1][0] == 91
    assert lines[-1]["text"] == "次行"

    # Each fragment fits, but the merged identifier does not.
    monkeypatch.setattr("omniocr.intake.sandbox_worker.MAX_LINE_CHARS", 8)
    _text_layer(Page(), [[1, 0, 0], [0, 1, 0]], str(path))
    clipped = json.loads(path.with_suffix(".text.json").read_text())
    assert clipped["truncated"] is True
    assert clipped["lines"][0]["text"] == lines[0]["text"][:8]


def test_single_cells_read_once_and_report_clipping(tmp_path, monkeypatch):
    from omniocr.intake import sandbox_worker as worker

    monkeypatch.setattr(worker, "MAX_LINE_CHARS", 4)
    monkeypatch.setattr(worker, "MAX_TEXT_RUNS", 2)

    class Cells:
        def __init__(self, values):
            self.values = values
            self.calls = 0

        def get_textpage(self):
            return self

        def count_rects(self):
            return len(self.values)

        def get_rect(self, index):
            return index * 100, 0, index * 100 + 30, 8

        def get_text_bounded(self, left, bottom, right, top):
            self.calls += 1
            return self.values[left // 100]

        def close(self):
            pass

    for values, clipped in [(["编号", "1234"], False), (["金额", "12345"], True), (["甲", "乙", "丙"], True)]:
        page = Cells(values)
        path = tmp_path / "cells"
        _text_layer(page, [[1, 0, 0], [0, 1, 0]], str(path))
        result = json.loads(path.with_suffix(".text.json").read_text())
        assert [line["text"] for line in result["lines"]] == [v[:4] for v in values[:2]]
        assert result["truncated"] is clipped
        assert page.calls == 2
