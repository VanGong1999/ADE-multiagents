"""FR-05 / FR-36.2: deterministic routing per mode with explicit budgets, visible rejections and route
reasons; family selection from typed signals only (never file extension)."""

from __future__ import annotations

import io

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from tests.integration.test_fr02_inputs import _result

from omniocr.data_factory.synth import generate
from omniocr.routing.modes import BUDGETS, MODES, EngineView, route_page
from omniocr.routing.profiles import PROFILES, PageSignals, classify

pytestmark = pytest.mark.integration

CAPS = frozenset({"recognize_page", "line_boxes"})


def view(eid: str, rank: int, health: str = "ready", caps: frozenset[str] = CAPS) -> EngineView:
    return EngineView(eid, health, caps, rank)


ENGINES = [view("E01", 0), view("E02", 1), view("E09", 2), view("E04", 3)]


@pytest.mark.parametrize("mode,width", [("fast", 1), ("balanced", 1), ("accurate", 2), ("audit", 2)])
def test_mode_width_and_reasons(mode: str, width: int) -> None:
    d = route_page(0, mode, "unknown", ENGINES, calls_used=0)
    assert d.selected == ["E01", "E02"][:width]
    assert d.route_reason.startswith(f"{mode}:unknown:")
    assert {e for e, _ in d.rejected} == {v.engine_id for v in ENGINES} - set(d.selected)
    assert d.calls_after - d.calls_before == width


def test_audit_and_compare_never_auto_accept() -> None:
    assert not BUDGETS["audit"].auto_accept_allowed
    assert not BUDGETS["compare"].auto_accept_allowed and not BUDGETS["compare"].fuse


def test_unhealthy_and_incapable_engines_are_rejected_with_reason() -> None:
    engines = [
        view("E01", 0, "open"),
        view("E02", 1, "disabled"),
        view("E06", 2, "unverified"),
        view("E03", 3, caps=frozenset({"line_boxes"})),
        view("E09", 4),
    ]
    d = route_page(0, "accurate", "unknown", engines, calls_used=0)
    assert d.selected == ["E09"]
    assert dict(d.rejected) == {
        "E01": "health:open",
        "E02": "health:disabled",
        "E06": "health:unverified",
        "E03": "missing_capability:recognize_page",
    }


def test_budget_exhaustion_is_explicit() -> None:
    d = route_page(0, "balanced", "unknown", ENGINES, calls_used=BUDGETS["balanced"].calls_per_page)
    assert d.selected == [] and d.exhausted and d.route_reason == "budget_exhausted"
    none = route_page(0, "fast", "unknown", [view("E01", 0, "open")], calls_used=0)
    assert none.route_reason == "no_eligible_engine" and not none.exhausted


def test_family_capability_preference_and_fallback_note() -> None:
    table = view("E04", 3, caps=CAPS | {"table"})
    d = route_page(0, "fast", "statement_table", ENGINES[:3] + [table], 0, preferred_capabilities=("table",))
    assert d.selected == ["E04"]
    d2 = route_page(0, "fast", "statement_table", ENGINES[:3], 0, preferred_capabilities=("table",))
    assert d2.selected == ["E01"] and d2.notes == ["family_capability_unavailable:table"]


@given(
    st.sampled_from(sorted(MODES)),
    st.integers(0, 20),
    st.lists(st.sampled_from(["ready", "degraded", "open", "disabled"]), min_size=1, max_size=6),
)
def test_routing_never_exceeds_budget(mode: str, used: int, healths: list[str]) -> None:
    engines = [view(f"E{i:02d}", i, h) for i, h in enumerate(healths)]
    d = route_page(0, mode, "unknown", engines, calls_used=used)
    b = BUDGETS[mode]
    assert len(d.selected) <= b.engines_per_page
    assert d.calls_after <= max(used, b.calls_per_page)
    assert set(d.selected).isdisjoint(e for e, _ in d.rejected)
    assert route_page(0, mode, "unknown", engines, calls_used=used).to_json() == d.to_json()


def test_fourteen_families_plus_unknown_fallback() -> None:
    assert len([f for f in PROFILES if f != "unknown"]) == 14
    assert classify(PageSignals()) == ("unknown", ["no_positive_signal"])
    assert classify(PageSignals(page_class="native"))[0] == "born_digital"
    assert classify(PageSignals(page_class="scanned", content_class="content", table_grid=True))[0] == (
        "statement_table"
    )
    assert classify(PageSignals(aspect_ratio=4.0))[0] == "receipt_invoice"
    for fam in PROFILES.values():
        assert fam.fallback == "unknown"


def test_signals_cannot_carry_filename_vendor_or_confidence() -> None:
    for bad in ({"extension": ".pdf"}, {"filename": "a.pdf"}, {"vendor": "x"}, {"mean_confidence": 0.9}):
        with pytest.raises(ValidationError):
            PageSignals.model_validate(bad)


def test_route_is_recorded_per_page_and_independent_of_filename(app) -> None:  # type: ignore[no-untyped-def]
    doc = generate(21, pages=2)
    app.register(doc)
    routes = []
    for i, name in enumerate(["scan.pdf", "contract.PDF", "a.b.c.pdf"]):
        res = app.ctx.intake.submit(app.a.scope, name, io.BytesIO(doc.pdf), f"k{i}", {"mode": "accurate"})
        app.ctx.runner().run_until_idle()
        routes.append(_result(app, res.job_id, "recognize")["routes"])
    assert routes[0] == routes[1] == routes[2]
    assert set(routes[0]) == {"0", "1"}
    r0 = routes[0]["0"]
    assert r0["mode"] == "accurate" and r0["selected"] == ["FIXTURE"]
    assert r0["route_reason"] == f"accurate:{r0['family']}:FIXTURE"
    assert any(n.startswith("family:") for n in r0["notes"])
