"""Replay (FR-31.2).

* ``trace_replay`` is read-only: it re-reads every artifact the job's ledger and manifests reference,
  under the caller's *current* authorization. Deleted or revoked material is reported as
  EVIDENCE_NO_LONGER_ACCESSIBLE - current deletion prevails over historical access.
* ``deterministic_replay`` runs the pipeline again in an isolated, throw-away context (its own database
  and artifact store) whose engines only serve the responses recorded in the source job's invocation
  ledger. An unrecorded request fails instead of reaching any engine, nothing is written to the source
  database, and the result is compared on a canonical projection (text, geometry, dispositions) because
  identifiers are freshly generated. It proves pipeline determinism for fixed responses; it does not
  claim a real model would answer the same way twice.
"""

from __future__ import annotations

import hashlib
import io
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from omniocr.domain.ids import TenantScope, new_id
from omniocr.engines.base import (
    EngineError,
    EngineErrorCode,
    EngineProvider,
    EngineResult,
    HealthReport,
    HealthState,
    PageInput,
    ProviderCapabilities,
    RawObservation,
    VisualRegion,
)
from omniocr.engines.health import BreakerBoard
from omniocr.identity.service import IdentityService, authorize
from omniocr.intake.retention import document_live
from omniocr.observability.deadletter import RerunRefused, replay_options
from omniocr.operations.splits import SplitPin
from omniocr.pipeline.raster import RasterInput
from omniocr.storage.artifacts import ArtifactIntegrityError
from omniocr.storage.models import (
    Artifact,
    ContextManifestRow,
    Document,
    Invocation,
    Job,
    RevisionRow,
    SchemaVersion,
    WorkItem,
)
from omniocr.storage.repo import Repo

if TYPE_CHECKING:
    from omniocr.app_context import AppContext


def _bound_input(repo: Repo, inv: Invocation, art: Artifact, mid: object) -> bool:
    """Validate the specific pre-call manifest. A later snapshot cannot authorize this read."""
    if not isinstance(mid, str):
        return False
    row = repo.get(ContextManifestRow, mid)
    if row is None or row.job_id != inv.job_id or row.node_id != inv.node_id:
        return False
    m = row.manifest
    if (
        m.get("attempt_id") != inv.attempt
        or m.get("node_id") != inv.node_id
        or m.get("tenant_id") != inv.tenant_id
        or m.get("workspace_id") != repo.scope.workspace_id
        or hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest() != row.digest
    ):
        return False
    ref = {
        "kind": "render",
        "ref_id": art.id,
        "sha256": art.sha256,
        "size": art.size_bytes,
        "authority_class": "untrusted_document",
    }
    if not all(ref in m.get(k, []) for k in ("authorized", "selected", "materialized")):
        return False
    asm = m.get("assembly") or {}
    wire = asm.get("wire") or {}
    key = f"render:{art.id}"
    evidence = {
        "id": key,
        "locator": f"{key}@{art.sha256}",
        "bytes": art.size_bytes,
        "authority": "untrusted_document",
        "data": "",
    }
    return bool(
        _sha(wire) == asm.get("wire_digest")
        and key in asm.get("materialized", [])
        and evidence in wire.get("evidence", [])
    )


def verify_raster_receipt(
    repo: Repo, inv: Invocation, result: dict[str, Any], art: Artifact | None
) -> RasterInput | None:
    """A completed result belongs to one scoped invocation and its exact provider input."""
    if "raster" not in result:
        return None  # Historical recordings carry no assertion about the bytes sent.
    try:
        raster = RasterInput.model_validate(result["raster"])
    except ValueError as exc:
        raise ValueError("RASTER_RECEIPT_MISMATCH") from exc
    roi = list(raster.roi) if raster.roi is not None else None
    mapping = result.get("coordinate_mapping") or {}
    if (
        art is None
        or not _bound_input(repo, inv, art, result.get("input_manifest_id"))
        or art.job_id != inv.job_id
        or art.tenant_id != inv.tenant_id
        or art.media_type != "image/png"
        or art.tombstoned_at
        or art.purged_at
        or art.sha256 != raster.sha256
        or art.size_bytes != raster.size
        or result.get("input_artifact_id") != art.id
        or inv.materialized != [art.id]
        or result.get("invocation_id") != inv.id
        or result.get("engine_id") != inv.provider
        or result.get("page_index") != raster.page
        or result.get("roi") != roi
        or (inv.tool == "ocr.recognize_roi") != (roi is not None)
        or (
            roi is not None
            and (
                art.visible
                or art.parent_artifact_id != mapping.get("source_artifact_id")
                or mapping.get("input_artifact_id") != art.id
                or mapping.get("input_sha256") != raster.sha256
            )
        )
        or (inv.wire_digest != (None if inv.delivery == "cache" else raster.digest(inv.request_fp)))
    ):
        raise ValueError("RASTER_RECEIPT_MISMATCH")
    return raster


