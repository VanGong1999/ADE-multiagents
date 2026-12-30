"""Routing modes, per-page call budgets and the route decision record (FR-05).

Rules first: every decision names the selected engines, the rejected ones with a reason, the route
reason and the budget before/after. Nothing loops: each page gets one routing decision per stage, and
an exhausted budget produces a partial page with ``BUDGET_EXHAUSTED`` instead of extra calls."""

from __future__ import annotations

from dataclasses import dataclass, field

MODES = frozenset({"fast", "balanced", "accurate", "audit", "compare"})


@dataclass(frozen=True)
class ModeBudget:
    mode: str
    engines_per_page: int  # engines dispatched in the first recognition pass
    calls_per_roi: int  # including retries and repairs
    calls_per_page: int
    auto_accept_allowed: bool
    fuse: bool


BUDGETS: dict[str, ModeBudget] = {
    "fast": ModeBudget("fast", 1, 1, 2, True, True),
    "balanced": ModeBudget("balanced", 1, 2, 6, True, True),
    "accurate": ModeBudget("accurate", 2, 3, 12, True, True),
    "audit": ModeBudget("audit", 2, 3, 12, False, True),
    "compare": ModeBudget("compare", 4, 3, 12, False, False),
}


@dataclass(frozen=True)
class EngineView:
    engine_id: str
    health: str  # HealthState value
    capabilities: frozenset[str]
    preference: int  # lower is preferred (profile order)
    input_allowed: bool = True


MAX_PARALLEL_PER_PAGE = 2  # FR-27.5: a third candidate is scheduled after the first wave


def waves(selected: list[str], width: int = MAX_PARALLEL_PER_PAGE) -> list[list[str]]:
    return [selected[i : i + width] for i in range(0, len(selected), width)]


@dataclass
class RouteDecision:
    page_index: int
    mode: str
    family: str
    selected: list[str]
    rejected: list[tuple[str, str]]
    route_reason: str
    calls_before: int
    calls_after: int
    exhausted: bool = False
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, object]:
        return {
            "page_index": self.page_index,
            "mode": self.mode,
            "family": self.family,
            "selected": self.selected,
            "waves": waves(self.selected),
            "rejected": [{"engine": e, "reason": r} for e, r in self.rejected],
            "route_reason": self.route_reason,
            "calls_before": self.calls_before,
            "calls_after": self.calls_after,
            "exhausted": self.exhausted,
            "notes": self.notes,
        }


_DISPATCHABLE = {"configured", "ready", "degraded"}


def route_page(
    page_index: int,
    mode: str,
    family: str,
    engines: list[EngineView],
    calls_used: int,
    required_capability: str = "recognize_page",
    preferred_capabilities: tuple[str, ...] = (),
) -> RouteDecision:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    b = BUDGETS[mode]
    rejected: list[tuple[str, str]] = []
    eligible: list[EngineView] = []
    for e in sorted(engines, key=lambda v: (v.preference, v.engine_id)):
        if not e.input_allowed:
            rejected.append((e.engine_id, "outside_input_scope"))
        elif e.health not in _DISPATCHABLE:
            rejected.append((e.engine_id, f"health:{e.health}"))
        elif required_capability not in e.capabilities:
            rejected.append((e.engine_id, f"missing_capability:{required_capability}"))
        else:
            eligible.append(e)
    notes: list[str] = []
    if preferred_capabilities:
        pref = [e for e in eligible if set(preferred_capabilities) & e.capabilities]
        if pref:
            eligible = pref + [e for e in eligible if e not in pref]
        else:
            notes.append(f"family_capability_unavailable:{','.join(preferred_capabilities)}")
    room = max(0, b.calls_per_page - calls_used)
    width = min(b.engines_per_page, room)
    selected = [e.engine_id for e in eligible[:width]]
    for e in eligible[width:]:
        rejected.append((e.engine_id, "budget" if width < b.engines_per_page else f"mode:{mode}_width"))
    if selected:
        reason = f"{mode}:{family}:{'+'.join(selected)}"
    elif eligible:
        reason = "budget_exhausted"
    else:
        reason = "no_eligible_engine"
    return RouteDecision(
        page_index,
        mode,
        family,
        selected,
        rejected,
        reason,
        calls_used,
        calls_used + len(selected),
        exhausted=bool(eligible) and not selected,
        notes=notes,
    )
