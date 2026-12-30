"""FR-37.2/37.4/37.5 through the normal runner: every stage assembles its actual inputs under a budget,
records a recomputable wire digest, checkpoints its working set and resumes only through current
authorization."""

from __future__ import annotations

import hashlib
import json
import time

import pytest
from sqlalchemy import select

from omniocr.agent_runtime.assembly import Budget
from omniocr.agent_runtime.context import ContextRef
from omniocr.agent_runtime.specs import STAGE_SEQUENCE
from omniocr.domain.states import NodeStatus
from omniocr.observability.replay import trace_replay
from omniocr.observability.trace import build_trace
from omniocr.pipeline.runner import Runner, StageFailure, StageOutput
from omniocr.storage.models import Artifact, ContextManifestRow, Invocation, Job, WorkItem, utcnow

pytestmark = pytest.mark.integration


def _drain(app, job_id: str, runner: Runner | None = None) -> Job:  # type: ignore[no-untyped-def]
    runner = runner or app.ctx.runner()
    for _ in range(200):
        runner.run_until_idle()
        with app.ctx.db.tenant_session(app.a.scope) as s:
            job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
            s.expunge(job)
        if job.status not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not settle")


def _manifests(app, job_id: str) -> list[ContextManifestRow]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = list(
            s.execute(
                select(ContextManifestRow)
                .where(ContextManifestRow.job_id == job_id)
                .order_by(ContextManifestRow.created_at)
            ).scalars()
        )
        s.expunge_all()
        return rows


def _items(app, job_id: str, node: str) -> list[WorkItem]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = list(
            s.execute(
                select(WorkItem)
                .where(WorkItem.job_id == job_id, WorkItem.node_id == node)
                .order_by(WorkItem.attempt)
            ).scalars()
        )
        s.expunge_all()
        return rows


def test_every_stage_records_an_assembled_manifest_with_recomputable_wire(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "asm")
    job = _drain(app, res.job_id)
    assert job.status in ("succeeded", "review_required"), job.error_code
    rows = _manifests(app, res.job_id)
    assert {r.node_id for r in rows} >= set(STAGE_SEQUENCE)
    for r in rows:
        m = r.manifest
        asm = m["assembly"]
        assert asm["outcome"] == "ok"
        wire = json.dumps(asm["wire"], ensure_ascii=False, sort_keys=True).encode()
        assert hashlib.sha256(wire).hexdigest() == asm["wire_digest"]
        assert sorted(asm["materialized"]) == sorted(e["id"] for e in asm["wire"]["evidence"])
        # Deterministic stages carry locators, digests and sizes only, never document text.
        assert all(e["data"] == "" for e in asm["wire"]["evidence"])
        located = {e["locator"].split("@")[0] for e in asm["wire"]["evidence"]}
        assert {f"{x['kind']}:{x['ref_id']}" for x in m["materialized"]} <= located
        assert m["checkpoint"]["digest"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        done = s.execute(
            select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.status == "succeeded")
        ).scalars()
        by_node = {w.node_id: w.payload for w in done}
    for node in STAGE_SEQUENCE:
        if node not in by_node:
            continue
        digests = by_node[node].get("wire_digests") or []
        assert digests, node
        node_wires = {r.manifest["assembly"]["wire_digest"] for r in rows if r.node_id == node}
        assert set(digests) <= node_wires
    trace = trace_replay(app.ctx, app.a.scope, res.job_id)
    assert trace["wires_checked"] == len(rows) and trace["wire_mismatch"] == []
    assert trace["unavailable"] == []


def test_required_unit_over_budget_fails_before_downstream_output(app, synth, monkeypatch) -> None:
    def tiny(self: Runner, lease):  # type: ignore[no-untyped-def]
        if lease.stage == "recognize":
            return Budget(window_tokens=64, max_images=8, max_image_bytes=64, max_request_bytes=4096)
        return Budget(
            window_tokens=1 << 30, max_images=1 << 10, max_image_bytes=1 << 34, max_request_bytes=1 << 34
        )

    monkeypatch.setattr(Runner, "_stage_budget", tiny)
    res = app.submit(synth, "tiny")
    job = _drain(app, res.job_id)
    assert job.status == "failed"
    assert job.error_code == "CONTEXT_REQUIRED_UNIT_TOO_LARGE"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.execute(select(Invocation).where(Invocation.job_id == res.job_id)).scalars().all() == []
    assert len(_items(app, res.job_id, "recognize")) == 1  # deterministic, so never retried
    assert [w.status for w in _items(app, res.job_id, "reconcile")] in ([], ["skipped"], ["pending"])


