from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from omniocr.domain.evidence import EvidenceRef, resolve_evidence
from omniocr.domain.ir import (
    Atom,
    Candidate,
    DocumentRevision,
    PageIR,
    codepoint_to_utf16,
    utf16_to_codepoint,
)
from omniocr.domain.states import InvalidTransition, JobStatus, PageOutcome, check_job_transition

pytestmark = pytest.mark.unit

POLY = [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (0.0, 5.0)]
TEXT = "合同编号𠮷A1"


def _rev(**over: object) -> DocumentRevision:
    cand = Candidate(
        candidate_id="c1",
        engine_id="FIXTURE",
        engine_version="1",
        attempt_id="a1",
        page_index=0,
        granularity="line",
        text=TEXT,
        polygon=POLY,
        localization="native",
    )
    block = Atom(
        atom_id="b1",
        parent_id=None,
        page_index=0,
        kind="block",
        reading_order=0,
        text=TEXT,
        text_span=(0, len(TEXT)),
        polygon=POLY,
        localization="native",
        granularity="block",
    )
    line = Atom(
        atom_id="l1",
        parent_id="b1",
        page_index=0,
        kind="line",
        reading_order=0,
        text=TEXT,
        text_span=(0, len(TEXT)),
        polygon=POLY,
        localization="native",
        granularity="line",
        candidate_ids=["c1"],
    )
    data: dict[str, object] = dict(
        document_id="d1",
        revision=1,
        source_sha256="s" * 64,
        text_stream_id="t1",
        text=TEXT,
        candidates=[cand],
        pages=[
            PageIR(
                page_index=0,
                width_px=100,
                height_px=100,
                render_dpi=150,
                render_artifact_id="art1",
                render_sha256="r" * 64,
                outcome=PageOutcome.OK,
                atoms=[block, line],
            )
        ],
    )
    data.update(over)
    return DocumentRevision.model_validate(data)


def _ref(**over: object) -> EvidenceRef:
    data: dict[str, object] = dict(
        document_id="d1",
        revision=1,
        page_index=0,
        atom_id="l1",
        source_sha256="s" * 64,
        candidate_id="c1",
        artifact_id="art1",
        transform_chain_id=None,
        text_span=(4, 5),
        text_stream_id="t1",
        polygon=POLY,
        granularity="line",
        localization="native",
        error_bound_px=None,
    )
    data.update(over)
    return EvidenceRef.model_validate(data)


def test_valid_revision_and_non_bmp_span() -> None:
    rev = _rev()
    res = resolve_evidence(_ref(), rev, {0: "art1"})
    assert res.ok and res.text == "𠮷"
    assert codepoint_to_utf16(TEXT, 5) == 6
    assert utf16_to_codepoint(TEXT, 6) == 5
    with pytest.raises(ValueError):
        utf16_to_codepoint(TEXT, 5)


def test_illegal_parent_and_bad_span_rejected() -> None:
    bad_parent = Atom(
        atom_id="w1",
        parent_id="b1",
        page_index=0,
        kind="word",
        reading_order=0,
        text="合",
        granularity="word",
    )
    with pytest.raises(ValueError, match="cannot be child"):
        _rev(
            pages=[
                PageIR(
                    page_index=0,
                    width_px=1,
                    height_px=1,
                    render_dpi=None,
                    render_artifact_id=None,
                    render_sha256=None,
                    outcome=PageOutcome.OK,
                    atoms=[
                        Atom(
                            atom_id="b1",
                            parent_id=None,
                            page_index=0,
                            kind="block",
                            reading_order=0,
                            granularity="block",
                        ),
                        bad_parent,
                    ],
                )
            ]
        )
    bad_span = Atom(
        atom_id="b1",
        parent_id=None,
        page_index=0,
        kind="block",
        reading_order=0,
        text="X",
        text_span=(0, 1),
        granularity="block",
    )
    with pytest.raises(ValueError, match="span text mismatch"):
        _rev(
            pages=[
                PageIR(
                    page_index=0,
                    width_px=1,
                    height_px=1,
                    render_dpi=None,
                    render_artifact_id=None,
                    render_sha256=None,
                    outcome=PageOutcome.OK,
                    atoms=[bad_span],
                )
            ]
        )
    with pytest.raises(ValueError):
        Atom(
            atom_id="x",
            parent_id=None,
            page_index=0,
            kind="block",
            reading_order=0,
            text_span=(3, 1),
            granularity="block",
        )


def test_missing_geometry_must_be_unavailable() -> None:
    with pytest.raises(ValueError):
        Candidate(
            candidate_id="c",
            engine_id="e",
            engine_version=None,
            attempt_id="a",
            page_index=0,
            granularity="line",
            text="x",
            polygon=None,
            localization="native",
        )
    c = Candidate(
        candidate_id="c",
        engine_id="e",
        engine_version=None,
        attempt_id="a",
        page_index=0,
        granularity="line",
        text="x",
        polygon=None,
        localization="unavailable",
    )
    assert c.native_scores == [] and c.p_correct is None


def test_probability_requires_calibration() -> None:
    with pytest.raises(ValueError, match="calibration"):
        Candidate(
            candidate_id="c",
            engine_id="e",
            engine_version=None,
            attempt_id="a",
            page_index=0,
            granularity="line",
            text="x",
            polygon=None,
            localization="unavailable",
            p_correct=0.9,
        )


@pytest.mark.parametrize(
    "over,reason",
    [
        ({"revision": 2}, "revision_mismatch"),
        ({"source_sha256": "x" * 64}, "source_hash_mismatch"),
        ({"atom_id": "zz"}, "unknown_atom"),
        ({"artifact_id": "other"}, "artifact_mismatch"),
        ({"granularity": "word"}, "granularity_mismatch"),
        ({"candidate_id": "c9"}, "candidate_not_attached"),
        ({"text_span": (0, 99)}, "span_out_of_range"),
        ({"text_stream_id": "t2"}, "text_stream_mismatch"),
    ],
)
def test_evidence_resolution_failures(over: dict[str, object], reason: str) -> None:
    res = resolve_evidence(_ref(**over), _rev(), {0: "art1"})
    assert not res.ok and res.reason == reason


def test_job_transitions() -> None:
    check_job_transition(JobStatus.QUEUED, JobStatus.RUNNING)
    with pytest.raises(InvalidTransition):
        check_job_transition(JobStatus.SUCCEEDED, JobStatus.RUNNING)
    with pytest.raises(InvalidTransition):
        check_job_transition(JobStatus.CANCELLED, JobStatus.SUCCEEDED)


@given(st.text())
def test_utf16_roundtrip(text: str) -> None:
    for i in range(len(text) + 1):
        assert utf16_to_codepoint(text, codepoint_to_utf16(text, i)) == i
