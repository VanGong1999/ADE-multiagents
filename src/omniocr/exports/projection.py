"""FR-32.1: pinned parse projections with a physical page manifest and *actual* grounding coverage.

A projection is derived from one committed revision bundle. Access control is applied first by
:func:`redact`, which every read path (result, page, evidence, projection) shares — a block hidden
from the caller cannot be recovered by choosing another projection, text option or endpoint.
"""

from __future__ import annotations

import copy
import html
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omniocr.domain.ir import AtomKind, Granularity
from omniocr.domain.transcript import is_transcript_text, plain_units, transcript_atoms
from omniocr.exports.formats import ExportGrid
from omniocr.extraction.calculations import prune_calculations
from omniocr.grounding.atoms import GRAN_RANK

PROJECTION_VERSION = "1.0"
SENSITIVE_KINDS: frozenset[str] = frozenset({"signature", "stamp"})
MASK = "\u2588"
TEXT_GRANULARITIES: tuple[Granularity, ...] = ("block", "line", "word", "character")


class ParseProjection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    page_indices: list[int] | None = Field(default=None, max_length=10_000)
    block_kinds: list[AtomKind] | None = None
    grounding_granularity: Granularity = "line"
    include_text: bool = True
    include_structure: bool = True
    table_format: Literal["markdown", "html", "json"] = "json"

    @field_validator("page_indices")
    @classmethod
    def _pages(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (any(i < 0 for i in v) or len(set(v)) != len(v)):
            raise ValueError("page_indices must be unique, non-negative physical indices")
        return v


def _hidden_ids(atoms: list[dict[str, Any]], hidden_kinds: frozenset[str]) -> set[str]:
    hidden = {a["atom_id"] for a in atoms if a["kind"] in hidden_kinds}
    changed = True
    while changed:
        changed = False
        for a in atoms:
            if a["atom_id"] not in hidden and a.get("parent_id") in hidden:
                hidden.add(a["atom_id"])
                changed = True
    return hidden


def _bbox(poly: list[list[float]] | None) -> tuple[float, float, float, float] | None:
    if not poly:
        return None
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def _inside(c: tuple[float, float, float, float], h: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(c[2], h[2]) - max(c[0], h[0]))
    iy = max(0.0, min(c[3], h[3]) - max(c[1], h[1]))
    area = max(1e-9, (c[2] - c[0]) * (c[3] - c[1]))
    return ix * iy / area


def redact(bundle: dict[str, Any], hidden_kinds: frozenset[str]) -> tuple[dict[str, Any], list[str]]:
    """Remove hidden-kind atoms (and descendants) from every view of the bundle."""
    if not hidden_kinds:
        return bundle, []
    out = copy.deepcopy(bundle)
    out.get("repair", {}).pop("date_bands", None)
    out.get("repair", {}).pop("price_bands", None)
    out.get("repair", {}).pop("format_rereads", None)
    out.get("repair", {}).pop("name_rereads", None)
    out.get("repair", {}).pop("amount_rereads", None)
    out.get("repair", {}).pop("written_rereads", None)
    doc = out["document"]
    out.pop("deskew_summary", None)
    out.pop("orientation_summary", None)
    out.pop("page_languages", None)
    out.pop("language_summary", None)
    for page in doc["pages"]:
        page.pop("orientation", None)
        page.pop("deskew", None)
    warnings: list[str] = []
    all_atoms = [a for p in doc["pages"] for a in p["atoms"]]
    hidden = _hidden_ids(all_atoms, hidden_kinds)
    if not hidden:
        return out, []
    out.pop("template_route", None)
    out.pop("body_route", None)
    text = list(doc["text"])
    hidden_boxes: dict[int, list[tuple[float, float, float, float]]] = {}
    hidden_cands: set[str] = set()
    unbounded_pages: set[int] = set()
    for a in all_atoms:
        if a["atom_id"] not in hidden:
            continue
        if a.get("text_span"):
            s, e = a["text_span"]
            text[s:e] = [MASK if ch != "\n" else ch for ch in text[s:e]]
        b = _bbox(a.get("polygon"))
        if b and b[0] < b[2] and b[1] < b[3]:
            hidden_boxes.setdefault(a["page_index"], []).append(b)
        else:
            # Unlinked transcripts may include hidden stamps or signatures.
            # Without a valid boundary no candidate on this page can be cleared by geometry.
            unbounded_pages.add(a["page_index"])
        hidden_cands |= set(a.get("candidate_ids", []))
    doc["text"] = "".join(text)
    for p in doc["pages"]:
        if any(a["atom_id"] in hidden for a in p["atoms"]):
            p["render_artifact_id"] = None
            p["render_sha256"] = None
            out.get("page_artifacts", {}).pop(str(p["page_index"]), None)
        for a in p["atoms"]:
            if a["atom_id"] not in hidden and a.get("text_span"):
                s, e = a["text_span"]
                a["text"] = doc["text"][s:e]
        p["atoms"] = [a for a in p["atoms"] if a["atom_id"] not in hidden]
    kept = []
    for c in doc.get("candidates", []):
        boxes = hidden_boxes.get(c["page_index"], [])
        cb = _bbox(c.get("polygon"))
        drop = (
            c["candidate_id"] in hidden_cands
            or c["page_index"] in unbounded_pages
            or (
                bool(boxes)
                and (cb is None or cb[0] >= cb[2] or cb[1] >= cb[3] or any(_inside(cb, h) > 0 for h in boxes))
            )
        )
        if not drop:
            kept.append(c)
    if len(kept) != len(doc.get("candidates", [])):
        # A word can lie beyond the redacted portion of its own source line.
        # Withhold such children even when their own polygon avoids the hidden area.
        retained = {c["candidate_id"] for c in kept}
        kept = [c for c in kept if not c.get("parent_candidate_id") or c["parent_candidate_id"] in retained]
        retained = {c["candidate_id"] for c in kept}
        for page in doc["pages"]:
            for atom in page["atoms"]:
                if atom.get("candidate_ids"):
                    atom["candidate_ids"] = [key for key in atom["candidate_ids"] if key in retained]
        warnings.append("candidates_withheld_by_acl")
    doc["candidates"] = kept
    for f in out.get("fields", []):
        if "alternatives" in f:
            f["alternatives"] = [alt for alt in f["alternatives"] if alt.get("atom_id") not in hidden]
        refs = [*f.get("evidence", []), *(f.get("review") or {}).get("source_evidence", [])]
        if clause := (f.get("review") or {}).get("gross_clause"):
            refs.append(clause)
        if words := f.get("cny_check"):
            refs.append(words["citation"])
            if marker := words.get("tax_marker"):
                refs.append(marker["citation"])
            if continuation := words.get("continuation"):
                refs.append(continuation["citation"])
            if header := words.get("header"):
                refs.append(header["citation"])
            if "ending_citation" in words:
                refs.append(words["ending_citation"])
        if any(ev.get("atom_id") in hidden for ev in refs):
            f.update(raw=None, normalized=None, evidence=[], p_correct=None, provenance=None, alternatives=[])
            for extra in ("review", "unsupported_value", "derivation", "cny_check"):
                f.pop(extra, None)
            f["reasons"] = sorted({*f.get("reasons", []), "REDACTED_BY_ACL"})
    for review in out.get("verification", {}).get("reviews", []):
        if review.get("atom_id") in hidden:
            review["atom_id"] = None
        if review.get("source_atoms"):
            review["source_atoms"] = [key for key in review["source_atoms"] if key not in hidden]
    prune_calculations(out.get("fields", []))
    warnings.append("blocks_hidden_by_acl")
    return out, warnings


def _table(
    atoms_by_parent: dict[str, list[dict[str, Any]]],
    table: dict[str, Any],
    fmt: str,
    warnings: list[str],
    *,
    include_text: bool = True,
) -> Any:
    cells = sorted(
        (c for c in atoms_by_parent.get(table["atom_id"], []) if c["kind"] == "cell"),
        key=lambda c: (c["attributes"].get("row") or 0, c["attributes"].get("col") or 0),
    )
    if fmt == "json":
        return [
            {
                **{k: c["attributes"].get(k) for k in ("row", "col", "row_span", "col_span")},
                "text": c.get("text", "") if include_text else None,
                "atom_id": c["atom_id"],
            }
            for c in cells
        ]
    try:
        grid = ExportGrid(cells if include_text else [dict(c, text="") for c in cells])
    except ValueError:
        warnings.append(f"table_structure_unavailable:{table['atom_id']}")
        return None
    if fmt == "html":
        return grid.html()
    if any(rs > 1 or cs > 1 for rs, cs, _ in grid.anchors.values()):
        warnings.append(f"markdown_flattened_spans:{table['atom_id']}")
    rows = grid.rows()
    lines = [
        "| "
        + " | ".join(html.escape(t, quote=False).replace("|", "\\|").replace("\n", "<br>") for t in r)
        + " |"
        for r in rows
    ]
    if lines:
        lines.insert(1, "|" + "---|" * grid.width)
    return "\n".join(lines)


def project(
    bundle: dict[str, Any],
    proj: ParseProjection,
    page_count: int,
    hidden_kinds: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    red, warnings = redact(bundle, hidden_kinds)
    doc = red["document"]
    by_index = {p["page_index"]: p for p in doc["pages"]}
    requested = list(range(page_count)) if proj.page_indices is None else list(proj.page_indices)
    processed: list[int] = []
    blank: list[int] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for i in requested:
        if i >= page_count:
            skipped.append({"index": i, "reason": "out_of_range"})
        elif i not in by_index:
            skipped.append({"index": i, "reason": "not_processed"})
        elif by_index[i]["outcome"] == "failed":
            failed.append({"index": i, "page_number": i + 1, "reason": by_index[i].get("failure_reason")})
        else:
            processed.append(i)
            if by_index[i].get("content_class") == "blank":
                blank.append(i)

    want = proj.grounding_granularity
    pages_out: list[dict[str, Any]] = []
    cov_total = {"native": 0, "aligned": 0, "estimated": 0, "unavailable": 0}
    cov_pages: dict[str, Any] = {}
    for i in processed:
        p = by_index[i]
        atoms = transcript_atoms(p["atoms"])
        kids: dict[str, list[dict[str, Any]]] = {}
        for a in atoms:
            if a.get("parent_id"):
                kids.setdefault(a["parent_id"], []).append(a)
        tops = [a for a in atoms if a.get("parent_id") is None]
        if proj.block_kinds is not None:
            tops = [a for a in tops if a["kind"] in proj.block_kinds]
        keep: set[str] = set()
        stack = [a["atom_id"] for a in tops]
        while stack:
            aid = stack.pop()
            keep.add(aid)
            stack += [k["atom_id"] for k in kids.get(aid, [])]
        sel = [a for a in atoms if a["atom_id"] in keep]
        text_atoms = [a for a in sel if a["granularity"] in TEXT_GRANULARITIES]
        present = {a["granularity"] for a in text_atoms}
        actual: Granularity | None = None
        for g in sorted(present, key=lambda g: GRAN_RANK[g], reverse=True):
            if GRAN_RANK[g] <= GRAN_RANK[want] and g in TEXT_GRANULARITIES:
                actual = g
                break
        if want in TEXT_GRANULARITIES and present and actual != want:
            warnings.append(f"granularity_unavailable:page={i}:requested={want}:actual={actual}")
        grounding = []
        cov = {"native": 0, "aligned": 0, "estimated": 0, "unavailable": 0}
        for a in sel:
            if (
                a["granularity"] in TEXT_GRANULARITIES
                and a["granularity"] != actual
                and not (a["kind"] == "block" and is_transcript_text(a) and want in TEXT_GRANULARITIES)
            ):
                continue
            loc = a.get("localization", "unavailable")
            cov[loc] += 1
            grounding.append(
                {
                    "atom_id": a["atom_id"],
                    "kind": a["kind"],
                    "granularity": a["granularity"],
                    "text": a.get("text", "") if proj.include_text else None,
                    "localization": loc,
                    "polygon": a.get("polygon") if loc != "unavailable" else None,
                    "error_bound_px": a.get("error_bound_px"),
                    "missing_reason": None if a.get("polygon") else "no_geometry",
                }
            )
        n = sum(cov.values())
        cov_pages[str(i)] = {
            **cov,
            "granularity": actual,
            "localized_fraction": None if n == 0 else round((cov["native"] + cov["aligned"]) / n, 4),
        }
        for k in cov_total:
            cov_total[k] += cov[k]
        page_out: dict[str, Any] = {
            "page_index": i,
            "page_number": i + 1,
            "printed_label": p.get("printed_label"),
            "content_class": p.get("content_class"),
            "outcome": p["outcome"],
            "width_px": p.get("width_px"),
            "height_px": p.get("height_px"),
            "grounding": grounding,
        }
        if proj.include_text:
            lines = sorted(plain_units(sel), key=lambda a: (a.get("text_span") or (0, 0))[0])
            page_out["text"] = "\n".join(a.get("text", "") for a in lines)
        if proj.include_structure:
            page_out["structure"] = [
                {
                    "atom_id": a["atom_id"],
                    "kind": a["kind"],
                    "parent_id": a.get("parent_id"),
                    "reading_order": a.get("reading_order"),
                    "attributes": a.get("attributes", {}),
                }
                for a in sel
                if a["kind"] not in ("word", "character")
            ]
            page_out["tables"] = {
                a["atom_id"]: _table(kids, a, proj.table_format, warnings, include_text=proj.include_text)
                for a in sel
                if a["kind"] == "table"
            }
        pages_out.append(page_out)
    n_all = sum(cov_total.values())
    manifest = {
        "document_id": doc["document_id"],
        "source_revision": doc["revision"],
        "projection_version": PROJECTION_VERSION,
        "projection": proj.model_dump(mode="json"),
        "selection": "all_pages" if proj.page_indices is None else "explicit",
        "document_page_count": page_count,
        "requested_pages": requested,
        "processed_pages": processed,
        "blank_pages": blank,
        "skipped_pages": skipped,
        "failed_pages": failed,
        "localization_coverage": {
            "requested_granularity": want,
            "by_page": cov_pages,
            "overall": {
                **cov_total,
                "localized_fraction": None
                if n_all == 0
                else round((cov_total["native"] + cov_total["aligned"]) / n_all, 4),
            },
        },
        "warnings": sorted(set(warnings)),
    }
    return {"manifest": manifest, "pages": pages_out}