def test_aggregate_over_budget_is_reported_as_exhausted(app, synth, monkeypatch) -> None:
    def per_unit_fits(self: Runner, lease):  # type: ignore[no-untyped-def]
        if lease.stage == "recognize":
            # Each rendered page fits alone; both pages together do not.
            return Budget(
                window_tokens=1 << 30, max_images=1, max_image_bytes=1 << 34, max_request_bytes=1 << 34
            )
        return Budget(
            window_tokens=1 << 30, max_images=1 << 10, max_image_bytes=1 << 34, max_request_bytes=1 << 34
        )

    monkeypatch.setattr(Runner, "_stage_budget", per_unit_fits)
    res = app.submit(synth, "agg")
    job = _drain(app, res.job_id)
    assert job.status == "failed"
    assert job.error_code == "CONTEXT_BUDGET_EXHAUSTED"


def _fail_ground_once(monkeypatch, after=None) -> list[int]:  # type: ignore[no-untyped-def]
    seen: list[int] = []
    orig = Runner.stage_ground

    def flaky(self: Runner, lease):  # type: ignore[no-untyped-def]
        seen.append(lease.attempt)
        if lease.attempt == 1:
            self._draft(lease)  # the first attempt checkpoints its working set, then fails transiently
            if after is not None:
                after(self, lease)
            raise StageFailure("TRANSIENT_TEST", "injected")
        return orig(self, lease)

    monkeypatch.setattr(Runner, "stage_ground", flaky)
    return seen


def test_retry_rehydrates_the_previous_checkpoint(app, synth, monkeypatch) -> None:
    seen = _fail_ground_once(monkeypatch)
    res = app.submit(synth, "resume")
    job = _drain(app, res.job_id)
    assert seen == [1, 2]
    assert job.status in ("succeeded", "review_required"), job.error_code
    ground = [r for r in _manifests(app, res.job_id) if r.node_id == "ground"]
    first = [r for r in ground if r.manifest["attempt_id"] == 1]
    second = [r for r in ground if r.manifest["attempt_id"] == 2]
    assert first and second
    resume = second[0].manifest["resume"]
    assert resume["from_manifest_id"] == first[-1].id
    assert resume["checkpoint_digest"] == first[-1].manifest["checkpoint"]["digest"]
    assert resume["restored"] and resume["missing"] == []
    with app.ctx.db.tenant_session(app.a.scope) as s:
        operator = build_trace(s, s.get(Job, res.job_id), "operator")
    view = next(m for m in operator["context_manifests"] if m["manifest_id"] == second[0].id)
    assert view["context"]["resume"] == {
        "from_attempt": 1,
        "restored": len(resume["restored"]),
        "missing": 0,
        "not_rehydratable": len(resume["not_rehydratable"]),
    }
    assert "checkpoint_digest" not in view["context"]["resume"]


def test_retry_stops_when_checkpointed_evidence_was_tombstoned(app, synth, monkeypatch) -> None:
    def tombstone_draft(self: Runner, lease):  # type: ignore[no-untyped-def]
        rec = self._prev(lease, "reconcile")
        with self.d.db.tenant_session(lease.scope) as s:
            art = s.execute(select(Artifact).where(Artifact.id == rec["draft_ir_artifact_id"])).scalar_one()
            art.tombstoned_at = utcnow()

    seen = _fail_ground_once(monkeypatch, after=tombstone_draft)
    res = app.submit(synth, "gone")
    job = _drain(app, res.job_id)
    assert seen == [1]  # the handler never runs on lost evidence
    assert job.status == "failed"
    assert job.error_code == "EVIDENCE_NO_LONGER_ACCESSIBLE"
    assert [w.attempt for w in _items(app, res.job_id, "ground")] == [1, 2]


def test_retry_refuses_a_changed_upstream_handoff(app, synth, monkeypatch) -> None:
    def mutate_render(self, lease):  # type: ignore[no-untyped-def]
        with self.d.db.tenant_session(lease.scope) as s:
            item = s.execute(
                select(WorkItem).where(WorkItem.job_id == lease.job_id, WorkItem.node_id == "render")
            ).scalar_one()
            result = json.loads(json.dumps(item.result))
            result["pages"][0]["checkpoint"] = "reused"
            item.result = result

    seen = _fail_ground_once(monkeypatch, after=mutate_render)
    result = app.submit(synth, "changed-port")
    job = _drain(app, result.job_id)
    assert seen == [1]
    assert job.status == "failed" and job.error_code == "EVIDENCE_NO_LONGER_ACCESSIBLE"


