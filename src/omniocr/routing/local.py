"""Selection and bounded second pass for the two pinned local CPU readers."""

from typing import Any, Literal

from omniocr.engines.base import EngineErrorCode
from omniocr.routing.modes import BUDGETS, RouteDecision

LOCAL_PAIR = {"E09", "E10"}
_FAILURES = frozenset(
    code.value
    for code in (
        EngineErrorCode.TIMEOUT,
        EngineErrorCode.UNAVAILABLE,
        EngineErrorCode.MALFORMED,
        EngineErrorCode.TRUNCATED,
        EngineErrorCode.UNSUPPORTED,
        EngineErrorCode.CONFIG,
    )
)


def prefer_mobile(languages: str, *, grid: bool, detail: bool) -> bool:
    # A short digit in a ruled cell is not evidence for switching away
    # from the Chinese reader, even on pages with small print.
    return "chi_sim" in languages and (grid or not detail)


def recovery_reason(entry: dict[str, Any], content: str | None) -> Literal["empty", "failed"] | None:
    if not entry.get("invocation_id") or content not in ("content", "sparse"):
        return None
    if (
        entry.get("status") == "failed"
        and isinstance(entry.get("error"), str)
        and entry["error"] in _FAILURES
    ):
        return "failed"
    count = entry.get("observations")
    if content == "content" and entry.get("status") == "ok" and type(count) is int and count == 0:
        return "empty"
    return None


def reserve_reader(
    decision: RouteDecision, outcomes: dict[str, dict[str, Any]], content: str | None
) -> str | None:
    """Only reconsider an eligible peer excluded by the first-pass width.

    The caller must recheck health, scope, permissions and budget before use.
    """
    if (
        decision.mode != "balanced"
        or decision.calls_before != 0
        or decision.calls_after != 1
        or decision.calls_after >= BUDGETS[decision.mode].calls_per_page
        or decision.exhausted
        or len(decision.selected) != 1
        or len(decision.rejected) != 1
    ):
        return None
    first = decision.selected[0]
    other, why = decision.rejected[0]
    if (
        {first, other} != LOCAL_PAIR
        or why != "mode:balanced_width"
        or set(outcomes) != {first}
        or not recovery_reason(outcomes[first], content)
    ):
        return None
    return other
