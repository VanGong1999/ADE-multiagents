"""FR-14.1: atom granularity and localisation never exceed the evidence that produced them.

An atom may claim ``native``/``aligned`` localisation at granularity G only if a supporting candidate
(or an alignment record) actually measured a polygon at G. Polygons synthesised from a coarser box —
e.g. splitting a line box evenly by character count — are at best ``estimated`` with an error bound,
and are rejected outright when they masquerade as measured.
"""

from __future__ import annotations

from dataclasses import dataclass

from omniocr.domain.geometry import Point, polygon_bbox
from omniocr.domain.ir import Atom, Candidate, DocumentRevision, Granularity, Localization

GRAN_RANK: dict[Granularity, int] = {"page": 0, "block": 1, "line": 2, "word": 3, "character": 4, "cell": 2}
MEASURED: frozenset[Localization] = frozenset({"native", "aligned"})
UNIFORM_TOL = 0.02


@dataclass(frozen=True)
class Admission:
    ok: bool
    reason: str | None
    localization: Localization


def finer(a: Granularity, b: Granularity) -> bool:
    return GRAN_RANK[a] > GRAN_RANK[b]


CONTAINERS = frozenset({"block", "table", "figure", "list"})


def admit(
    atom: Atom,
    candidates: dict[str, Candidate],
    aligned_at: Granularity | None = None,
    children_measured: bool = False,
) -> Admission:
    """Decide the strongest localisation the atom may claim given its supporting evidence.

    ``children_measured``: a container whose polygon is the hull of measured child polygons.
    """
    if atom.polygon is None:
        ok = atom.localization == "unavailable"
        return Admission(ok, None if ok else "polygon_missing", "unavailable")
    support = [candidates[c] for c in atom.candidate_ids if c in candidates]
    if len(support) != len(atom.candidate_ids):
        return Admission(False, "unknown_candidate", "unavailable")
    measured = {c.granularity for c in support if c.polygon is not None and c.localization in MEASURED}
    if aligned_at is not None:
        measured.add(aligned_at)
    if atom.localization in MEASURED:
        if atom.granularity in measured or (atom.kind in CONTAINERS and children_measured):
            return Admission(True, None, atom.localization)
        return Admission(False, "granularity_exceeds_evidence", "estimated")
    if atom.localization == "estimated":
        if atom.error_bound_px is None:
            return Admission(False, "estimated_without_error_bound", "estimated")
        return Admission(True, None, "estimated")
    return Admission(False, "unavailable_with_polygon", "unavailable")


def looks_uniform_split(polys: list[list[Point]]) -> bool:
    """True when consecutive boxes have identical widths and abut exactly — the signature of a line box
    divided by character count rather than measured glyph boxes."""
    if len(polys) < 3:
        return False
    boxes = [polygon_bbox(p) for p in polys]
    widths = [b.xmax - b.xmin for b in boxes]
    mean = sum(widths) / len(widths)
    if mean <= 0:
        return False
    same_width = all(abs(w - mean) / mean <= UNIFORM_TOL for w in widths)
    abut = all(abs(boxes[i + 1].xmin - boxes[i].xmax) <= mean * UNIFORM_TOL for i in range(len(boxes) - 1))
    same_rows = all(abs(b.ymin - boxes[0].ymin) <= 0.5 and abs(b.ymax - boxes[0].ymax) <= 0.5 for b in boxes)
    return same_width and abut and same_rows


def check_children(parent: Atom, children: list[Atom], candidates: dict[str, Candidate]) -> list[str]:
    """Reject child atoms that claim measured localisation but are an even split of the parent."""
    errs: list[str] = []
    claimed = [c for c in children if c.localization in MEASURED and c.polygon is not None]
    if claimed and looks_uniform_split([c.polygon for c in claimed if c.polygon]):
        own = [candidates.get(cid) for c in claimed for cid in c.candidate_ids]
        if not own or any(x is None or x.granularity != claimed[0].granularity for x in own):
            errs.append(f"{parent.atom_id}:uniform_split_claimed_as_measured")
    for c in children:
        adm = admit(c, candidates)
        if not adm.ok:
            errs.append(f"{c.atom_id}:{adm.reason}")
    return errs


def estimate_children(parent: Atom, texts: list[str], granularity: Granularity) -> list[dict[str, object]]:
    """Proportional split of a parent box, honestly labelled ``estimated`` with a bound of one slot."""
    if parent.polygon is None:
        return [
            {"text": t, "polygon": None, "localization": "unavailable", "error_bound_px": None} for t in texts
        ]
    b = polygon_bbox(parent.polygon)
    total = sum(max(1, len(t)) for t in texts) or 1
    out: list[dict[str, object]] = []
    x = b.xmin
    slot = (b.xmax - b.xmin) / total
    for t in texts:
        w = slot * max(1, len(t))
        out.append(
            {
                "text": t,
                "granularity": granularity,
                "polygon": [(x, b.ymin), (x + w, b.ymin), (x + w, b.ymax), (x, b.ymax)],
                "localization": "estimated",
                "error_bound_px": round(max(slot, w), 3),
            }
        )
        x += w
    return out


def admit_revision(rev: DocumentRevision) -> list[str]:
    """All granularity/localisation violations in a revision (empty list = admissible)."""
    cands = {c.candidate_id: c for c in rev.candidates}
    errs: list[str] = []
    for page in rev.pages:
        kids: dict[str, list[Atom]] = {}
        for a in page.atoms:
            if a.parent_id:
                kids.setdefault(a.parent_id, []).append(a)
        for a in page.atoms:
            ch = kids.get(a.atom_id, [])
            measured_children = bool(ch) and all(
                c.polygon is not None and c.localization in MEASURED for c in ch
            )
            adm = admit(a, cands, children_measured=measured_children)
            if not adm.ok:
                errs.append(f"{a.atom_id}:{adm.reason}")
            words = [c for c in ch if c.kind in ("word", "character")]
            if words:
                errs += [e for e in check_children(a, words, cands) if "uniform_split" in e]
    return errs


def coverage(atoms: list[Atom]) -> dict[str, dict[str, int]]:
    """Per-granularity counts by localisation — the *actual* coverage, never the requested one."""
    out: dict[str, dict[str, int]] = {}
    for a in atoms:
        d = out.setdefault(a.granularity, {"native": 0, "aligned": 0, "estimated": 0, "unavailable": 0})
        d[a.localization] += 1
    return out