def test_consumed_artifacts_and_handoffs_are_in_the_stage_receipt(app, synth, monkeypatch) -> None:
    """Sidecars and upstream status influence output just as the IR does: none may escape the receipt."""
    reads: dict[str, set[str]] = {}
    ports: dict[str, set[str]] = {}
    original_read, original_prev = Runner._read_artifact, Runner._prev

    def read(self, lease, artifact_id):  # type: ignore[no-untyped-def]
        result = original_read(self, lease, artifact_id)
        reads.setdefault(lease.node_id, set()).add(artifact_id)
        return result

    def prev(self, lease, node_id):  # type: ignore[no-untyped-def]
        result = original_prev(self, lease, node_id)
        ports.setdefault(lease.node_id, set()).add(f"{lease.job_id}:{node_id}")
        return result

    monkeypatch.setattr(Runner, "_read_artifact", read)
    monkeypatch.setattr(Runner, "_prev", prev)
    result = app.submit(synth, "complete-inputs")
    assert _drain(app, result.job_id).status == "succeeded"
    latest = {r.node_id: r.manifest for r in _manifests(app, result.job_id)}
    for node in reads.keys() | ports.keys():
        observed = {r["ref_id"] for r in latest[node]["materialized"]}
        assert reads.get(node, set()) | ports.get(node, set()) <= observed, node


def test_multiple_input_batches_share_one_stage_budget(app, synth, monkeypatch) -> None:
    """Two mandatory inputs fit separately but their combined bytes must refuse the stage."""

    def ground(self, lease):  # type: ignore[no-untyped-def]
        for key in ("first", "second"):
            ref = ContextRef("draft_ir", key)
            self._manifest(lease, [ref], [(ref, b"x" * 600)])
        return StageOutput(
            NodeStatus.SUCCEEDED,
            {
                "grounding": {"atoms": 0, "localized": 0, "unlocalized": 0, "clipped": 0},
                "violations": [],
                "coverage": {},
            },
        )

    default_budget = Runner._stage_budget

    def budget(self, lease):  # type: ignore[no-untyped-def]
        if lease.stage == "ground":
            return Budget(window_tokens=1100, max_request_bytes=10000)
        return default_budget(self, lease)

    monkeypatch.setattr(Runner, "stage_ground", ground)
    monkeypatch.setattr(Runner, "_stage_budget", budget)
    result = app.submit(synth, "shared-input-budget")
    job = _drain(app, result.job_id)
    assert job.status == "failed"
    assert job.error_code == "CONTEXT_BUDGET_EXHAUSTED"
    assert "grounding" not in (_items(app, result.job_id, "ground")[0].result or {})


def test_artifact_outside_agent_context_fails_with_a_durable_denial(app, synth, monkeypatch) -> None:
    """A valid tenant artifact ID still grants no access to a stage without that context kind."""

    def ground(self, lease):  # type: ignore[no-untyped-def]
        render = self._prev(lease, "render")
        self._read_artifact(lease, render["pages"][0]["artifact_id"])
        raise AssertionError("grounder must not consume rendered pixels")

    monkeypatch.setattr(Runner, "stage_ground", ground)
    result = app.submit(synth, "context-denial")
    job = _drain(app, result.job_id)
    assert job.status == "failed"
    assert job.error_code == "CONTEXT_ACCESS_DENIED"
    assert len(_items(app, result.job_id, "ground")) == 1


def test_recognition_streams_one_verified_page_at_a_time(app, synth, monkeypatch):
    paths = []
    original_copy = app.ctx.store.copy_verified
    engine = app.ctx.providers["FIXTURE"]
    recognize = engine.recognize

    def copy(repo, artifact_id, target, **kwargs):
        art = original_copy(repo, artifact_id, target, **kwargs)
        if art.kind == "render":
            assert not any(path.exists() for path in paths)
            paths.append(target)
        return art

    def check(page, timeout):
        assert page.image_path == paths[-1]
        return recognize(page, timeout)

    monkeypatch.setattr(app.ctx.store, "copy_verified", copy)
    monkeypatch.setattr(engine, "recognize", check)
    result = app.submit(synth, "streamed-inputs")
    assert _drain(app, result.job_id).status == "succeeded"
    assert len(paths) == 2 and not any(path.exists() for path in paths)
    latest = {r.node_id: r.manifest for r in _manifests(app, result.job_id)}
    renders = [r for r in latest["recognize"]["materialized"] if r["kind"] == "render"]
    assert len(renders) == 2 and all(r["sha256"] and r["size"] > 0 for r in renders)


def test_render_tamper_fails_before_send(app, synth, monkeypatch):
    original = app.ctx.store.copy_verified

    def tamper(repo, artifact_id, target, **kwargs):
        art = original(repo, artifact_id, target, **kwargs)
        if art.kind == "render":
            target.write_bytes(b"changed after copy")
        return art

    monkeypatch.setattr(app.ctx.store, "copy_verified", tamper)
    result = app.submit(synth, "swapped-input")
    job = _drain(app, result.job_id)
    assert job.status == "failed" and job.error_code == "EVIDENCE_DIGEST_MISMATCH"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert not s.scalars(select(Invocation).where(Invocation.job_id == job.id)).all()
