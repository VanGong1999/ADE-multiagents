from __future__ import annotations

import cv2
import numpy as np

from omniocr.layout.ruled_tables import TableGrid, detect_ruled_tables


def _page(w: int = 1200, h: int = 1600) -> np.ndarray:
    return np.full((h, w), 255, np.uint8)


def _hline(img: np.ndarray, y: int, x0: int, x1: int) -> None:
    cv2.line(img, (x0, y), (x1, y), 0, 2)


def _vline(img: np.ndarray, x: int, y0: int, y1: int) -> None:
    cv2.line(img, (x, y0), (x, y1), 0, 2)


def _two_level_table(img: np.ndarray, x0: int = 100, y0: int = 200) -> tuple[list[int], list[int]]:
    """名称 | 数量 | 金额 (spans 2 cols: 不含税 | 税额), header two rows; 名称 and 数量 span both rows."""
    cols = [x0, x0 + 300, x0 + 450, x0 + 650, x0 + 850]
    rows = [y0, y0 + 50, y0 + 100] + [y0 + 100 + 45 * i for i in range(1, 6)]
    _hline(img, rows[0], cols[0], cols[-1])
    _hline(img, rows[1], cols[2], cols[-1])  # only under the merged 金额 header
    for y in rows[2:]:
        _hline(img, y, cols[0], cols[-1])
    _vline(img, cols[0], rows[0], rows[-1])
    _vline(img, cols[1], rows[0], rows[-1])
    _vline(img, cols[2], rows[0], rows[-1])
    _vline(img, cols[3], rows[1], rows[-1])  # starts below the merged header cell
    _vline(img, cols[4], rows[0], rows[-1])
    for r in range(2, len(rows) - 1):
        cv2.putText(img, f"item {r}", (cols[0] + 10, rows[r] + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 2)
    return rows, cols


def test_detects_grid_with_merged_header_cells() -> None:
    img = _page()
    rows, cols = _two_level_table(img)
    cv2.putText(img, "Invoice No 12345678 ________", (100, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2)
    [t] = detect_ruled_tables(img)
    assert len(t.rows) == len(rows) and len(t.cols) == len(cols)
    assert all(abs(a - b) <= 3 for a, b in zip(t.rows, rows, strict=True))
    spans = {(c.row, c.col): (c.row_span, c.col_span) for c in t.cells}
    assert spans[(0, 0)] == (2, 1) and spans[(0, 1)] == (2, 1)  # 名称, 数量 span both header rows
    assert spans[(0, 2)] == (1, 2)  # 金额 spans 不含税 + 税额
    assert spans[(1, 2)] == (1, 1) and spans[(1, 3)] == (1, 1)
    assert all(spans[(r, c)] == (1, 1) for r in range(2, 7) for c in range(4))
    assert not t.irregular
    occupied = sum(c.row_span * c.col_span for c in t.cells)
    assert occupied == (len(rows) - 1) * (len(cols) - 1)


def test_two_tables_and_round_trip() -> None:
    img = _page()
    _two_level_table(img, 100, 150)
    _two_level_table(img, 100, 900)
    tables = detect_ruled_tables(img)
    assert len(tables) == 2 and tables[0].box[1] < tables[1].box[1]
    again = TableGrid.from_json(tables[0].to_json())
    assert again == tables[0]
    half = tables[0].scaled(0.5)
    assert half.box[2] == round(tables[0].box[2] / 0.5)


def test_text_and_underlines_are_not_tables() -> None:
    img = _page()
    for i in range(20):
        cv2.putText(
            img, "lorem ipsum dolor sit amet 123", (80, 100 + i * 60), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2
        )
    _hline(img, 1400, 80, 900)  # signature line
    _hline(img, 1450, 80, 900)
    assert detect_ruled_tables(img) == []


def test_non_rectangular_merge_is_kept_as_base_cells() -> None:
    img = _page()
    xs, ys = [100, 300, 500, 700], [100, 160, 220, 280]
    for y in ys:
        _hline(img, y, xs[0], xs[-1])
    for x in xs:
        _vline(img, x, ys[0], ys[-1])
    # erase an L-shaped set of separators: (0,0)-(0,1) and (0,1)-(1,1)
    cv2.line(img, (300, 104), (300, 156), 255, 6)
    cv2.line(img, (304, 160), (496, 160), 255, 6)
    [t] = detect_ruled_tables(img)
    assert t.irregular and "NON_RECTANGULAR_MERGE" in t.notes
    assert all(c.row_span == 1 and c.col_span == 1 for c in t.cells) and len(t.cells) == 9


def test_cell_ink_survives_when_word_detector_misses_isolated_digit() -> None:
    img = _page()
    rows, cols = _two_level_table(img)
    cv2.putText(img, "4", (cols[1] + 10, rows[2] + 32), cv2.FONT_HERSHEY_SIMPLEX, 0.8, 0, 2)
    img[rows[2] + 15, cols[2] + 10] = 0
    [grid] = detect_ruled_tables(img)
    saved = TableGrid.from_json(grid.scaled(0.8).to_json())
    ink = {(c.row, c.col): c.interior_ink for c in saved.cells}
    assert ink[2, 1] and ink[2, 0]
    assert not ink[2, 2] and not ink[3, 1]
