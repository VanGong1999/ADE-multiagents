"""Group observed native PDF glyph rows only within a measured narrow ruled cell.

This selects source candidates jointly; it creates no characters, candidate scores or character boxes.
Independent engine candidates are never merged into, or discarded by, these native-only groups.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from omniocr.domain.table_grid import TableGrid
from omniocr.fusion.align import Region


def native_column_groups(candidates: Sequence[dict[str, Any]], grids: Sequence[TableGrid]) -> list[list[str]]:
    out: list[list[str]] = []
    for grid in grids:
        for cell in grid.cells:
            x0, y0, x1, y1 = cell.box
            if x1 <= x0 or y1 - y0 < 2.5 * (x1 - x0):
                continue
            parts = []
            for candidate in candidates:
                data = candidate["data"]
                text, poly = data["text"], data["polygon"]
                if not poly or not 1 <= len(text) <= 2 or not all(_han(ch) for ch in text):
                    continue
                xs, ys = [p[0] for p in poly], [p[1] for p in poly]
                box = min(xs), min(ys), max(xs), max(ys)
                if (
                    box[0] >= x0 - 2
                    and box[1] >= y0 - 2
                    and box[2] <= x1 + 2
                    and box[3] <= y1 + 2
                    and box[2] - box[0] <= 1.8 * (box[3] - box[1])
                ):
                    parts.append((box, data["candidate_id"]))
            parts.sort(key=lambda p: (p[0][1], p[0][0], p[1]))
            if len(parts) < 3:
                continue
            pairs = list(zip(parts, parts[1:], strict=False))
            if any(
                b[0][1] < a[0][3]
                or b[0][1] - a[0][3] > max(a[0][3] - a[0][1], b[0][3] - b[0][1])
                or min(a[0][2], b[0][2]) - max(a[0][0], b[0][0])
                < 0.5 * min(a[0][2] - a[0][0], b[0][2] - b[0][0])
                for a, b in pairs
            ):
                continue
            out.append([cid for _, cid in parts])
    return out


def _han(ch: str) -> bool:
    return "\u2e80" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" or "\U00020000" <= ch <= "\U000323af"


def combine_native_columns(regions: list[Region], groups: Sequence[Sequence[str]]) -> list[Region]:
    """Only combine groups that still have exactly one source member per region after alignment."""
    positions = {r.members[0].candidate_id: i for i, r in enumerate(regions) if len(r.members) == 1}
    merged: dict[int, Region] = {}
    removed: set[int] = set()
    for group in groups:
        if len(group) < 3 or any(cid not in positions for cid in group):
            continue
        indices = [positions[cid] for cid in group]
        if removed.intersection(indices):
            continue
        first = min(indices)
        merged[first] = Region(
            regions[first].region_id,
            [regions[i].members[0] for i in indices],
            "spatial",
            ["vertical_native"],
        )
        removed.update(indices)
    return [merged.get(i, r) for i, r in enumerate(regions) if i not in removed or i in merged]
