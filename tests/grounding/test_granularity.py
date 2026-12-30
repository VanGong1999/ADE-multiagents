"""FR-14.1: granularity and localisation never exceed the evidence."""

from __future__ import annotations

from omniocr.domain.ir import Atom, Candidate
from omniocr.grounding.atoms import (
    admit,
    admit_revision,
    check_children,
    coverage,
    estimate_children,
    looks_uniform_split,
)

LINE = [(10.0, 10.0), (210.0, 10.0), (210.0, 30.0), (10.0, 30.0)]


def cand(cid: str, gran: str, poly=LINE, loc="native") -> Candidate:  # type: ignore[no-untyped-def]
    return Candidate(
        candidate_id=cid,
        engine_id="E",
        engine_version="1",
        attempt_id="a",
        page_index=0,
        granularity=gran,
        text="x",
        polygon=poly,
        localization=loc if poly else "unavailable",
    )


def atom(aid: str, kind: str, gran: str, poly, loc: str, cids=(), parent=None, bound=None) -> Atom:  # type: ignore[no-untyped-def]
    return Atom(
        atom_id=aid,
        parent_id=parent,
        page_index=0,
        kind=kind,
        reading_order=0,
        polygon=poly,
        localization=loc,
        granularity=gran,
        candidate_ids=list(cids),
        error_bound_px=bound,
    )


def even_chars(text: str) -> list[list[tuple[float, float]]]:
    w = 200 / len(text)
    return [
        [(10 + i * w, 10.0), (10 + (i + 1) * w, 10.0), (10 + (i + 1) * w, 30.0), (10 + i * w, 30.0)]
        for i in range(len(text))
    ]


def test_line_evidence_supports_native_line() -> None:
    cs = {"c1": cand("c1", "line")}
    assert admit(atom("l", "line", "line", LINE, "native", ["c1"]), cs).ok


def test_even_char_split_claimed_native_is_rejected() -> None:
    cs = {"c1": cand("c1", "line")}
    chars = [
        atom(f"ch{i}", "character", "character", p, "native", ["c1"], parent="w")
        for i, p in enumerate(even_chars("INVOICE"))
    ]
    adm = admit(chars[0], cs)
    assert not adm.ok and adm.reason == "granularity_exceeds_evidence" and adm.localization == "estimated"
    assert looks_uniform_split([c.polygon for c in chars if c.polygon])
    errs = check_children(atom("w", "word", "word", LINE, "native", ["c1"]), chars, cs)
    assert any("uniform_split_claimed_as_measured" in e for e in errs)


def test_estimated_split_is_admitted_only_with_bound() -> None:
    parent = atom("l", "line", "line", LINE, "native", ["c1"])
    est = estimate_children(parent, ["Total", "Due", "42.00"], "word")
    assert all(e["localization"] == "estimated" and e["error_bound_px"] for e in est)
    cs = {"c1": cand("c1", "line")}
    ok = atom(
        "w0",
        "word",
        "word",
        est[0]["polygon"],
        "estimated",
        ["c1"],
        parent="l",  # type: ignore[arg-type]
        bound=est[0]["error_bound_px"],
    )
    assert admit(ok, cs).ok
    unbounded = atom("w1", "word", "word", est[1]["polygon"], "estimated", ["c1"], parent="l")  # type: ignore[arg-type]
    assert admit(unbounded, cs).reason == "estimated_without_error_bound"


def test_measured_word_boxes_are_not_mistaken_for_uniform_split() -> None:
    polys = [
        [(10, 10), (60, 10), (60, 30), (10, 30)],
        [(70, 11), (95, 11), (95, 30), (70, 30)],
        [(104, 10), (180, 10), (180, 31), (104, 31)],
    ]
    assert not looks_uniform_split(polys)  # type: ignore[arg-type]
    cs = {f"w{i}": cand(f"w{i}", "word", p) for i, p in enumerate(polys)}  # type: ignore[arg-type]
    assert all(
        admit(atom(f"a{i}", "word", "word", p, "native", [f"w{i}"]), cs).ok for i, p in enumerate(polys)
    )


def test_missing_polygon_semantics() -> None:
    assert admit(atom("l", "line", "line", None, "unavailable"), {}).ok
    assert admit(atom("l", "line", "line", LINE, "native", ["ghost"]), {}).reason == "unknown_candidate"


def test_container_hull_needs_measured_children() -> None:
    blk = atom("b", "block", "block", LINE, "native")
    assert not admit(blk, {}).ok
    assert admit(blk, {}, children_measured=True).ok


def test_aligned_record_grants_alignment_granularity() -> None:
    cs = {"c1": cand("c1", "line", None, "unavailable")}
    a = atom("l", "line", "line", LINE, "aligned", ["c1"])
    assert not admit(a, cs).ok
    assert admit(a, cs, aligned_at="line").ok


def test_pipeline_revision_is_admissible(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import select
    from tests.conftest import _make_app

    from omniocr.app_context import build_context
    from omniocr.data_factory.synth import generate
    from omniocr.domain.ir import DocumentRevision
    from omniocr.storage.models import RevisionRow

    ctx = build_context(tmp_path / "var")
    app = _make_app(ctx)
    app.submit(generate(3, pages=1), "k")
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        bundle = s.execute(select(RevisionRow)).scalars().one().ir
    rev = DocumentRevision.model_validate(bundle["document"])
    assert admit_revision(rev) == []
    cov = coverage([a for p in rev.pages for a in p.atoms])
    assert cov["line"]["native"] > 0 and "character" not in cov
