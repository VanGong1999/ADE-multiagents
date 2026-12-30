"""Project horizontal strip intervals onto the source glyph boxes recorded by the worker."""

Slot = tuple[int, int, int, int, int, int]
PROJECTION_VERSION = "vertical-slot-envelope-v1"


def map_back(
    slots: list[Slot] | list[list[int]], sx0: float, sx1: float
) -> tuple[float, float, float, float] | None:
    """Source box (ROI coordinates) of the glyph slots a strip interval overlaps."""
    hit = [s for s in slots if min(sx1, s[1]) - max(sx0, s[0]) > 0]
    if not hit:
        return None
    return (
        float(min(s[2] for s in hit)),
        float(min(s[3] for s in hit)),
        float(max(s[4] for s in hit)),
        float(max(s[5] for s in hit)),
    )
