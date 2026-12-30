"""CV operator register (CV01–42). ``enabled`` defaults to False for every pixel-changing operator until a
development-split ablation shows a recognition gain; decode/guard/diagnostic roles run by contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from omniocr.cv import geometry_ops as geo
from omniocr.cv import photometric as ph
from omniocr.cv import structure as st
from omniocr.cv.base import Operator

Role = Literal["decode", "guard", "diagnostic", "enhancement", "experimental"]


@dataclass(frozen=True)
class Entry:
    cv_id: str
    name: str
    priority: str
    role: Role
    module: str
    operator: Operator | None
    tests: str
    enabled: bool
    ablation: str | None = None


def _e(op: Operator, role: Role, tests: str, enabled: bool = False) -> Entry:
    return Entry(op.op_id, op.name, op.priority, role, type(op).__module__, op, tests, enabled)


_OPS: list[Entry] = [
    _e(geo.Orientation(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.Deskew(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.Perspective(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.Dewarp(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(ph.BackgroundNormalize(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Clahe(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Gamma(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Glare(), "diagnostic", "tests/cv/test_cv_photometric.py", True),
    _e(ph.ImpulseDenoise(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.NlmDenoise(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Deblock(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Unsharp(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.MotionDeblur(), "experimental", "tests/cv/test_cv_contract.py"),
    _e(ph.Binarize(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Polarity(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.Morphology(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.RedStamp(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.ColorLayers(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.WatermarkLayer(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(ph.BleedThrough(), "enhancement", "tests/cv/test_cv_photometric.py"),
    _e(geo.BorderCrop(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.SmallTextUpscale(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.Tiling(), "guard", "tests/cv/test_cv_geometry.py", True),
    _e(st.LinedTable(), "diagnostic", "tests/cv/test_cv_structure.py", True),
    _e(st.LinelessTable(), "diagnostic", "tests/cv/test_cv_structure.py", True),
    _e(geo.SpreadSplit(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.LocalOrientation(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(st.HandwritingRoi(), "diagnostic", "tests/cv/test_cv_structure.py", True),
    _e(st.ScreenCapture(), "enhancement", "tests/cv/test_cv_structure.py"),
    _e(st.FormulaRoi(), "enhancement", "tests/cv/test_cv_structure.py"),
    _e(st.Occlusion(), "diagnostic", "tests/cv/test_cv_structure.py", True),
]

_EXTRA: list[Entry] = [
    Entry(
        "CV32", "learned_restoration", "P2", "experimental", "-", None, "tests/cv/test_cv_contract.py", False
    ),
    Entry(
        "CV33",
        "bit_depth_photometric",
        "P0",
        "decode",
        "omniocr.cv.decode",
        None,
        "tests/cv/test_input_boundaries.py",
        True,
    ),
    Entry(
        "CV34",
        "alpha_icc",
        "P0",
        "decode",
        "omniocr.cv.decode",
        None,
        "tests/cv/test_input_boundaries.py",
        True,
    ),
    _e(geo.MirrorCandidate(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(st.PageContent(), "diagnostic", "tests/cv/test_cv_structure.py", True),
    _e(st.RoiGuard(), "guard", "tests/cv/test_cv_structure.py", True),
    _e(geo.MultiSheet(), "enhancement", "tests/cv/test_cv_geometry.py"),
    _e(geo.Anisotropy(), "enhancement", "tests/cv/test_cv_geometry.py"),
    Entry(
        "CV40",
        "bounds_and_tiles",
        "P1",
        "guard",
        "omniocr.cv.base+geometry_ops.Tiling",
        None,
        "tests/cv/test_cv_contract.py",
        True,
    ),
    _e(st.StrikeAnnotations(), "diagnostic", "tests/cv/test_cv_structure.py", True),
    _e(st.FormControls(), "diagnostic", "tests/cv/test_cv_structure.py", True),
]

REGISTRY: dict[str, Entry] = {e.cv_id: e for e in sorted(_OPS + _EXTRA, key=lambda e: int(e.cv_id[2:]))}


def operator(cv_id: str) -> Operator:
    e = REGISTRY[cv_id]
    if e.operator is None:
        raise KeyError(f"{cv_id} has no pixel operator ({e.role})")
    return e.operator


def check() -> None:
    ids = [f"CV{i:02d}" for i in range(1, 43)]
    missing = [i for i in ids if i not in REGISTRY]
    if missing:
        raise AssertionError(f"CV register incomplete: {missing}")
    for e in REGISTRY.values():
        if e.role == "enhancement" and e.enabled and not e.ablation:
            raise AssertionError(f"{e.cv_id} enabled without ablation evidence")
        if e.role == "experimental" and e.enabled:
            raise AssertionError(f"{e.cv_id} experimental must stay disabled")


check()
