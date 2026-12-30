"""FR-15.1-15.5 policy pieces in isolation: diagnosis merging, cascade, ranking, budget stops, and
evidence-based acceptance."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from omniocr.extraction.synthetic import Builder
from omniocr.fusion.coverage import coverage_report, end_residuals
from omniocr.intake.sandbox import SandboxError, run_worker
from omniocr.repair.accept import NewLine, accept_conflict_evidence, accept_missing_region
from omniocr.repair.actions import Capabilities, RepairAction, cascade, rank
from omniocr.repair.diagnose import Diagnosis, diagnose, merge_row_gaps
from omniocr.repair.state import RepairBudget, fingerprint

pytestmark = pytest.mark.unit


def _d(i: str, kind: str = "missing_region", sev: str = "high", crit: bool = False, region=(0, 0, 10, 10)):  # type: ignore[no-untyped-def]
    return Diagnosis(i, kind, 0, region, ["X"], {}, sev, [], crit)  # type: ignore[arg-type]


def test_row_gaps_merge_but_separate_rows_do_not() -> None:
    words = [(10.0, 100.0, 50.0, 120.0), (60.0, 101.0, 90.0, 119.0), (100.0, 100.0, 140.0, 121.0)]
    other_row = [(10.0, 200.0, 50.0, 220.0)]
    far = [(900.0, 100.0, 950.0, 120.0)]
    assert merge_row_gaps(words + other_row + far) == [
        (10.0, 100.0, 140.0, 121.0),
        (900.0, 100.0, 950.0, 120.0),
        (10.0, 200.0, 50.0, 220.0),
    ]


def test_action_allowlist() -> None:
    with pytest.raises(ValueError, match="not allowlisted"):
        RepairAction("shell", "d", {}, 0, "x")
    with pytest.raises(ValueError):
        RepairAction("roi_variant_recognize_with_eval", "d", {}, 0, "x")


def test_cascade_order_and_recorded_skips() -> None:
    caps = Capabilities({"A": "lin-a", "B": "lin-b"}, frozenset({"A", "B"}))
    acts = cascade(_d("g"), caps, {"lin-a"})
    assert [a.kind for a in acts] == [
        "roi_recognize",
        "roi_variant_recognize",
        "independent_engine_roi",
        "human_review",
    ]
    assert acts[0].params["engine"] == "A" and acts[2].params["engine"] == "B"
    assert acts[1].params["variant"] == "CV22"
    assert ("g", "native_text_roi:no_trusted_text_layer") in caps.skipped


def test_conflicts_never_reuse_the_same_lineage() -> None:
    caps = Capabilities({"A": "lin-a", "A2": "lin-a", "U": None}, frozenset({"A", "A2", "U"}))
    acts = cascade(_d("c", "critical_conflict"), caps, {"lin-a"})
    assert [a.kind for a in acts] == ["human_review"]
    assert ("c", "independent_engine_roi:no_independent_lineage") in caps.skipped


def test_unlocalized_gap_cannot_run_roi() -> None:
    caps = Capabilities({"A": "lin-a"}, frozenset({"A"}))
    acts = cascade(_d("g", region=None), caps, {"lin-a"})
    assert [a.kind for a in acts] == ["human_review"]


def test_rank_is_critical_then_severity_then_area_then_id() -> None:
    ds = [
        _d("small", region=(0, 0, 10, 10)),
        _d("big", region=(0, 0, 100, 100)),
        _d("low", sev="low", region=(0, 0, 500, 500)),
        _d("crit", sev="medium", crit=True),
    ]
    assert [d.diagnosis_id for d in rank(ds, {0: 1e6})] == ["crit", "big", "small", "low"]
    assert rank(ds, {0: 1e6}) == rank(list(reversed(ds)), {0: 1e6})


def test_budget_rounds_dedupe_page_cap_and_deadline() -> None:
    now = [0.0]
    b = RepairBudget({0: 3}, rounds_per_roi=2, wall_s=10, clock=lambda: now[0])
    f1 = fingerprint("roi_recognize", "A", (0, 0, 5, 5), "sha", {})
    f2 = fingerprint("roi_variant_recognize", "A", (0, 0, 5, 5), "sha", {"variant": "CV22"})
    f3 = fingerprint("independent_engine_roi", "B", (0, 0, 5, 5), "sha", {})
    assert b.check("d", 0, f1, 1) is None
    b.charge("d", 0, f1, 1)
    assert b.check("d", 0, f1, 1) == "duplicate_fingerprint"
    b.charge("d", 0, f2, 1)
    assert b.check("d", 0, f3, 1) == "roi_rounds_exhausted"
    assert b.check("e", 0, f3, 1) is None
    b.charge("e", 0, f3, 1)
    assert b.check("f", 0, "other", 1) == "page_budget_exhausted"
    assert b.charged == 3 and b.page_cap[0] == 0
    now[0] = 11
    assert b.check("g", 1, "x", 0) == "deadline"


def test_missing_region_acceptance_needs_localized_text_inside_the_roi() -> None:
    gap, crop = (100.0, 100.0, 200.0, 120.0), (90.0, 90.0, 210.0, 130.0)
    good = NewLine("c1", "hello", (100.0, 100.0, 200.0, 120.0), "fx")
    assert accept_missing_region(gap, crop, [good]).accepted
    assert accept_missing_region(gap, crop, []).reason == "empty_result"
    assert (
        accept_missing_region(gap, crop, [NewLine("c", "hi", None, "fx")]).reason
        == "no_localized_text_in_roi"
    )
    outside = NewLine("c", "hi", (300.0, 300.0, 400.0, 320.0), "fx")
    assert accept_missing_region(gap, crop, [outside]).reason == "no_localized_text_in_roi"
    partial = NewLine("c", "hi", (100.0, 100.0, 120.0, 120.0), "fx")
    assert accept_missing_region(gap, crop, [partial]).reason == "no_improvement"
    blank = NewLine("c", "  ", gap, "fx")
    assert accept_missing_region(gap, crop, [blank]).reason == "no_localized_text_in_roi"


def test_dropped_edge_glyph_is_a_gap_even_when_the_ink_word_is_mostly_covered() -> None:
    ink = (135.0, 354.0, 260.0, 382.0)
    line = (171.0, 354.0, 534.0, 382.0)
    assert end_residuals(ink, [line]) == [(135.0, 354.0, 171.0, 382.0)]
    assert end_residuals(ink, [(145.0, 354.0, 534.0, 382.0)]) == []  # under one glyph: box slack
    assert end_residuals(ink, [(135.0, 400.0, 534.0, 428.0)]) == []  # another row does not count
    rep = coverage_report([line], {"ink": [ink]})
    assert rep.status == "gaps" and rep.sources[0].covered == 1
    assert coverage_report([(135.0, 354.0, 534.0, 382.0)], {"ink": [ink]}).status == "complete"


def test_gap_beside_a_line_becomes_a_single_line_reread_of_the_whole_row() -> None:
    rev = Builder([["开票日期：2021年", "下一行"]]).build()
    gap, far = (120.0, 10.0, 135.0, 30.0), (500.0, 200.0, 540.0, 220.0)
    cov = {"0": {"status": "gaps", "gap_regions": [list(gap), list(far)], "sources": []}}
    by = {d.region: d for d in diagnose(rev, {"coverage": cov}, {}, [])}
    row = by[(10.0, 10.0, 135.0, 30.0)]
    assert row.atom_ids == ["p0-l0"] and "ROW_TRUNCATED" in row.reason_codes
    assert row.evidence["gap"] == list(gap) and row.evidence["row_chars"] == 10
    assert by[far].atom_ids == [] and "gap" not in by[far].evidence
    caps = Capabilities({"A": "lin-a", "B": "lin-b"}, frozenset({"A", "B"}))
    acts = cascade(row, caps, {"lin-a"})
    assert [a.params.get("layout") for a in acts[:3]] == ["line", "line", "line"]
    assert "layout" not in cascade(by[far], caps, {"lin-a"})[0].params


def test_row_reread_must_add_characters_to_replace_the_row() -> None:
    gap, crop = (100.0, 100.0, 120.0, 120.0), (90.0, 90.0, 400.0, 130.0)
    same = NewLine("c", "票日期", (100.0, 100.0, 390.0, 120.0), "fx")
    longer = NewLine("c", "开票日期", (100.0, 100.0, 390.0, 120.0), "fx")
    assert accept_missing_region(gap, crop, [same], row_chars=3).reason == "row_not_extended"
    v = accept_missing_region(gap, crop, [longer], row_chars=3)
    assert v.accepted and v.evidence_change["row_chars_after"] == 4


def test_conflict_acceptance_requires_independent_lineage() -> None:
    same = [NewLine("c", "1,234.00", None, "lin-a")]
    unknown = [NewLine("c", "1,234.00", None, None)]
    indep = [NewLine("c", "1,234.00", None, "lin-b")]
    assert accept_conflict_evidence({"lin-a"}, same).reason == "not_independent"
    assert accept_conflict_evidence({"lin-a"}, unknown).reason == "not_independent"
    assert accept_conflict_evidence({"lin-a"}, indep).accepted


def test_sandbox_crop_bounds_variant_and_budget(tmp_path: Path) -> None:
    img = np.full((200, 300, 3), 255, np.uint8)
    cv2.putText(img, "Ab", (20, 120), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 4)
    src = tmp_path / "p.png"
    cv2.imwrite(str(src), img)
    out = tmp_path / "o.png"
    ok = run_worker(["crop", str(src), "10", "40", "150", "160", "none", "1000000", str(out)])
    assert ok["ok"] and (ok["width_px"], ok["height_px"]) == (140, 120) and ok["factor"] == 1.0
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    for args, code in [
        (["0", "0", "400", "10", "none", "1000000"], "BAD_INVOCATION"),
        (["0", "0", "10", "10", "CV99", "1000000"], "BAD_INVOCATION"),
        (["0", "0", "300", "200", "none", "100"], "PIXEL_BUDGET_EXCEEDED"),
    ]:
        with pytest.raises(SandboxError) as e:
            run_worker(["crop", str(src), *args, str(out)])
        assert e.value.code == code
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"\x89PNG\r\n\x1a\nnot really")
    with pytest.raises(SandboxError) as e:
        run_worker(["crop", str(junk), "0", "0", "1", "1", "none", "100", str(out)])
    assert e.value.code == "PAGE_RENDER_FAILED"


def test_row_reread_preserves_existing_number_in_its_localized_line() -> None:
    crop = (0.0, 0.0, 240.0, 50.0)
    old = (40.0, 10.0, 180.0, 30.0)
    gap = (25.0, 10.0, 40.0, 30.0)
    for before, after in (
        ("金额：100.25", "合同金额：900.25"),
        ("100", "金额：1000"),
        ("100", "金额：-100"),
        ("100", "金额：≤100"),
        ("金额：100", "合同金额：1000 元（另列100）"),
    ):
        line = NewLine("r", after, (24, 10, 185, 30), "fx")
        verdict = accept_missing_region(
            gap, crop, [line], row_chars=len(before), protected_rows=[(old, before)]
        )
        assert not verdict.accepted and verdict.reason == "existing_row_value_changed"
    restored = NewLine("r", "合同金额：100.25", (24, 10, 185, 30), "fx")
    assert accept_missing_region(
        gap, crop, [restored], row_chars=8, protected_rows=[(old, "金额：100.25")]
    ).accepted


def test_digit_check_is_one_local_call_then_review() -> None:
    caps = Capabilities({"X": "a", "E09": "b"}, frozenset({"X", "E09"}))
    actions = cascade(_d("digit", "amount_digit"), caps, {"a", "b"})
    assert [a.kind for a in actions] == ["roi_recognize", "human_review"]
    assert actions[0].params == {"engine": "E09", "layout": "amount"}
    assert [a.kind for a in cascade(_d("digit", "amount_digit"), caps, {"a"})] == ["human_review"]


def test_digit_suggestion_requires_a_complete_unsigned_decimal_and_same_suffix() -> None:
    from omniocr.repair.amount import leading_digit_candidate

    assert leading_digit_candidate("合同金额：半78,905.61", "178905.61")
    for candidate in (
        "78,905.61",
        "078,905.61",
        "178,905.60",
        "1 78,905.61",
        "178,905",
        "-178,905.61",
        "178,905.61元",
        "178,90,5.61",
        "1178905.61",
        "1e5",
        "(178,905.61)",
    ):
        assert not leading_digit_candidate("金额:78,905.61", candidate)
    assert not leading_digit_candidate("金额:-78,905.61", "178905.61")
    assert not leading_digit_candidate("金额:−78,905.61", "178905.61")


def test_digit_crop_keeps_a_separate_prefix_and_excludes_the_label() -> None:
    from omniocr.domain.ir import Atom
    from omniocr.repair.amount import amount_target

    line = Atom(
        atom_id="a",
        parent_id=None,
        page_index=0,
        kind="line",
        granularity="line",
        reading_order=0,
        text="金额:半78,905.61",
        polygon=[(0, 10), (200, 10), (200, 30), (0, 30)],
        attributes={"amount_digit_alert": True},
        candidate_ids=["source"],
    )
    words = [
        Atom(
            atom_id=f"w{i}",
            parent_id="a",
            page_index=0,
            kind="word",
            granularity="word",
            reading_order=i,
            text=text,
            polygon=[(x, 12), (end, 12), (end, 29), (x, 29)],
        )
        for i, (text, x, end) in enumerate([("金额:", 0, 45), ("半", 52, 70), ("78,905.61", 71, 200)])
    ]
    assert amount_target(line, words) == (52, 10, 200, 30)
    assert amount_target(line, words[-1:]) is None
    assert amount_target(line, words[:-1]) is None
    assert amount_target(line.model_copy(update={"attributes": {}}), words) is None


def test_ambiguous_prefix_only_accepts_a_separate_reading_of_the_entire_number() -> None:
    from omniocr.repair.amount import ambiguous_prefix, leading_digit_candidate

    for line in ("价款:半L107,340.19", "合计：￥ I 107340.19", "合同金额:羊l107,340.19"):
        assert ambiguous_prefix(line)
        assert leading_digit_candidate(line, "107340.19")
        assert leading_digit_candidate(line, "107,340.19")
        for reread in ("1107340.19", "107340.18", "107340", "-107340.19", "(107340.19)", "107,340.19元"):
            assert not leading_digit_candidate(line, reread)
    for line in (
        "合同编号:半L107,340.19",
        "金额:-半L107,340.19",
        "金额:半L107,34.19",
        "金额:半L107,340.19元",
        "金额:USD107,340.19",
        "金额:半L107,340.19 2.00",
    ):
        assert not ambiguous_prefix(line)


def test_conflicting_invoice_prefix_requires_located_summary_and_full_reread() -> None:
    from omniocr.repair.amount import invoice_total_candidate

    original = "价税合计（小写）:￥I4,500.89"
    net = ("合计金额:¥13,500.89", True)
    tax = ("合计税额：1,000.00", True)
    gross = (original, True)
    page = [net, tax, gross]
    assert invoice_total_candidate(original, "14,500.89", page)
    for other in (
        [net, gross],
        [tax, gross],
        page + [net],
        page + [gross],
        [net, ("合计税额:1000.00", False), gross],
        [net, ("合计税额:999.99", True), gross],
        [net, ("合计税额:-1,000.00", True), gross],
        [net, ("合计税额:1,000.00元", True), gross],
        [net, tax],
        [net, gross, tax],
    ):
        assert not invoice_total_candidate(original, "14,500.89", other)
    for reading in ("4,500.89", "24,500.89", "14,500.88", "14500.89元", "-14500.89"):
        assert not invoice_total_candidate(original, reading, page)
    assert not invoice_total_candidate("合同金额：￥L4,500.89", "14500.89", page)


def test_tilted_amount_prefix_cannot_support_adding_a_digit_or_changing_the_suffix():
    from omniocr.repair.amount import ambiguous_prefix, leading_digit_candidate

    line = "金额:站L118,169.14"
    assert ambiguous_prefix(line)
    assert leading_digit_candidate(line, "118169.14")
    for other in ("1118169.14", "18169.14", "118169.15", "-118169.14", "118169.14元"):
        assert not leading_digit_candidate(line, other)
    for invalid in (
        "金额:负L118,169.14",
        "价税合计:站L118,169.14",
        "金额:站I118,169.14",
        "合同编号:站L118,169.14",
        "金额:站L-118,169.14",
    ):
        assert not ambiguous_prefix(invalid)


def test_bounded_vertical_labels_precede_large_blank_gap_within_page_budget():
    cases = [
        _d("critical", crit=True),
        _d("gap", region=(0, 0, 500, 300)),
        _d("title", "vertical_stack", "medium"),
    ]
    for cell in ("buyer", "seller"):
        target = _d(cell, "vertical_stack", "medium")
        target.evidence["cell"] = cell
        cases.append(target)
    assert [d.diagnosis_id for d in rank(cases, {0: 1e6})] == ["critical", "buyer", "seller", "gap", "title"]
