"""FR-36.4: compound degradations are regression-checked against the untouched view with the same input,
harm is attributed by leave-one-out to one operator, and that operator is switched off for the bucket
through a logged, reversible switch. Real registry operators run alongside a deliberately harmful one."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv.registry import REGISTRY
from omniocr.routing.guards import COMPOUNDS, Switchboard, evaluate_case, guard

pytestmark = pytest.mark.integration

CLEAN = fx.text_page(700, 900, lines=12, seed=3)


def ink(img: np.ndarray) -> np.ndarray:
    """Local (adaptive) ink mask, so glare and fading do not flip a global threshold."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    m = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 8)
    return m > 0


TRUTH = ink(CLEAN.image)


def text_f1(img: np.ndarray) -> float:
    m = ink(img)
    tp = float(np.logical_and(m, TRUTH).sum())
    p = tp / max(1.0, float(m.sum()))
    r = tp / max(1.0, float(TRUTH.sum()))
    return 0.0 if p + r == 0 else 2 * p * r / (p + r)


def real(cv_id: str):  # type: ignore[no-untyped-def]
    op = REGISTRY[cv_id].operator
    assert op is not None

    def run(img: np.ndarray) -> np.ndarray:
        v = op.apply(img)
        out = v.image
        if out is None or out.shape[:2] != img.shape[:2]:
            return img
        return cv2.cvtColor(out, cv2.COLOR_GRAY2BGR) if out.ndim == 2 else out[..., :3]

    return run


def over_erode(img: np.ndarray) -> np.ndarray:
    return cv2.dilate(img, np.ones((5, 5), np.uint8))  # thins dark strokes away


def cases() -> list[tuple[str, str, np.ndarray]]:
    page = CLEAN.image
    back = fx.text_page(700, 900, lines=12, seed=9).image
    return [
        ("seal_fade_glare", "seal+fade+glare", fx.glare(fx.low_contrast(fx.stamp(page)))),
        ("bleed_gutter", "vertical+bleed+gutter", fx.bleed_through(page, back)),
        ("crop_stretch", "crop+stretch+template", fx.occlude(page, (0.0, 0.0, 1.0, 0.06))),
        ("dense_mixed", "dense+long+mixed_orientation", fx.invert_region(page, 0.25)),
        ("transparent_16bit", "transparent_mark+16bit", fx.watermark(page)),
    ]


OPS = [("CV17", real("CV17")), ("CV06", real("CV06")), ("harmful_erode", over_erode)]


def test_every_registered_compound_has_a_case() -> None:
    assert {c for _, c, _ in cases()} == set(COMPOUNDS)


def test_harm_is_attributed_and_rolled_back_per_bucket() -> None:
    board = Switchboard()
    results = guard(cases(), OPS, text_f1, board)
    names = [n for n, _ in OPS]
    for r in results:
        active = [(n, f) for n, f in OPS if n in board.ops_for(r.compound, names)]
        img = next(i for cid, _, i in cases() if cid == r.case_id)
        after = evaluate_case(r.case_id, r.compound, img, active, text_f1)
        assert not after.harmed, (r.case_id, after)
        assert "harmful_erode" not in board.ops_for(r.compound, names)
    disables = [e for e in board.log if e["action"] == "disable"]
    assert {e["op"] for e in disables} >= {"harmful_erode"}
    assert all("->" in str(e["reason"]) for e in disables)  # before/after numbers kept


def test_attribution_blames_the_harmful_operator_first() -> None:
    cid, compound, img = cases()[0]
    r = evaluate_case(cid, compound, img, OPS, text_f1)
    assert r.harmed and r.blamed == "harmful_erode"
    assert r.attribution["harmful_erode"] == max(r.attribution.values())


def test_rollback_is_scoped_reversible_and_reproducible() -> None:
    board = Switchboard()
    names = [n for n, _ in OPS]
    first = guard(cases()[:1], OPS, text_f1, board)
    assert "harmful_erode" not in board.ops_for("seal+fade+glare", names)
    assert board.ops_for("vertical+bleed+gutter", names) == names  # other buckets untouched
    board.restore("seal+fade+glare")
    assert board.ops_for("seal+fade+glare", names) == names
    again = guard(cases()[:1], OPS, text_f1, Switchboard())
    assert [(r.baseline, r.chain, r.blamed) for r in first] == [
        (r.baseline, r.chain, r.blamed) for r in again
    ]


def test_unregistered_compound_is_refused() -> None:
    with pytest.raises(KeyError):
        evaluate_case("x", "made-up", CLEAN.image, OPS, text_f1)
