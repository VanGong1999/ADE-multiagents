"""Pinned-revision exports: JSON, Markdown, evidence sidecar, CSV, TXT, HTML, XLSX, JSONL and a hashed zip."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import Any, BinaryIO

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from omniocr.domain.first_read import reported_pages
from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.transcript import plain_units, transcript_atoms
from omniocr.exports.formats import (
    REVIEW_COLUMNS,
    TableShapeError,
    page_issues,
    render_html,
    render_jsonl,
    render_txt,
    render_xlsx,
    review_cells,
)
from omniocr.exports.workbook import BatchWorkbook, Language
from omniocr.identity.service import authorize
from omniocr.intake.retention import document_live
from omniocr.review.handoff import OPEN, apply_decisions, revision_decisions
from omniocr.review.snapshot import reviews_match
from omniocr.storage.artifacts import ArtifactStore
from omniocr.storage.current import latest_selection
from omniocr.storage.db import Database
from omniocr.storage.models import Artifact, Document, ExportRow, Job, ReviewItem, RevisionRow, WorkItem
from omniocr.storage.repo import Repo

FORMATS = {
    "json": "application/json",
    "markdown": "text/markdown; charset=utf-8",
    "evidence": "application/json",
    "csv": "text/csv; charset=utf-8",
    "zip": "application/zip",
    "searchable_pdf": "application/pdf",
    "txt": "text/plain; charset=utf-8",
    "html": "text/html; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "jsonl": "application/x-ndjson",
}
MAX_BATCH_BYTES = 64 * 1024 * 1024
ZIP_ENTRIES = ("document.json", "document.md", "evidence.json", "fields.csv")
_MD_ESCAPE = str.maketrans(
    {
        "<": "&lt;",
        ">": "&gt;",
        "|": "\\|",
        "`": "\\`",
        "[": "\\[",
        "]": "\\]",
        "*": "\\*",
        "_": "\\_",
        "#": "\\#",
    }
)


class ExportError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def md_escape(text: str) -> str:
    return text.translate(_MD_ESCAPE)


def csv_safe(value: str | None) -> str:
    if value is None:
        return ""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def render_json(bundle: dict[str, Any]) -> bytes:
    # Preserve review provenance in storage. The internal invocation used to
    # retrieve a hidden OCR input is not part of a portable document.
    repair = bundle.get("repair")
    if repair:
        public_repair = dict(repair)
        for key in ("date_bands", "price_bands"):
            if repair.get(key):
                public_repair[key] = [
                    {k: v for k, v in region.items() if k != "invocation_id"} for region in repair[key]
                ]
        bundle = {**bundle, "repair": public_repair}
    return json.dumps(bundle, ensure_ascii=False, sort_keys=True, indent=1).encode()


def render_markdown(bundle: dict[str, Any]) -> bytes:
    doc = bundle["document"]
    out = [f"# Document {md_escape(doc['document_id'])} · revision {doc['revision']}", ""]
    if bundle["fields"]:
        out += ["| field | value | disposition | evidence |", "|---|---|---|---|"]
        for f in bundle["fields"]:
            ev = f["evidence"][0] if f["evidence"] else None
            loc = f"p{ev['page_index'] + 1}:{md_escape(ev['atom_id'])}" if ev else "—"
            out.append(
                f"| {md_escape(f['name'])} | {md_escape(f['raw'] or '')} | {f['disposition']} | {loc} |"
            )
        out.append("")
    for page in doc["pages"]:
        out.append(f"## Page {page['page_index'] + 1} ({page['outcome']})")
        for a in plain_units(transcript_atoms(page["atoms"])):
            out.append(md_escape(a["text"]) + "  ")
        out.append("")
    return "\n".join(out).encode()


def render_evidence(bundle: dict[str, Any]) -> bytes:
    body = {
        "document_id": bundle["document"]["document_id"],
        "revision": bundle["document"]["revision"],
        "source_sha256": bundle["document"]["source_sha256"],
        "fields": [
            {
                "name": f["name"],
                "raw": f["raw"],
                "normalized": f["normalized"],
                "p_correct": f["p_correct"],
                "disposition": f["disposition"],
                "reasons": f["reasons"],
                "evidence": f["evidence"],
                **({"review": f["review"]} if f.get("review") else {}),
            }
            for f in bundle["fields"]
        ],
        "page_artifacts": bundle["page_artifacts"],
    }
    return json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1).encode()


def render_csv(bundle: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    reviewed = any(f.get("review") for f in bundle["fields"])
    w.writerow(
        [
            "field",
            "raw",
            "normalized",
            "disposition",
            "page_index",
            "atom_id",
            *(REVIEW_COLUMNS if reviewed else ()),
        ]
    )
    for f in bundle["fields"]:
        ev = f["evidence"][0] if f["evidence"] else {}
        w.writerow(
            [
                csv_safe(f["name"]),
                csv_safe(f["raw"]),
                csv_safe(f["normalized"]),
                f["disposition"],
                ev.get("page_index", ""),
                ev.get("atom_id", ""),
                *(map(csv_safe, review_cells(f)) if reviewed else ()),
            ]
        )
    return buf.getvalue().encode()


def render_zip(bundle: dict[str, Any], revision_sha: str) -> bytes:
    parts = {
        "document.json": render_json(bundle),
        "document.md": render_markdown(bundle),
        "evidence.json": render_evidence(bundle),
        "fields.csv": render_csv(bundle),
    }
    manifest = {
        "document_id": bundle["document"]["document_id"],
        "revision": bundle["document"]["revision"],
        "revision_sha256": revision_sha,
        "entries": {k: hashlib.sha256(v).hexdigest() for k, v in parts.items()},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
        info = zipfile.ZipInfo("manifest.json", date_time=(2020, 1, 1, 0, 0, 0))
        zf.writestr(info, json.dumps(manifest, sort_keys=True, indent=1))
    return buf.getvalue()


def verify_zip(data: bytes | BinaryIO) -> dict[str, Any]:
    """Verify each required payload while leaving the archive on disk."""
    try:
        with zipfile.ZipFile(io.BytesIO(data) if isinstance(data, bytes) else data) as archive:
            return _verify_archive(archive)
    except (
        zipfile.BadZipFile,
        UnicodeError,
        json.JSONDecodeError,
        RuntimeError,
        EOFError,
        zlib.error,
    ) as exc:
        raise ExportError("EXPORT_TAMPERED", "unreadable ZIP archive or manifest") from exc


def _batch_path(index: int, filename: str, fmt: str) -> str:
    stem = re.sub(r"[^\w-]+", "_", PurePosixPath(filename).stem).strip("_-")[:48] or "file"
    extension = {"markdown": "md", "evidence": "evidence.json", "searchable_pdf": "pdf"}.get(fmt, fmt)
    return f"{index:02d}-{stem}/document.{extension}"


def _batch_hashes(files: Any) -> dict[str, str]:
    if not isinstance(files, list) or not 1 <= len(files) <= 20:
        raise ExportError("EXPORT_TAMPERED", "invalid batch manifest")
    entries = {}
    jobs = set()
    for index, item in enumerate(files, 1):
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) and item[key]
            for key in (
                "source_filename",
                "job_id",
                "document_id",
                "export_id",
                "format",
                "sha256",
                "revision_sha256",
            )
        ):
            raise ExportError("EXPORT_TAMPERED", "invalid batch metadata")
        if "page_issues" in item:
            issues = item["page_issues"]
            if not isinstance(issues, list) or not issues:
                raise ExportError("EXPORT_TAMPERED", "invalid page issues")
            previous = 0
            for issue in issues:
                if (
                    not isinstance(issue, dict)
                    or set(issue) != {"page_number", "outcome", "reason"}
                    or type(issue["page_number"]) is not int
                    or issue["page_number"] <= previous
                    or issue["outcome"] not in ("failed", "partial", "skipped")
                    or (
                        issue["reason"] is not None
                        and (
                            not isinstance(issue["reason"], str)
                            or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", issue["reason"])
                        )
                    )
                ):
                    raise ExportError("EXPORT_TAMPERED", "invalid page issue")
                previous = issue["page_number"]
        decisions = item.get("review_decisions")
        if not isinstance(decisions, list) or not all(isinstance(key, str) and key for key in decisions):
            raise ExportError("EXPORT_TAMPERED", "invalid batch review snapshot")
        name = _batch_path(index, item["source_filename"], item["format"])
        if (
            item.get("path") != name
            or item["format"] not in FORMATS
            or item["job_id"] in jobs
            or type(item.get("revision")) is not int
            or item["revision"] < 1
            or not re.fullmatch("[0-9a-f]{64}", item["revision_sha256"])
        ):
            raise ExportError("EXPORT_TAMPERED", "invalid batch entry")
        jobs.add(item["job_id"])
        entries[name] = item["sha256"]
    return entries


def _verify_archive(zf: zipfile.ZipFile) -> dict[str, Any]:
    names = zf.namelist()
    for n in names:
        if n.startswith("/") or ".." in n.split("/") or "\\" in n:
            raise ExportError("EXPORT_TAMPERED", f"unsafe entry {n}")
    if names.count("manifest.json") != 1:
        raise ExportError("EXPORT_TAMPERED", "unexpected entries")
    manifest_size = zf.getinfo("manifest.json").file_size
    if manifest_size > 1024 * 1024:
        raise ExportError("EXPORT_TAMPERED", "manifest exceeds size limit")
    manifest: dict[str, Any] = json.loads(zf.read("manifest.json"))
    if isinstance(manifest, dict) and manifest.get("kind") in (
        "omniocr.batch-export.v1",
        "omniocr.batch-export.v2",
    ):
        entries = _batch_hashes(manifest.get("files"))
        if manifest["kind"] == "omniocr.batch-export.v2":
            book = manifest.get("workbook")
            if (
                not isinstance(book, dict)
                or book.get("path") != "summary.xlsx"
                or book.get("locale") not in ("zh-CN", "en")
                or not isinstance(book.get("sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", book["sha256"])
            ):
                raise ExportError("EXPORT_TAMPERED", "invalid batch workbook")
            entries["summary.xlsx"] = book["sha256"]
        elif "workbook" in manifest:
            raise ExportError("EXPORT_TAMPERED", "unexpected batch workbook")
        if sum(i.file_size for i in zf.infolist()) - manifest_size > MAX_BATCH_BYTES:
            raise ExportError("EXPORT_TAMPERED", "batch exceeds size limit")
    else:
        if manifest_size > 64 * 1024:
            raise ExportError("EXPORT_TAMPERED", "manifest exceeds size limit")
        single_entries = manifest.get("entries") if isinstance(manifest, dict) else None
        if not isinstance(single_entries, dict) or set(single_entries) != set(ZIP_ENTRIES):
            raise ExportError("EXPORT_TAMPERED", "incomplete or unexpected manifest entries")
        entries = single_entries
    if sorted(names) != sorted((*entries, "manifest.json")):
        raise ExportError("EXPORT_TAMPERED", "unexpected entries")
    for name in entries:
        digest = hashlib.sha256()
        with zf.open(name) as entry:
            while block := entry.read(1024 * 1024):
                digest.update(block)
        if digest.hexdigest() != entries[name]:
            raise ExportError("EXPORT_TAMPERED", f"hash mismatch in {name}")
    return manifest


RENDERERS = {
    "json": render_json,
    "markdown": render_markdown,
    "evidence": render_evidence,
    "csv": render_csv,
    "txt": render_txt,
    "html": render_html,
    "xlsx": render_xlsx,
    "jsonl": render_jsonl,
}

TEXT_LAYER_LOCALIZATION = {"native", "aligned"}


def searchable_spec(bundle: dict[str, Any]) -> dict[str, Any]:
    """Prefer words, then lines. Standalone observed blocks and cells keep their own region."""
    pages = []
    unplaced = regions = 0
    for p in bundle["document"].get("pages", []):
        atoms = transcript_atoms(p.get("atoms", []))
        if p.get("render_artifact_id") is None:
            unplaced += sum(bool((a.get("text") or "").strip()) for a in plain_units(atoms))
            continue
        # Keep the physical extent of a reported region. Never invent line
        # breaks/boxes within a paragraph, or reinsert a summary container.
        units = plain_units(atoms)
        unit_ids = {a["atom_id"] for a in units}
        located = [
            a
            for a in atoms
            if a.get("polygon")
            and a.get("localization") in TEXT_LAYER_LOCALIZATION
            and (a.get("text") or "").strip()
        ]
        word_parents = {a.get("parent_id") for a in located if a.get("granularity") == "word"}
        # An incomplete word set loses text if it suppresses the whole line.
        located_ids = {a["atom_id"] for a in located}
        missing_words = [
            a
            for a in atoms
            if a.get("granularity") == "word"
            and (a.get("text") or "").strip()
            and a["atom_id"] not in located_ids
        ]
        fallback = {
            a["atom_id"] for a in located if a.get("granularity") == "line" and a["atom_id"] in unit_ids
        } & {a.get("parent_id") for a in missing_words}
        word_parents -= fallback
        unplaced += sum(
            a.get("parent_id") in word_parents or a.get("parent_id") not in unit_ids for a in missing_words
        )
        covered = set(word_parents)
        words = []
        for atom in located:
            if atom.get("granularity") == "word":
                if atom.get("parent_id") in fallback:
                    continue
            else:
                if atom.get("atom_id") not in unit_ids or atom["atom_id"] in word_parents:
                    continue
                if atom.get("granularity") not in ("line", "block", "cell"):
                    continue
                regions += int(atom["granularity"] in ("block", "cell"))
            covered.add(atom.get("atom_id"))
            words.append({"text": atom["text"], "polygon": atom["polygon"]})
        unplaced += sum(
            bool((a.get("text") or "").strip()) and a.get("atom_id") not in covered for a in units
        )
        pages.append(
            {
                "index": p["page_index"],
                "width_px": p.get("width_px"),
                "height_px": p.get("height_px"),
                "page_to_px": p.get("page_to_px"),
                "applied_turn": p.get("applied_turn", 0),
                "deskew": p.get("deskew"),
                "words": words,
            }
        )
    return {"pages": pages, "unplaced": unplaced, "regions": regions}


def render_searchable_pdf(ir: dict[str, Any], source: bytes, media_type: str) -> tuple[bytes, dict[str, Any]]:
    import tempfile
    from pathlib import Path

    from omniocr.intake.sandbox import SandboxError, run_worker

    # PDF import preserves pages without rasterizing them. Image export would
    # decode every skipped frame again, or lose page identity if we omitted it.
    if media_type.startswith("image/") and any(
        p["reason"] in {"IMAGE_TOO_LARGE", "PIXEL_BUDGET_EXCEEDED", "DOCUMENT_PIXEL_BUDGET_EXCEEDED"}
        for p in page_issues(ir)
    ):
        raise ExportError("RASTER_PAGE_LIMIT", "resize or split oversized raster pages before PDF export")
    with tempfile.TemporaryDirectory(prefix="omniocr-spdf-") as tmp:
        src, spec, out = Path(tmp) / "source", Path(tmp) / "spec.json", Path(tmp) / "out.pdf"
        src.write_bytes(source)
        payload = searchable_spec(ir)
        spec.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            meta = run_worker(["searchable", str(src), media_type, str(spec), str(out)])
        except SandboxError as exc:
            raise ExportError("SEARCHABLE_PDF_FAILED", exc.code) from exc
        return out.read_bytes(), {
            "text_layer": {
                "placed": meta["placed"],
                "preserved": meta["preserved"],
                "pages_without_coverage": meta["pages_without_coverage"],
                "skipped_without_bbox": meta["skipped_without_bbox"] + payload["unplaced"],
                "pages_without_added_text": meta["pages_without_added_text"],
                "encoding": "unicode-cid-v1",
                "region_segments": payload["regions"],
            },
            "warnings": meta["warnings"],
        }


def _pinned_readings(repo: Repo, job_id: str, pages: int) -> list[dict[str, Any]]:
    """Never borrow a parent, later run or retry when a pinned job lacks its own first pass."""
    latest: dict[str, Any] = {}
    stmt = (
        repo.select(WorkItem)
        .with_only_columns(
            WorkItem.node_id, WorkItem.status, WorkItem.result["page_count"], WorkItem.result["engines"]
        )
        .where(
            WorkItem.job_id == job_id,
            WorkItem.node_id.in_(("inspect", "recognize")),
            WorkItem.node_id == WorkItem.stage,
        )
        .order_by(WorkItem.attempt.desc())
    )
    for node, status, count, engines in repo.s.execute(stmt):
        if node not in latest:
            if status not in ("succeeded", "partial"):
                return []
            latest[node] = count if node == "inspect" else engines
    if type(latest.get("inspect")) is not int or latest["inspect"] != pages:
        return []
    return reported_pages(latest.get("recognize"), pages)


def _batch_revision(repo: Repo, meta: dict[str, Any]) -> RevisionRow:
    doc, number = meta["document_id"], meta["revision"]
    rev = repo.s.scalars(
        repo.select(RevisionRow).where(
            RevisionRow.document_id == doc,
            RevisionRow.revision == number,
            RevisionRow.job_id == meta["job_id"],
            RevisionRow.purged_at.is_(None),
        )
    ).one_or_none()
    if not rev or rev.ir_sha256 != meta["revision_sha256"]:
        raise ExportError("REVISION_MISMATCH", "batch revision unavailable")
    return rev


def _append_workbook(
    session: Session, scope: TenantScope, workbook: BatchWorkbook, meta: dict[str, Any]
) -> None:
    """Use only the revision and effective decisions pinned to the archive member."""
    repo = Repo(session, scope)
    doc, number = meta["document_id"], meta["revision"]
    rev = _batch_revision(repo, meta)
    latest = session.scalar(
        repo.select(RevisionRow)
        .with_only_columns(func.max(RevisionRow.revision))
        .where(RevisionRow.document_id == doc)
    )
    pending = []
    if number == latest:
        stmt = (
            repo.select(ReviewItem)
            .where(
                ReviewItem.job_id == meta["job_id"],
                ReviewItem.document_id == doc,
                ReviewItem.revision == number,
                ReviewItem.status.in_(OPEN),
            )
            .order_by(ReviewItem.created_at, ReviewItem.id)
        )
        for item in session.scalars(stmt):
            pending.append((item.target, item.status, item.reason_codes, item.atom_id, item.id))
    decisions = revision_decisions(session, scope.tenant_id, doc, number)
    if [d.id for d in decisions] != meta["review_decisions"]:
        raise ExportError("REVISION_MISMATCH", "review changed during export; download again")
    ir = apply_decisions(rev.ir, decisions, session=session) if decisions else rev.ir
    try:
        readings = _pinned_readings(repo, meta["job_id"], len(ir["document"]["pages"]))
        workbook.append(meta, ir, pending, number == latest, readings)
    except ValueError as exc:
        raise ExportError("EXPORT_TOO_LARGE", str(exc)) from exc


class ExportService:
    def __init__(self, db: Database, store: ArtifactStore) -> None:
        self.db = db
        self.store = store

    def create(
        self, scope: TenantScope, document_id: str, fmt: str, revision: int | None = None
    ) -> ExportRow:
        authorize(scope, "exports:create")
        # exports are cached per revision and shared, so they are full fidelity (no per-role redaction)
        authorize(scope, "evidence:sensitive")
        if fmt not in FORMATS:
            raise ExportError("UNSUPPORTED_FORMAT", fmt)
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            if not document_live(s, scope.tenant_id, document_id):
                raise LookupError(document_id)
            stmt = repo.select(RevisionRow).where(RevisionRow.document_id == document_id)
            stmt = (
                stmt.where(RevisionRow.revision == revision)
                if revision
                else stmt.order_by(RevisionRow.revision.desc()).limit(1)
            )
            rev = s.execute(stmt.with_for_update()).scalars().first()
            if rev is None:
                raise LookupError(document_id)
            decisions = revision_decisions(s, scope.tenant_id, document_id, rev.revision)
            issues = page_issues(rev.ir)
            cache_format = {
                "searchable_pdf": "searchable_pdf_u2",
                "xlsx": "xlsx_u3" if issues else "xlsx_u2",
                "jsonl": "jsonl_u2",
            }.get(fmt, fmt)
            # Pre-upgrade reviewed exports can include calculations made from
            # superseded inputs. Preserve their download IDs, never reuse them.
            if fmt != "searchable_pdf" and any(d.decision in ("correct", "reject") for d in decisions):
                cache_format += "_r1"
            existing = s.execute(
                select(ExportRow).where(
                    ExportRow.tenant_id == scope.tenant_id,
                    ExportRow.job_id == rev.job_id,
                    ExportRow.revision == rev.revision,
                    ExportRow.cache_format == cache_format,
                    ExportRow.review_seq == len(decisions),
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing
            ir = apply_decisions(rev.ir, decisions, session=s) if decisions else rev.ir
            job = repo.get(Job, rev.job_id)
            if job is None:
                raise LookupError(document_id)
            doc = repo.get(Document, document_id)
            extra: dict[str, Any] = {}
            if fmt == "searchable_pdf":
                if doc is None or doc.source_artifact_id is None:
                    raise LookupError(document_id)
                source_id = doc.source_artifact_id
                media = doc.media_type
                if ref := rev.ir.get("office_pdf"):
                    derived = repo.get(Artifact, ref["artifact_id"])
                    if (
                        not derived
                        or derived.parent_artifact_id != source_id
                        or derived.job_id != ref["job_id"]
                        or derived.kind != "office_pdf"
                        or derived.sha256 != ref["sha256"]
                        or derived.media_type != "application/pdf"
                    ):
                        raise ExportError("SEARCHABLE_PDF_FAILED", "Office projection mismatch")
                    source_id, media = derived.id, derived.media_type
                _, src = self.store.read(repo, source_id, include_hidden=True)
                data, extra = render_searchable_pdf(ir, src, media)
            elif fmt == "zip":
                data = render_zip(ir, rev.ir_sha256)
            else:
                try:
                    data = RENDERERS[fmt](ir)
                except TableShapeError as exc:
                    raise ExportError("INVALID_TABLE_STRUCTURE", str(exc)) from exc
                except ValueError as exc:
                    raise ExportError("EXPORT_TOO_LARGE", str(exc)[:200]) from exc
            art = self.store.put_bytes(
                repo,
                data,
                kind="export",
                media_type=FORMATS[fmt],
                job_id=job.id,
                visible=True,
                parent_id=doc.source_artifact_id if doc else None,
            )
            row = ExportRow(
                id=new_id("exp"),
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                job_id=job.id,
                document_id=document_id,
                revision=rev.revision,
                cache_format=cache_format,
                artifact_id=art.id,
                manifest={
                    "sha256": art.sha256,
                    "size": art.size_bytes,
                    "page_issues": issues,
                    "revision_sha256": rev.ir_sha256,
                    "review_decisions": [d.id for d in decisions],
                    **extra,
                },
                review_seq=len(decisions),
            )
            repo.add(row)
            return row

    def batch(
        self,
        scope: TenantScope,
        job_ids: list[str],
        fmt: str,
        *,
        workbook_locale: Language | None = None,
        include_table_cells: bool = False,
        include_ocr_conflicts: bool = False,
        require_latest: bool = False,
        review_snapshots: dict[str, str] | None = None,
        pdf_gaps: list[int] | None = None,
    ) -> bytes:
        """Package pinned exports with their individual review snapshots and hashes."""
        authorize(scope, "jobs:read")
        authorize(scope, "exports:create")
        authorize(scope, "evidence:sensitive")
        if review_snapshots is not None:
            authorize(scope, "reviews:read")
            if set(review_snapshots) != set(job_ids):
                raise ExportError("INVALID_BATCH", "expected one review snapshot per selected job")
        if include_ocr_conflicts and workbook_locale is None:
            raise ExportError("INVALID_BATCH", "OCR conflicts require an Excel summary")
        if include_table_cells and workbook_locale is None:
            raise ExportError("INVALID_BATCH", "table cells require an Excel summary")
        if workbook_locale is not None:
            authorize(scope, "reviews:read")
            if workbook_locale not in ("zh-CN", "en"):
                raise ExportError("INVALID_BATCH", "unsupported workbook language")
        try:
            workbook = (
                BatchWorkbook(
                    workbook_locale,
                    include_table_cells=include_table_cells,
                    include_ocr_conflicts=include_ocr_conflicts,
                )
                if workbook_locale
                else None
            )
        except ValueError as exc:
            raise ExportError("EXPORT_TOO_LARGE", str(exc)) from exc
        if not 1 <= len(job_ids) <= 20 or len(job_ids) != len(set(job_ids)):
            raise ExportError("INVALID_BATCH", "expected 1 to 20 distinct jobs")
        with self.db.tenant_session(scope) as session:
            stmt = Repo(session, scope).select(Job).where(Job.id.in_(job_ids))
            jobs = {job.id: job for job in session.scalars(stmt)}
            for jid in job_ids:
                job = jobs.get(jid)
                if job is None or not document_live(session, scope.tenant_id, job.document_id):
                    raise LookupError(jid)
                if job.result_revision is None:
                    raise ExportError("RESULT_NOT_READY", "one or more jobs have no result revision")

            if review_snapshots is not None and not reviews_match(
                Repo(session, scope), jobs, review_snapshots
            ):
                raise ExportError("BATCH_CHANGED", "reviews changed since preview")
            if require_latest and not latest_selection(Repo(session, scope), list(jobs.values())):
                raise ExportError("BATCH_CHANGED", "refresh the batch and select current results")
        rows = []
        size = 0
        for jid in job_ids:
            job = jobs[jid]
            row = self.create(scope, job.document_id, fmt, job.result_revision)
            if row.job_id != jid:
                raise ExportError("REVISION_MISMATCH", "result revision belongs to a different job")
            size += row.manifest["size"]
            if size > MAX_BATCH_BYTES:
                raise ExportError("EXPORT_TOO_LARGE", "batch exceeds 64 MiB; select fewer files")
            rows.append(row)
        manifest = []
        buffer = io.BytesIO()
        with self.db.tenant_session(scope) as session, zipfile.ZipFile(buffer, "w") as archive:
            repo = Repo(session, scope)
            for i, row in enumerate(rows, 1):
                doc = repo.get(Document, row.document_id)
                if doc is None or doc.deleted_at is not None:
                    raise LookupError(row.document_id)
                art, data = self.store.read(repo, row.artifact_id)
                # Exports predating review handoff were migrated with a zero review sequence.
                decisions = row.manifest.get("review_decisions", [] if row.review_seq == 0 else None)
                if not isinstance(decisions, list) or len(decisions) != row.review_seq:
                    raise ExportError("EXPORT_TAMPERED", "incomplete export review snapshot")
                name = _batch_path(i, doc.filename, fmt)
                archive.writestr(zipfile.ZipInfo(name), data)
                manifest.append(
                    {
                        "path": name,
                        "source_filename": doc.filename,
                        "job_status": jobs[row.job_id].status,
                        **({"text_layer": row.manifest["text_layer"]} if fmt == "searchable_pdf" else {}),
                        "job_id": row.job_id,
                        "document_id": row.document_id,
                        "revision": row.revision,
                        "export_id": row.id,
                        "format": fmt,
                        "sha256": art.sha256,
                        "revision_sha256": row.manifest["revision_sha256"],
                        "review_decisions": decisions,
                    }
                )
                issues = row.manifest.get("page_issues")
                if issues is None:
                    # Legacy cached member: resolve the exact immutable revision, never latest.
                    issues = page_issues(_batch_revision(repo, manifest[-1]).ir)
                if issues:
                    manifest[-1]["page_issues"] = issues
                if fmt == "searchable_pdf" and pdf_gaps is not None:
                    layer = row.manifest["text_layer"]
                    if layer["pages_without_coverage"] or layer["skipped_without_bbox"]:
                        pdf_gaps.append(i)
                if workbook:
                    _append_workbook(session, scope, workbook, manifest[-1])
            package: dict[str, Any] = {"kind": "omniocr.batch-export.v1", "files": manifest}
            if workbook:
                try:
                    summary = workbook.render()
                except ValueError as exc:
                    raise ExportError("EXPORT_TOO_LARGE", str(exc)) from exc
                if size + len(summary) > MAX_BATCH_BYTES:
                    raise ExportError("EXPORT_TOO_LARGE", "summary exceeds remaining batch budget")
                archive.writestr(zipfile.ZipInfo("summary.xlsx"), summary)
                package.update(
                    kind="omniocr.batch-export.v2",
                    workbook={
                        "path": "summary.xlsx",
                        "sha256": hashlib.sha256(summary).hexdigest(),
                        "locale": workbook_locale,
                    },
                )
            if require_latest or review_snapshots is not None:
                for export in rows:
                    decisions = revision_decisions(
                        session, scope.tenant_id, export.document_id, export.revision
                    )
                    if [d.id for d in decisions] != export.manifest.get("review_decisions", []):
                        raise ExportError("BATCH_CHANGED", "reviews changed during export")
                if review_snapshots is not None and not reviews_match(repo, jobs, review_snapshots):
                    raise ExportError("BATCH_CHANGED", "reviews changed during export")
                if require_latest and not latest_selection(repo, list(jobs.values())):
                    raise ExportError("BATCH_CHANGED", "batch changed during export")
            metadata = json.dumps(package, ensure_ascii=False).encode()
            if len(metadata) > 1024 * 1024:
                raise ExportError("EXPORT_TOO_LARGE", "batch manifest exceeds size limit")
            archive.writestr(zipfile.ZipInfo("manifest.json"), metadata)
        return buffer.getvalue()