def trace_replay(ctx: AppContext, scope: TenantScope, job_id: str) -> dict[str, Any]:
    authorize(scope, "trace:read")
    refs: set[tuple[str, str]] = set()
    expected: dict[str, set[str]] = {}
    wires_checked, wire_mismatch = 0, []
    completed: dict[str, list[Invocation]] = {}
    raster_mismatch: list[dict[str, str]] = []
    rasters_verified = cached = legacy = 0
    readable_inputs: dict[str, Artifact] = {}
    with ctx.db.tenant_session(scope) as s:
        job = s.execute(
            select(Job).where(Job.id == job_id, Job.workspace_id == scope.workspace_id)
        ).scalar_one()
        for inv in s.execute(select(Invocation).where(Invocation.job_id == job.id)).scalars():
            refs.update(("invocation_input", a) for a in inv.materialized or [])
            if inv.result_artifact_id:
                refs.add(("invocation_result", inv.result_artifact_id))
                if inv.tool in ("ocr.recognize", "ocr.recognize_roi") and inv.state == "succeeded":
                    completed.setdefault(inv.result_artifact_id, []).append(inv)
        for m in s.execute(select(ContextManifestRow).where(ContextManifestRow.job_id == job.id)).scalars():
            for ref in m.manifest.get("materialized", []):
                aid = ref["ref_id"]
                refs.add(("manifest_input", aid))
                if ref.get("sha256"):
                    expected.setdefault(aid, set()).add(ref["sha256"])
            asm = m.manifest.get("assembly")
            if asm and "wire" in asm:
                wires_checked += 1
                wire = json.dumps(asm["wire"], ensure_ascii=False, sort_keys=True).encode()
                if hashlib.sha256(wire).hexdigest() != asm.get("wire_digest"):
                    wire_mismatch.append({"manifest_id": m.id, "node_id": m.node_id})
    ok, unavailable = 0, []
    for kind, aid in sorted(refs):
        if not aid.startswith("art_"):
            continue
        try:
            with ctx.db.tenant_session(scope) as s:
                artifact, payload = ctx.store.read(Repo(s, scope), aid, include_hidden=True)
                # Sorted refs ensure input bytes have already passed the artifact integrity check.
                if kind == "invocation_input":
                    readable_inputs[aid] = artifact
                if kind == "invocation_result":
                    for call in completed.get(aid, []):
                        try:
                            result = json.loads(payload)
                            if (
                                not isinstance(result, dict)
                                or artifact.job_id != job_id
                                or artifact.kind != "engine_result"
                            ):
                                raise ValueError("INVALID_OCR_RESULT")
                            raster = verify_raster_receipt(
                                Repo(s, scope),
                                call,
                                result,
                                readable_inputs.get(result.get("input_artifact_id", "")),
                            )
                            if raster is None:
                                legacy += 1
                            else:
                                rasters_verified += 1
                                cached += int(call.delivery == "cache")
                        except (TypeError, ValueError):
                            raster_mismatch.append({"invocation_id": call.id, "node_id": call.node_id})
                if kind == "manifest_input" and aid in expected and expected[aid] != {artifact.sha256}:
                    raise ArtifactIntegrityError("reference digest mismatch")
            ok += 1
        except ArtifactIntegrityError:
            unavailable.append({"kind": kind, "artifact_id": aid, "reason": "EVIDENCE_INTEGRITY_MISMATCH"})
        except (OSError, LookupError, PermissionError) as exc:
            unavailable.append(
                {
                    "kind": kind,
                    "artifact_id": aid,
                    "reason": f"EVIDENCE_NO_LONGER_ACCESSIBLE:{type(exc).__name__}",
                }
            )
    return {
        "job_id": job_id,
        "mode": "trace_replay",
        "checked": ok + len(unavailable),
        "readable": ok,
        "non_artifact_refs": sum(not aid.startswith("art_") for _, aid in refs),
        "unavailable": unavailable,
        "wires_checked": wires_checked,
        "wire_mismatch": wire_mismatch,
        "rasters_verified": rasters_verified,
        "rasters_cached": cached,
        "rasters_legacy": legacy,
        "raster_mismatch": raster_mismatch,
        "effects": "none",
    }


