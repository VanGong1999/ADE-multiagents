"""Do not turn a rejected or unverified route into evidence of a second read."""

from copy import deepcopy

import pytest
from tools.evaluate_ade_execution import item_scores, summarize

from omniocr.observability.trace import _local_route
from omniocr.routing.local import prefer_mobile, reserve_reader
from omniocr.routing.modes import RouteDecision


def test_local_grid_beats_generic_detail_without_overriding_english():
    assert prefer_mobile("chi_sim", grid=True, detail=True)
    assert prefer_mobile("chi_sim+eng", grid=True, detail=True)
    assert not prefer_mobile("chi_sim", grid=False, detail=True)
    assert not prefer_mobile("eng", grid=True, detail=True)


def failed():
    return dict(engine="E10", invocation_id="one", status="failed", error="ENGINE_TIMEOUT")


def decision():
    return RouteDecision(
        0,
        "balanced",
        "statement_table",
        ["E10"],
        [("E09", "mode:balanced_width")],
        "balanced:statement_table:E10",
        0,
        1,
        notes=["cpu:table"],
    )


@pytest.mark.parametrize(
    "fault",
    [
        "blank",
        "multi",
        "health",
        "scope",
        "rate",
        "unsupported_delivery",
        "late",
        "prior",
        "native",
        "stopped",
        "exhausted",
        "other_pair",
    ],
)
def test_reserve_cannot_expand_dispatch(fault):
    d = decision()
    outcome = {"E10": failed()}
    if fault == "multi":
        d.mode = "audit"
    if fault == "health":
        d.rejected = [("E09", "health:open")]
    if fault == "scope":
        d.rejected = [("E09", "outside_input_scope")]
    if fault == "rate":
        outcome["E10"]["error"] = "ENGINE_RATE_LIMITED"
    if fault == "unsupported_delivery":
        outcome["E10"]["error"] = "UNKNOWN_DELIVERY"
    if fault == "late":
        outcome["E10"].pop("invocation_id")
    if fault == "prior":
        d.calls_before = 1
    if fault == "native":
        outcome["PDF_TEXT"] = {"status": "ok"}
    if fault == "stopped":
        outcome["E10"]["error"] = "ENGINE_DISABLED"
    if fault == "exhausted":
        d.exhausted = True
    if fault == "other_pair":
        d.rejected = [("E02", "mode:balanced_width")]
    assert reserve_reader(d, outcome, "blank" if fault == "blank" else "content") is None


def trace():
    first = decision().to_json()
    first.update(
        selected=["E10", "E09"],
        waves=[["E10"], ["E09"]],
        calls_after=2,
        rejected=[],
        notes=["cpu:table", "cpu_reserve"],
        analysis={"strategy": "table", "content": "content", "language": "chi_sim"},
    )
    return first, dict(
        E10=failed(),
        E09=dict(engine="E09", invocation_id="two", receipt_version=2, status="ok", observations=3),
    )


@pytest.mark.parametrize(
    "fault",
    [
        "reverse",
        "same",
        "missing",
        "off",
        "unsupported",
        "parallel",
        "bad_count",
        "private",
        "wrong_grid",
        "unknown",
    ],
)
def test_do_not_display_unverified_recovery(fault):
    r, entries = trace()
    if fault == "reverse":
        r["waves"].reverse()
    if fault == "same":
        entries["E09"]["invocation_id"] = "one"
    if fault == "missing":
        del entries["E09"]["receipt_version"]
    if fault == "off":
        entries["E10"]["error"] = "KILL_SWITCH:secret"
    if fault == "unsupported":
        r["mode"] = "fast"
    if fault == "parallel":
        r["waves"] = [["E10", "E09"]]
    if fault == "bad_count":
        entries["E09"]["observations"] = True
    if fault == "private":
        r["notes"].append("cpu:limited")
    if fault == "wrong_grid":
        r["analysis"]["strategy"] = "detail"
    if fault == "unknown":
        entries["E10"]["error"] = ["ENGINE_TIMEOUT"]
    assert _local_route(r, entries) == {}


def test_avoid_claiming_success_on_empty_or_failed_second_call():
    r, entries = trace()
    entries["E09"]["observations"] = 0
    assert _local_route(r, entries)["local_route"]["recovery"]["outcome"] == "empty"
    entries["E09"].update(status="failed", error="private")
    shown = _local_route(r, entries)
    assert shown["local_route"]["recovery"]["outcome"] == "failed"
    assert "private" not in str(shown)


def test_study_keeps_missing_duplicate_and_unexpected_items():
    truth = [dict(name="Name", quantity="5", amount="42.00")]
    fields = [
        dict(name=f"line_items[{i}].{k}", normalized=v)
        for i, k, v in [
            (0, "name", "Name"),
            (0, "amount", "42.00"),
            (0, "amount", "42.00"),
            (1, "quantity", 5),
        ]
    ]
    result = item_scores(truth, fields)
    assert result["name"]["matched"] == 1 and result["quantity"]["extra"] == 1
    assert (
        result["quantity"]["missing"] == 1
        and result["amount"]["matched"] == 0
        and result["amount"]["duplicate"] == 1
    )
    row = dict(
        source=1,
        condition="balanced_e09",
        limit_units=20,
        limit_s=30,
        engines={"E09": "test"},
        line_items=result,
    )
    other = deepcopy(row)
    other.update(condition="routed", limit_units=10)
    with pytest.raises(ValueError, match="budget drift"):
        summarize([row, other], local_readers=True)
