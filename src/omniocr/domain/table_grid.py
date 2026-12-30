"""Table grid geometry exchanged between the CV detector and grounding (pure data, no image code)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class GridCell:
    row: int
    col: int
    row_span: int
    col_span: int
    box: tuple[int, int, int, int]
    interior_ink: bool = False


@dataclass
class TableGrid:
    box: tuple[int, int, int, int]
    rows: list[int]
    cols: list[int]
    cells: list[GridCell]
    irregular: bool = False
    notes: list[str] = field(default_factory=list)

    def scaled(self, f: float) -> TableGrid:
        def s(v: int) -> int:
            return round(v / f)

        return TableGrid(
            (s(self.box[0]), s(self.box[1]), s(self.box[2]), s(self.box[3])),
            [s(r) for r in self.rows],
            [s(c) for c in self.cols],
            [
                GridCell(
                    c.row,
                    c.col,
                    c.row_span,
                    c.col_span,
                    (s(c.box[0]), s(c.box[1]), s(c.box[2]), s(c.box[3])),
                    c.interior_ink,
                )
                for c in self.cells
            ],
            self.irregular,
            list(self.notes),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "box": list(self.box),
            "rows": self.rows,
            "cols": self.cols,
            "irregular": self.irregular,
            "notes": self.notes,
            "cells": [
                {
                    "row": c.row,
                    "col": c.col,
                    "row_span": c.row_span,
                    "col_span": c.col_span,
                    "box": list(c.box),
                    **({"interior_ink": True} if c.interior_ink else {}),
                }
                for c in self.cells
            ],
        }

    @staticmethod
    def from_json(d: dict[str, Any]) -> TableGrid:
        return TableGrid(
            tuple(int(v) for v in d["box"]),  # type: ignore[arg-type]
            [int(v) for v in d["rows"]],
            [int(v) for v in d["cols"]],
            [
                GridCell(
                    int(c["row"]),
                    int(c["col"]),
                    int(c["row_span"]),
                    int(c["col_span"]),
                    tuple(int(v) for v in c["box"]),  # type: ignore[arg-type]
                    c.get("interior_ink") is True,
                )
                for c in d["cells"]
            ],
            bool(d.get("irregular")),
            [str(n) for n in d.get("notes", [])],
        )