class RecordedProvider:
    """Serves only responses recorded in a source job's ledger; anything else is refused."""

    remote = False

    def __init__(self, engine_id: str, version: str | None, caps: ProviderCapabilities) -> None:
        self.engine_id = engine_id
        self._version = version
        self._caps = caps
        self.excluded_pages: set[int] = set()
        self.exact: dict[RasterInput, EngineResult] = {}
        self.recorded: dict[tuple[int, tuple[int, ...] | None, str], EngineResult] = {}
        self.served: list[tuple[int, tuple[int, ...] | None, str]] = []
        self.unrecorded: list[tuple[int, tuple[int, ...] | None, str]] = []

    def version(self) -> str | None:
        return self._version

    def bind_version(self, version: str | None, raster: RasterInput | None) -> None:
        # CNY glyph rereads share the provider ID but have a separate version
        # pinned by the ROI dispatcher. Ledger iteration order is unspecified.
        if raster is not None and raster.layout == "cny_words":
            return
        if self._version is None:
            self._version = version

    def permits_input(self, index: int, source: str, raster: str) -> bool:
        return index not in self.excluded_pages

    def capabilities(self) -> ProviderCapabilities:
        return self._caps

    def health(self) -> HealthReport:
        return HealthReport(self.engine_id, HealthState.READY, probe_cost="free")

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        variant = "none" if page.input_variant == "original" else page.input_variant.split("x", 1)[0]
        key = (page.page_index, tuple(page.roi) if page.roi else None, variant)
        # Never fall back to coordinates when a provider has exact records.
        res = self.exact.get(RasterInput.measure(page)) if self.exact else self.recorded.get(key)
        if res is None:
            self.unrecorded.append(key)
            raise EngineError(EngineErrorCode.UNSUPPORTED, "no recorded response for this request")
        self.served.append(key)
        return res


@dataclass
class ReplayResult:
    equal: bool
    source_projection_sha256: str
    replay_projection_sha256: str
    served: int
    atoms: int
    unrecorded: list[Any] = field(default_factory=list)
    replay_job_status: str = ""

    def to_json(self) -> dict[str, Any]:
        return {**self.__dict__, "mode": "deterministic_replay", "effects": "isolated"}


