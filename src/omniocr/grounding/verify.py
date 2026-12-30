"""FR-14.5: full evidence verification against the pinned revision of the caller's own tenant.

Layered on :func:`omniocr.domain.evidence.resolve_evidence` (revision, source hash, atom, page,
artifact id, granularity, localisation, candidate, span) and additionally checks tenant ownership,
the page artifact *hash*, that a cited transform chain is registered for that page, and that a
cited polygon lies within the atom it names. Any failure is a typed reason; nothing is repaired.
"""

from __future__ import annotations

from dataclasses import dataclass

from omniocr.domain.evidence import EvidenceRef, Resolution, resolve_evidence
from omniocr.domain.geometry import polygon_bbox
from omniocr.domain.ir import DocumentRevision

POLYGON_TOL_PX = 1.0


@dataclass(frozen=True)
class PageArtifact:
    artifact_id: str
    sha256: str | None


@dataclass(frozen=True)
class VerificationContext:
    caller_tenant_id: str
    revision_tenant_id: str
    revision: DocumentRevision
    page_artifacts: dict[int, PageArtifact]
    transforms: dict[str, int]  # transform_chain_id -> page_index it belongs to


def verify(ref: EvidenceRef, ctx: VerificationContext) -> Resolution:
    if ctx.caller_tenant_id != ctx.revision_tenant_id:
        return Resolution(False, "tenant_mismatch")
    base = resolve_evidence(ref, ctx.revision, {k: v.artifact_id for k, v in ctx.page_artifacts.items()})
    if not base.ok:
        return base
    page = next(p for p in ctx.revision.pages if p.page_index == ref.page_index)
    art = ctx.page_artifacts[ref.page_index]
    if art.sha256 is not None and page.render_sha256 is not None and art.sha256 != page.render_sha256:
        return Resolution(False, "artifact_hash_mismatch")
    if ref.transform_chain_id is not None and ctx.transforms.get(ref.transform_chain_id) != ref.page_index:
        return Resolution(False, "unknown_transform")
    atom = ctx.revision.atom_index()[ref.atom_id]
    if ref.polygon is not None:
        if atom.polygon is None:
            return Resolution(False, "polygon_without_atom_geometry")
        a, r = polygon_bbox(atom.polygon), polygon_bbox(ref.polygon)
        t = POLYGON_TOL_PX + (ref.error_bound_px or 0.0)
        if r.xmin < a.xmin - t or r.ymin < a.ymin - t or r.xmax > a.xmax + t or r.ymax > a.ymax + t:
            return Resolution(False, "polygon_outside_atom")
        if (
            page.width_px
            and page.height_px
            and (r.xmin < -t or r.ymin < -t or r.xmax > page.width_px + t or r.ymax > page.height_px + t)
        ):
            return Resolution(False, "polygon_outside_page")
    if (
        ref.error_bound_px is not None
        and atom.error_bound_px is not None
        and ref.error_bound_px < atom.error_bound_px
    ):
        return Resolution(False, "error_bound_understated")
    return base


def verify_all(refs: list[EvidenceRef], ctx: VerificationContext) -> list[tuple[EvidenceRef, Resolution]]:
    return [(r, verify(r, ctx)) for r in refs]
