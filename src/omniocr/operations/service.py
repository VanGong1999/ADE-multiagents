"""Product operations over pinned revisions (FR-09.1-09.8, FR-28.4, FR-32.4).

Every operation reads a stored revision by (document, revision) and never mutates it. Both parse and
split produce new revisions through normal intake.
``extract`` runs the deterministic local rules provider on the pinned IR synchronously; remote
extractors stay on the job path where the plan, broker and egress gates apply."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select

from omniocr.api import evidence as ev_api
from omniocr.app_context import AppContext
from omniocr.domain.evidence import CitationIndex
from omniocr.domain.ids import TenantScope
from omniocr.domain.ir import DocumentRevision
from omniocr.domain.states import JobStatus
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import ProposeEnv, RulesProvider
from omniocr.identity.service import PERMISSIONS, authorize
from omniocr.intake.retention import document_live
from omniocr.operations import classify as cls
from omniocr.operations.crosscheck import crosscheck
from omniocr.operations.field_review import review_pair
from omniocr.operations.ocr_sources import FamilyPair, pinned_families
from omniocr.operations.splits import scope_pages
from omniocr.pipeline.queue import budget_outstanding
from omniocr.relations.store import GraphStore, StoreError
from omniocr.schema.compiler import SchemaError, compile_schema
from omniocr.schema.registry import RegistryError
from omniocr.schema.templates import TEMPLATES
from omniocr.storage.models import Artifact, Document, Invocation, Job, PageRow, RevisionRow
from omniocr.storage.repo import Repo

MAX_COMPARE_FIELDS = 2000
PHYSICAL_EDGES = {"contains", "key_value", "header_of"}
LOGICAL_EDGES = {"continues", "refers_to", "footnote_of", "mention_of", "same_as", "evidence_of"}


@dataclass
class OpError(Exception):
    status: int
    code: str
    detail: str = ""


def _norm(v: Any) -> str | None:
    if v is None:
        return None
    return " ".join(str(v).split())


def _comparison_fields(
    bundle: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[tuple[int, int, str, str], dict[str, Any]]]:
    """Match by the physical page range and template. Record indices are local to one revision."""
    parts = []
    groups = {}
    for part in (bundle.get("split") or {}).get("ranges", []):
        parts.append({k: part[k] for k in ("start", "end", "template")})
        groups[f"records[{part['index']}]"] = (part["start"], part["end"], part["template"] or "")
    index = {}
    for field in bundle["fields"]:
        name = field["name"]
        root, _, suffix = name.partition(".")
        key = (*groups[root], suffix) if root in groups else (-1, -1, "", name)
        index[key] = field
    return parts, index


def _revision_readings(doc: dict[str, Any]) -> list[dict[str, str | None]]:
    """Report engines that returned candidates, including native text and mixed pages."""
    versions = {(c["engine_id"], c.get("engine_version")) for c in doc.get("candidates", [])}
    return [
        {"id": engine, "version": version}
        for engine, version in sorted(versions, key=lambda v: (v[0], v[1] or ""))
    ]


class OperationsService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.graphs = GraphStore(ctx.db)

    # ------------------------------------------------------------------ helpers

    def _revision(self, scope: TenantScope, document_id: str, revision: int | None) -> RevisionRow:
        with self.ctx.db.tenant_session(scope) as s:
            row = ev_api.load_revision(s, scope, document_id, revision)
            s.expunge(row)
            return row

    @staticmethod
    def _ir(row: RevisionRow) -> DocumentRevision:
        return DocumentRevision.model_validate(row.ir["document"])

    # ------------------------------------------------------------------ FR-09.1 inspect

    def inspect(self, scope: TenantScope, document_id: str, revision: int | None) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with self.ctx.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            doc = repo.get(Document, document_id)
            if doc is None or not document_live(s, scope.tenant_id, document_id):
                raise OpError(404, "NOT_FOUND", "document")
            revs = (
                s.execute(
                    repo.select(RevisionRow)
                    .where(RevisionRow.document_id == document_id)
                    .order_by(RevisionRow.revision)
                )
                .scalars()
                .all()
            )
            if not revs:
                return {
                    "document_id": document_id,
                    "media_type": doc.media_type,
                    "page_count": doc.page_count,
                    "sha256": doc.sha256,
                    "revisions": [],
                    "pages": None,
                    "pages_reason": "NO_REVISION",
                }
            row = ev_api.load_revision(s, scope, document_id, revision)
            rev = self._ir(row)
            return {
                "document_id": document_id,
                "media_type": doc.media_type,
                "page_count": doc.page_count,
                "sha256": doc.sha256,
                "revisions": [
                    {
                        "revision": r.revision,
                        "ir_sha256": r.ir_sha256,
                        "job_id": r.job_id if r.purged_at is None else None,
                    }
                    for r in revs
                ],
                "revision": row.revision,
                "pages": [
                    {
                        "page_index": p.page_index,
                        "page_number": p.page_number,
                        "outcome": p.outcome,
                        "failure_reason": p.failure_reason,
                        "page_class": p.page_class,
                        "content_class": p.content_class,
                        "width_px": p.width_px,
                        "height_px": p.height_px,
                        "render_dpi": p.render_dpi,
                        "atoms": dict(sorted(_count(a.kind for a in p.atoms).items())),
                        "localization": dict(sorted(_count(a.localization for a in p.atoms).items())),
                    }
                    for p in rev.pages
                ],
            }

    # ------------------------------------------------------------------ FR-09.2 parse / reprocess

    def parse(
        self, scope: TenantScope, document_id: str, key: str | None, options: dict[str, Any] | None
    ) -> dict[str, Any]:
        try:
            res = self.ctx.intake.reprocess(scope, document_id, key, options)
        except LookupError as exc:
            raise OpError(404, "NOT_FOUND", "document") from exc
        return {
            "job_id": res.job_id,
            "document_id": res.document_id,
            "replayed": res.replayed,
            "status_url": f"/api/v1/jobs/{res.job_id}",
            "note": "the result becomes the next revision; earlier revisions are kept unchanged",
        }

    # ------------------------------------------------------------------ FR-09.3 ground / verify

    def verify(
        self, scope: TenantScope, document_id: str, revision: int | None, fields: list[str] | None
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        row = self._revision(scope, document_id, revision)
        bundle, warnings = ev_api.scoped_bundle(scope, row)
        names = [f["name"] for f in bundle["fields"]]
        unknown = sorted(set(fields or []) - set(names))
        if unknown:
            raise OpError(422, "UNKNOWN_FIELD", ",".join(unknown[:20]))
        out = []
        for name in fields or names:
            ev = ev_api.field_evidence(scope, row, name)
            refs = ev["evidence"]
            out.append(
                {
                    "field": name,
                    "disposition": ev["disposition"],
                    "evidence": len(refs),
                    "verified": sum(1 for r in refs if r["verified"]),
                    "failures": sorted({r["reason"] for r in refs if not r["verified"] and r["reason"]}),
                    "granularity": sorted({r["granularity"] for r in refs}),
                    "localization": sorted({r["localization"] for r in refs}),
                    "status": "no_evidence"
                    if not refs
                    else "verified"
                    if all(r["verified"] for r in refs)
                    else "failed",
                }
            )
        return {
            "document_id": document_id,
            "revision": row.revision,
            "fields": out,
            "summary": dict(sorted(_count(f["status"] for f in out).items())),
            "warnings": warnings,
        }

    # ------------------------------------------------------------------ FR-09.4 extract on a pinned IR

    def extract(
        self,
        scope: TenantScope,
        document_id: str,
        revision: int | None,
        schema: dict[str, Any],
        *,
        page_index: int | None = None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:create")
        try:
            pin = self.ctx.intake.schemas.resolve_for_job(scope, schema)
            compiled = compile_schema(pin["document"])
        except (RegistryError, SchemaError) as exc:
            code = getattr(exc, "code", "INVALID_SCHEMA")
            raise OpError(422, code, str(getattr(exc, "detail", exc))[:200]) from exc
        row = self._revision(scope, document_id, revision)
        if ev_api.hidden_kinds(scope):
            raise OpError(403, "FORBIDDEN", "extraction needs unredacted evidence")
        rev = self._ir(row)
        arts = {int(k): v for k, v in (row.ir.get("page_artifacts") or {}).items()}
        if page_index is not None:
            if revision is None:
                raise OpError(422, "REVISION_REQUIRED", "page preview requires a pinned revision")
            page = next((p for p in rev.pages if p.page_index == page_index), None)
            if page is None or page.outcome == "failed":
                raise OpError(422, "PAGE_UNAVAILABLE", "page missing or failed")
            rev = scope_pages(rev, page_index, page_index + 1)
            arts = {k: v for k, v in arts.items() if k == page_index}
        contexts: list[str] = []

        def put_context(blob: bytes) -> str:
            contexts.append(hashlib.sha256(blob).hexdigest())
            return f"inline:{contexts[-1][:16]}"

        try:
            ext = ExtractionEngine(compiled, [RulesProvider()]).run(rev, arts, ProposeEnv(scope, put_context))
        except ValueError as exc:
            raise OpError(422, "DOCUMENT_TOO_LARGE", str(exc)[:200]) from exc
        return {
            "document_id": document_id,
            "revision": row.revision,
            "revision_sha256": row.ir_sha256,
            "schema": {k: pin[k] for k in ("source", "name", "version", "digest")},
            "extractor": "rules",
            "persisted": False,
            **({"page_index": page_index} if page_index is not None else {}),
            "fields": ext.fields,
            "arrays": ext.arrays,
            "log": {"chunks": ext.log.chunks},
        }

    # ------------------------------------------------------------------ FR-09.5 classify / split / section

    def classify(
        self, scope: TenantScope, document_id: str, revision: int | None, templates: list[str] | None
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        chosen = templates or sorted(TEMPLATES)
        missing = sorted(set(chosen) - set(TEMPLATES))
        if missing:
            raise OpError(422, "UNKNOWN_TEMPLATE", ",".join(missing))
        row = self._revision(scope, document_id, revision)
        bundle, _ = ev_api.scoped_bundle(scope, row)
        rev = DocumentRevision.model_validate(bundle["document"])
        compiled = {t: compile_schema(TEMPLATES[t]) for t in chosen}
        pages = cls.classify_pages(rev, compiled)
        label, reason = cls.document_label(pages)
        heads, truncated = cls.sections(rev)
        return {
            "document_id": document_id,
            "revision": row.revision,
            "method": {"kind": "label_overlap", "min_score": cls.MIN_SCORE, "margin": cls.MARGIN},
            "document_label": label,
            "document_reason": reason,
            "pages": [
                {
                    "page_index": p.page_index,
                    "label": p.label,
                    "score": p.score,
                    "scores": p.scores,
                    "reason": p.reason,
                }
                for p in pages
            ],
            "ranges": [r.to_json() for r in cls.split(pages)],
            "sections": heads,
            "sections_truncated": truncated,
        }

    # ------------------------------------------------------------------ FR-09.6 graph views

    def graph_view(
        self, scope: TenantScope, document_id: str, revision: int | None, view: str
    ) -> dict[str, Any]:
        kinds = PHYSICAL_EDGES if view == "physical" else LOGICAL_EDGES
        try:
            g = self.graphs.get(scope, document_id, revision)
        except StoreError as exc:
            raise OpError(exc.status, exc.code, exc.detail) from exc
        graph = g["graph"]
        edges = [e for e in graph.get("edges", []) if e.get("kind") in kinds]
        used = {e.get("src") for e in edges} | {e.get("dst") for e in edges}
        nodes = [n for n in graph.get("nodes", []) if n.get("node_id") in used]
        return {k: v for k, v in g.items() if k != "graph" and k != "report"} | {
            "view": view,
            "edge_kinds": sorted(kinds),
            "graph": {"nodes": nodes, "edges": edges},
        }

    # ------------------------------------------------------------------ FR-09.7 evaluate / compare

    def evaluate(
        self,
        scope: TenantScope,
        document_id: str,
        revision: int | None,
        truth: dict[str, str | None] | None,
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        row = self._revision(scope, document_id, revision)
        bundle, warnings = ev_api.scoped_bundle(scope, row)
        fields = {f["name"]: f for f in bundle["fields"]}
        filled = [n for n, f in fields.items() if f.get("normalized") not in (None, "")]
        base = {
            "document_id": document_id,
            "revision": row.revision,
            "fields": len(fields),
            "filled": len(filled),
            "coverage": round(len(filled) / len(fields), 4) if fields else None,
            "dispositions": dict(sorted(_count(f.get("disposition") for f in fields.values()).items())),
            "warnings": warnings,
        }
        if not truth:
            return base | {"accuracy": None, "accuracy_reason": "NO_GROUND_TRUTH", "per_field": None}
        per = []
        for name, want in sorted(truth.items()):
            got = _norm(fields[name].get("normalized")) if name in fields else None
            w = _norm(want)
            if w is None:
                outcome = "correct_missing" if got is None else "spurious"
            elif got is None:
                outcome = "missing"
            else:
                outcome = "correct" if got == w else "wrong"
            per.append({"field": name, "outcome": outcome, "in_result": name in fields})
        hits = sum(1 for p in per if p["outcome"] in ("correct", "correct_missing"))
        return base | {
            "accuracy": round(hits / len(per), 4),
            "accuracy_reason": None,
            "metric": "exact_match_after_whitespace_normalization",
            "truth_source": "caller_supplied",
            "per_field": per,
        }

    def compare(
        self, scope: TenantScope, document_id: str, base_revision: int, other_revision: int
    ) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        a = self._revision(scope, document_id, base_revision)
        b = self._revision(scope, document_id, other_revision)
        left, fa = _comparison_fields(ev_api.scoped_bundle(scope, a)[0])
        right, fb = _comparison_fields(ev_api.scoped_bundle(scope, b)[0])
        names = sorted(set(fa) | set(fb))
        if len(names) > MAX_COMPARE_FIELDS:
            raise OpError(422, "LIMIT_EXCEEDED", f"at most {MAX_COMPARE_FIELDS} fields")
        changes = []
        counts = dict(same=0, different=0, only_base=0, only_other=0, empty=0)
        visible = not ev_api.hidden_kinds(scope)
        families: FamilyPair | None = None
        if visible:
            with self.ctx.db.tenant_session(scope) as session:
                repo = Repo(session, scope)
                families = pinned_families(repo, a), pinned_families(repo, b)
        sources = None
        reviews = []
        unresolved = []
        for n in names:
            x, y = fa.get(n), fb.get(n)
            va, vb = _norm((x or {}).get("normalized")), _norm((y or {}).get("normalized"))
            if visible and x and y:
                conflict = any("FIELD_CONFLICT" in (f.get("reasons") or []) for f in (x, y))
                withheld = any(
                    not v and (f.get("raw") or f.get("alternatives") or f.get("evidence"))
                    for v, f in ((va, x), (vb, y))
                )
                if conflict or withheld:
                    unresolved.append(
                        {
                            "base": x["name"],
                            "other": y["name"],
                            "reason": "conflict" if conflict else "withheld",
                        }
                    )
            if va and vb:
                counts["same" if va == vb else "different"] += 1
                if visible and va == vb and x and y:
                    if sources is None:
                        sources = [
                            CitationIndex(DocumentRevision.model_validate(r.ir["document"])) for r in (a, b)
                        ]
                    reviews.append(
                        {
                            "base": x["name"],
                            "other": y["name"],
                            "status": review_pair(sources[0], sources[1], x, y, families),
                        }
                    )
            elif va or vb:
                counts["only_base" if va else "only_other"] += 1
            else:
                counts["empty"] += 1
            if x is None or y is None:
                changes.append(
                    {
                        "field": (x or y or {})["name"],
                        "change": "added" if x is None else "removed",
                        "values": [(x or {}).get("normalized"), (y or {}).get("normalized")],
                    }
                )
                continue
            value = va != vb
            disp = x.get("disposition") != y.get("disposition")
            if value or disp:
                changes.append(
                    {
                        "field": x["name"],
                        **({"other_field": y["name"]} if y["name"] != x["name"] else {}),
                        "change": "value" if value else "disposition",
                        "disposition": [x.get("disposition"), y.get("disposition")],
                        "values": [x.get("normalized"), y.get("normalized")],
                    }
                )
        doc_a, doc_b = a.ir["document"], b.ir["document"]
        return {
            "document_id": document_id,
            "base": {"revision": a.revision, "ir_sha256": a.ir_sha256},
            "other": {"revision": b.revision, "ir_sha256": b.ir_sha256},
            "identical": a.ir_sha256 == b.ir_sha256,
            "pages": [len(doc_a.get("pages", [])), len(doc_b.get("pages", []))],
            "field_changes": changes,
            **(
                {
                    "readings": {
                        "crosscheck": crosscheck(doc_a, doc_b, families),
                        "field_review": reviews,
                        "unresolved": unresolved,
                        "base": _revision_readings(doc_a),
                        "other": _revision_readings(doc_b),
                        "counts": counts,
                    }
                }
                if not ev_api.hidden_kinds(scope)
                else {}
            ),
            **(
                {"records": {"base": left, "other": right}}
                if (left or right) and not ev_api.hidden_kinds(scope)
                else {}
            ),
        }

    # ------------------------------------------------------------------ FR-28.4 capabilities

    def capabilities(self, scope: TenantScope) -> dict[str, Any]:
        def ok(perm: str) -> bool:
            try:
                authorize(scope, perm)
            except PermissionError:
                return False
            return True

        ops = [
            {
                "op": op,
                "method": m,
                "path": p,
                "permission": perm,
                "allowed": ok(perm) and (op != "split" or (ok("jobs:read") and ok("evidence:sensitive"))),
            }
            for op, m, p, perm in OPERATIONS
        ]
        from omniocr.intake.office import OFFICE, executable

        ctx = self.ctx
        return {
            "api_version": "v1",
            **(
                {"office_conversion": {"extensions": sorted(OFFICE), "coordinates": "converted_pdf"}}
                if executable()
                else {}
            ),
            "profile": ctx.profile.name,
            "scope": ctx.profile.scope.value,
            "roles": sorted(scope.roles),
            "operations": ops,
            "engines": [
                {"id": e.id, "status": e.status.value, "enabled": e.id in ctx.profile.engines}
                for e in ctx.registry.engines
            ],
            "external_validation": [
                {"id": d.id, "capability": d.capability, "status": d.status.value}
                for d in ctx.registry.deepseek
            ],
            "schema_templates": sorted(TEMPLATES),
            "sync_extractors": ["rules"],
            "export_formats": sorted(EXPORT_FORMATS),
            "limits": {
                "max_file_bytes": ctx.profile.limits.max_file_bytes,
                "max_pages": ctx.profile.limits.max_pages,
                "page_size_max": 200,
            },
            "permissions_known": sorted(PERMISSIONS),
            "content_grants_authority": False,
        }

    # ------------------------------------------------------------------ FR-32.4 usage / result manifest

    def usage(self, scope: TenantScope, job_id: str) -> dict[str, Any]:
        authorize(scope, "jobs:read")
        with self.ctx.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            job = repo.get(Job, job_id)
            if job is None or not document_live(s, scope.tenant_id, job.document_id):
                raise OpError(404, "NOT_FOUND", "job")
            pages = s.execute(select(PageRow.outcome).where(PageRow.job_id == job.id)).scalars().all()
            units = func.sum(Invocation.billable_units)
            inv = s.execute(
                select(Invocation.provider, Invocation.state, func.count(), units)
                .where(Invocation.job_id == job.id)
                .group_by(Invocation.provider, Invocation.state)
            ).all()
            arts = s.execute(
                select(func.count(), func.coalesce(func.sum(Artifact.size_bytes), 0)).where(
                    Artifact.job_id == job.id
                )
            ).one()
            terminal = JobStatus(job.status).terminal
            return {
                "job_id": job.id,
                "document_id": job.document_id,
                "status": job.status,
                "result_revision": job.result_revision,
                "pages": {
                    "total": len(pages),
                    "outcomes": dict(sorted(_count(p or "pending" for p in pages).items())),
                },
                "invocations": [
                    {"provider": p, "state": st, "count": int(n), "billable_units": int(u or 0)}
                    for p, st, n, u in sorted(inv, key=lambda r: (r[0], r[1]))
                ],
                "budget": {"limit_units": job.budget_units, "used_units": budget_outstanding(s, job.id)},
                "artifacts": {"count": int(arts[0]), "bytes": int(arts[1])},
                "duration_s": (job.updated_at - job.created_at).total_seconds() if terminal else None,
                "duration_reason": None if terminal else "JOB_NOT_TERMINAL",
                "tokens": None,
                "tokens_reason": "NOT_METERED_PER_JOB",
                "cost": None,
                "cost_reason": "NO_PRICED_ENGINE_IN_PROFILE",
            }


def _count(items: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        k = str(i)
        out[k] = out.get(k, 0) + 1
    return out


EXPORT_FORMATS = {"json", "markdown", "evidence", "csv", "zip", "searchable_pdf", "xlsx", "jsonl"}

OPERATIONS: list[tuple[str, str, str, str]] = [
    ("submit", "POST", "/api/v1/jobs", "jobs:create"),
    ("status", "GET", "/api/v1/jobs/{job_id}", "jobs:read"),
    ("result", "GET", "/api/v1/jobs/{job_id}/result", "jobs:read"),
    ("events", "GET", "/api/v1/jobs/{job_id}/events", "jobs:read"),
    ("cancel", "POST", "/api/v1/jobs/{job_id}/cancel", "jobs:cancel"),
    ("usage", "GET", "/api/v1/jobs/{job_id}/usage", "jobs:read"),
    ("inspect", "GET", "/api/v1/documents/{document_id}/inspect", "jobs:read"),
    ("parse", "POST", "/api/v1/documents/{document_id}/parse", "jobs:create"),
    ("verify", "POST", "/api/v1/documents/{document_id}/verify", "jobs:read"),
    ("extract", "POST", "/api/v1/documents/{document_id}/extract", "jobs:create"),
    ("split", "POST", "/api/v1/documents/{document_id}/split", "jobs:create"),
    ("classify", "POST", "/api/v1/documents/{document_id}/classify", "jobs:read"),
    ("graph_view", "GET", "/api/v1/documents/{document_id}/graph/views/{view}", "graph:read"),
    ("evaluate", "POST", "/api/v1/documents/{document_id}/evaluate", "jobs:read"),
    ("compare", "GET", "/api/v1/documents/{document_id}/compare", "jobs:read"),
    ("export", "POST", "/api/v1/documents/{document_id}/exports", "exports:create"),
    ("review", "POST", "/api/v1/reviews/{item_id}/decisions", "reviews:write"),
    ("schemas", "GET", "/api/v1/schemas", "schemas:read"),
]