def projection(bundle: dict[str, Any]) -> dict[str, Any]:
    atoms = []
    for p in bundle.get("document", {}).get("pages", []):
        for a in p.get("atoms", []):
            poly = [[round(x, 1), round(y, 1)] for x, y in a["polygon"]] if a.get("polygon") else None
            atoms.append([p["page_index"], a["kind"], a.get("text"), poly, a.get("disposition")])
    field_keys = ("path", "name", "raw", "normalized", "value", "status", "disposition", "unit", "role")
    fields = sorted(
        ({key: f[key] for key in field_keys if key in f} for f in bundle.get("fields", [])),
        key=lambda field: json.dumps(field, ensure_ascii=False, sort_keys=True),
    )
    return {
        **({"split": bundle["split"]} if bundle.get("split") else {}),
        **({"body_route": bundle["body_route"]} if bundle.get("body_route") else {}),
        **({"template_route": bundle["template_route"]} if bundle.get("template_route") else {}),
        **({"page_languages": bundle["page_languages"]} if bundle.get("page_languages") else {}),
        "deskew": [
            [
                p["page_index"],
                p.get("render_sha256"),
                {
                    k: v
                    for k, v in p["deskew"].items()
                    if k not in ("original_artifact_id", "recovery_artifact_id")
                },
            ]
            for p in bundle.get("document", {}).get("pages", [])
            if p.get("deskew")
        ],
        "orientation": [
            [p["page_index"], p.get("applied_turn", 0), p.get("orientation"), p.get("render_sha256")]
            for p in bundle.get("document", {}).get("pages", [])
            if p.get("applied_turn") or p.get("orientation")
        ],
        "atoms": atoms,
        "fields": fields,
        "repair_exit": (bundle.get("repair") or {}).get("exit_reason"),
    }


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def deterministic_replay(ctx: AppContext, scope: TenantScope, job_id: str, workdir: Path) -> ReplayResult:
    from omniocr.app_context import build_context

    authorize(scope, "trace:read")
    authorize(scope, "evidence:sensitive")
    with ctx.db.tenant_session(scope) as s:
        repo = Repo(s, scope)
        job = repo.get(Job, job_id)
        if job is None or not document_live(s, scope.tenant_id, job.document_id):
            raise LookupError(job_id)
        doc = repo.get(Document, job.document_id)
        if doc is None or doc.source_artifact_id is None:
            raise LookupError(job_id)
        _, source = ctx.store.read(repo, doc.source_artifact_id)
        first = (
            s.execute(select(WorkItem).where(WorkItem.job_id == job.id).order_by(WorkItem.created_at))
            .scalars()
            .first()
        )
        assert first is not None
        if job.result_revision is None:
            raise ValueError("RESULT_NOT_READY")
        if job.profile != ctx.profile.name:
            raise ValueError("REPLAY_PROFILE_MISMATCH")
        stored = first.payload["options"]
        if any(name != "rules" for name in stored.get("extractors", [])):
            raise ValueError("EXTRACTION_REPLAY_UNAVAILABLE")
        try:
            options = replay_options(stored)
        except RerunRefused as exc:
            raise ValueError(exc.code) from exc
        split = SplitPin.model_validate(stored["split"]).request if stored.get("split") else None
        if split:
            parent = s.scalars(
                repo.select(RevisionRow).where(
                    RevisionRow.document_id == doc.id, RevisionRow.revision == split.revision
                )
            ).one()
            if parent.ir_sha256 != split.revision_sha256:
                raise ValueError("STALE_SPLIT")
        pin = stored.get("schema")
        if pin and pin["source"] == "registry":
            # The isolated database cannot resolve the source workspace's registry.
            options["schema"] = {"inline": pin["document"]}
        rev = s.execute(
            select(RevisionRow).where(RevisionRow.document_id == doc.id, RevisionRow.job_id == job.id)
        ).scalar_one()
        source_proj = projection(rev.ir)
        recorded: dict[str, RecordedProvider] = {}
        restrictions = {
            (denied["engine"], int(idx))
            for result in s.scalars(
                select(WorkItem.result).where(
                    WorkItem.job_id == job.id,
                    WorkItem.stage == "recognize",
                    WorkItem.status.in_(("succeeded", "partial")),
                )
            )
            for idx, route in (result or {}).get("routes", {}).items()
            for denied in route.get("rejected", [])
            if denied.get("reason") == "outside_input_scope"
        }
        for inv in s.execute(
            select(Invocation).where(
                Invocation.job_id == job.id,
                Invocation.state == "succeeded",
                Invocation.tool.in_(("ocr.recognize", "ocr.recognize_roi")),
            )
        ).scalars():
            if inv.result_artifact_id is None:
                continue
            result_meta, blob = ctx.store.read(repo, inv.result_artifact_id, include_hidden=True)
            if result_meta.job_id != job_id or result_meta.kind != "engine_result":
                raise ValueError("RASTER_RECEIPT_MISMATCH")
            d = json.loads(blob)
            input_meta = None
            if "raster" in d and len(inv.materialized or []) == 1:
                input_meta, _ = ctx.store.read(repo, inv.materialized[0], include_hidden=True)
            raster = verify_raster_receipt(repo, inv, d, input_meta)
            _, raw = ctx.store.read(repo, d["raw_artifact_id"], include_hidden=True)
            live = ctx.providers.get(inv.provider)
            if live is None:
                continue
            prov = recorded.setdefault(
                inv.provider, RecordedProvider(inv.provider, None, live.capabilities())
            )
            prov.bind_version(d["engine_version"], raster)
            res = EngineResult(
                d["engine_id"],
                d["engine_version"],
                [
                    RawObservation(
                        o["granularity"],
                        o["text"],
                        [(float(x), float(y)) for x, y in o["polygon"]] if o["polygon"] else None,
                        [(str(n), float(v), str(sc)) for n, v, sc in o["native_scores"]],
                        o["parent_index"],
                        tuple(o["cell_position"]) if o.get("cell_position") else None,
                    )
                    for o in d["observations"]
                ],
                raw,
                d["raw_media_type"],
                d["scope"],
                d["model"],
                d["backend"],
                d["lineage"],
                d["input_variant"],
                visual_regions=tuple(VisualRegion.model_validate(v) for v in d.get("visual_regions", [])),
            )
            roi = tuple(d["roi"]) if d.get("roi") else None
            if raster is not None:
                if raster in prov.exact and prov.exact[raster] != res:
                    raise ValueError("AMBIGUOUS_RASTER_RECORDING")
                prov.exact[raster] = res
            else:
                key = (int(d["page_index"]), roi, d.get("request_variant", "none"))
                if key in prov.recorded and prov.recorded[key] != res:
                    raise ValueError("AMBIGUOUS_LEGACY_RECORDING")
                prov.recorded[key] = res
    # an explicit throw-away DSN: never inherit OMNIOCR_DSN, which may point at a live database
    iso = build_context(workdir, dsn=f"sqlite:///{workdir / 'replay.db'}", profile=ctx.profile.name)
    # Replay the same registered capabilities and wave widths without sharing any live provider.
    iso.profile = iso.intake.profile = ctx.profile
    iso.registry = iso.intake.registry = ctx.registry
    # Engines considered but never selected still have capabilities. An empty recording lets
    # the planner rank them without issuing a live call if the route unexpectedly changes.
    for eid in options.get("engines", []):
        if eid not in recorded and eid in ctx.providers:
            recorded[eid] = RecordedProvider(eid, None, ctx.providers[eid].capabilities())
    for eid, page_idx in restrictions:
        if eid in recorded:
            recorded[eid].excluded_pages.add(page_idx)
    iso.breakers = BreakerBoard(time.monotonic, set(recorded))
    iso.providers.clear()
    replay_providers: dict[str, EngineProvider] = dict(recorded)
    iso.providers.update(replay_providers)
    ids = IdentityService(iso.db)
    boot = ids.bootstrap("replay")
    admin = ids.authenticate(boot.api_key)
    op = ids.create_principal(admin, "replayer", {"operator"})
    rscope = ids.authenticate(ids.create_api_key(admin, op))
    if stored.get("body_pins"):
        # The isolated registry has no workspace versions. Restore only the exact
        # published snapshots already bound to this run, including non-latest ones.
        snapshots = {p["id"]: p for p in stored["body_pins"] if p["source"] == "registry"}
        with iso.db.tenant_session(rscope) as s:
            for snapshot in snapshots.values():
                s.add(
                    SchemaVersion(
                        id=snapshot["id"],
                        tenant_id=rscope.tenant_id,
                        workspace_id=rscope.workspace_id,
                        name=snapshot["name"],
                        version=snapshot["version"],
                        status="published",
                        digest=snapshot["digest"],
                        document=snapshot["document"],
                        created_by=admin.principal_id,
                        origin={"kind": "isolated_replay"},
                    )
                )
    if split:
        # Seed the exact parent IR, never re-recognize it or contact an engine.
        with iso.db.tenant_session(rscope) as s:
            target = Repo(s, rscope)
            art = iso.store.put_bytes(target, source, kind="source", media_type=doc.media_type, visible=True)
            target.add(
                Document(
                    id=doc.id,
                    tenant_id=rscope.tenant_id,
                    workspace_id=rscope.workspace_id,
                    source_artifact_id=art.id,
                    filename=doc.filename,
                    media_type=doc.media_type,
                    sha256=doc.sha256,
                    page_count=doc.page_count,
                )
            )
            s.flush()
            target.add(
                RevisionRow(
                    id=new_id("rev"),
                    tenant_id=rscope.tenant_id,
                    workspace_id=rscope.workspace_id,
                    document_id=doc.id,
                    revision=parent.revision,
                    ir=parent.ir,
                    ir_sha256=parent.ir_sha256,
                )
            )
        res2 = iso.intake.reprocess(rscope, doc.id, f"replay:{job_id}", split=split)
    else:
        res2 = iso.intake.submit(rscope, doc.filename, io.BytesIO(source), f"replay:{job_id}", options)
    iso.runner().run_until_idle(max_steps=500)
    with iso.db.tenant_session(rscope) as s:
        rjob = s.execute(select(Job).where(Job.id == res2.job_id)).scalar_one()
        rrev = s.execute(select(RevisionRow).where(RevisionRow.job_id == rjob.id)).scalar_one_or_none()
        replay_proj = projection(rrev.ir) if rrev is not None else {}
        status = rjob.status
    iso.db.dispose()
    return ReplayResult(
        source_proj == replay_proj
        and rrev is not None
        and status == job.status
        and not any(p.unrecorded for p in recorded.values()),
        _sha(source_proj),
        _sha(replay_proj),
        sum(len(p.served) for p in recorded.values()),
        len(source_proj["atoms"]),
        [k for p in recorded.values() for k in p.unrecorded],
        status,
    )
