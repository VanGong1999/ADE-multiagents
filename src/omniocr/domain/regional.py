"""Input limits shared by the contract crop planner and the local GLM transport."""

MAX_BAND_PIXELS = 1_600_000
MAX_BAND_HEIGHT = 640


def context_margin(width: int, line_height: int, dpi: int) -> int | None:
    """Preserve the full anchor row. Only trim the whitespace/context around it."""
    if width <= 0 or line_height <= 0 or dpi <= 0:
        return None
    extra = min(MAX_BAND_HEIGHT, MAX_BAND_PIXELS // width) - line_height
    return min(extra, round(353 * dpi / 200)) if extra >= 0 else None
