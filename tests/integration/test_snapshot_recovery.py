"""Offline operator recovery, real reviewer continuity and deletion fences."""

import hashlib
import io
import json
import threading
import zipfile
from datetime import timedelta

import openpyxl
import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.cli.main import main
from omniocr.data_factory.synth import draw_text, generate
from omniocr.intake import lifecycle as lc
from omniocr.pipeline.queue import now
from omniocr.storage import snapshot
from omniocr.storage.models import Document, Job

pytestmark = pytest.mark.integration


def _approve(client, job, key, item):
    api = Api(client, job.document_id)
    info = api.item(key, item)
    receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
    assert receipt["cny_check"]["status"] == "match"
    response = api.decide(
        key, item, info.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
    )
    assert response.status_code == 201, response.text
    return response.json()["status"]


def test_restore_batch_during_second_review(tmp_path, capsys):
    source, archive, target = [tmp_path / name for name in ("source", "archive", "target")]
    ctx = build_context(source, profile="cpu")
    app = _make_app(ctx)
    ledger = lc.DeletionLedger(lc.ledger_path(source))

    def cli(*args):
        code = main(["lifecycle", *map(str, args)])
        data = json.loads(capsys.readouterr().out)
        assert code == 0, data
        return data

    jobs, originals, ids = [], [], []
    try:
        admin = _principal(app, "retention", {"admin"})[1]
        first, second = [_principal(app, f"reader-{i}", {"reviewer"})[1] for i in range(2)]
        for i in range(4):
            stream = io.BytesIO()
            pdf = Canvas(stream, pagesize=(728, 480), invariant=1)
            draw_text(pdf, 38, 406, "采购结算  /  异地存档", 20)
            draw_text(pdf, 38, 310, f"合同编号：RK-2044-130{i}", 16)
            draw_text(
                pdf,
                38,
                235,
                "合同总价（含税）：人民币36,710.50元，人民币大写：叁万陆仟柒佰壹拾元伍角整。",
                16,
            )
            draw_text(pdf, 38, 148, "签署日期：2044年3月17日", 16)
            pdf.save()
            originals.append(stream.getvalue())
            stream.seek(0)
            job = ctx.intake.submit(
                app.a.scope,
                f"archive-{i}.pdf",
                stream,
                f"recovery-{i}",
                options=dict(
                    engines=["E09"],
                    mode="balanced",
                    native_text="auto",
                    languages="chi_sim",
                    dpi=200,
                    repair="off",
                    schema=dict(template="purchase_contract"),
                ),
                batch_key="archive-2044-review",
            )
            jobs.append(job)
            with ctx.db.tenant_session(app.a.scope) as s:
                ids.append(s.get(Document, job.document_id).source_artifact_id)
        ctx.runner().run_until_idle()
        item = _item(app, jobs[0].job_id, "field:amount")
        with TestClient(create_app(ctx), headers=_h(app.a.api_key)) as c:
            assert _approve(c, jobs[0], first, item) == "awaiting_second_review"
            (source / "operator-secret").write_text("private")
            (source / "artifacts" / "loose").write_text("unreferenced")
            saved = cli("backup", "--var", source, "--out", archive)
            assert {f.name for f in archive.iterdir()} == {"manifest.json", "omniocr.db", "artifacts"}
            assert not (archive / "artifacts" / "loose").exists()
            args = ["--snapshot", archive, "--sha256", saved["manifest_sha256"]]
            assert cli("verify-backup", *args)["blobs"] == saved["blobs"] > 4
            for i in (2, 3):
                url = f"/api/v1/documents/{jobs[i].document_id}"
                assert c.delete(url, headers=_h(admin)).status_code == 202
                if i == 2:
                    assert len(lc.purge_due(ctx.db, ctx.store, ledger, grace=timedelta(0))) == 1
            assert len(ledger.entries()) == 3
        report = cli("restore", *args, "--ledger", ledger.path, "--var", target)
        assert report["outcomes"] == {"tombstoned": 2, "purged": 1}
        assert report["blobs"] < saved["blobs"]
    finally:
        ctx.db.dispose()
    restored = build_context(target, profile="cpu")
    try:
        with TestClient(create_app(restored), headers=_h(app.a.api_key)) as c:
            assert c.get("/api/v1/health/ready").status_code == 200
            for i, job in enumerate(jobs):
                source_file = c.get(f"/api/v1/artifacts/{ids[i]}")
                result = c.get(f"/api/v1/jobs/{job.job_id}/result?view=extracted")
                sha = hashlib.sha256(originals[i]).hexdigest()
                assert (target / "artifacts" / app.a.scope.tenant_id / sha[:2] / sha).exists() == (i != 2)
                if i < 2:
                    assert source_file.content == originals[i]
                    assert (
                        next(f for f in result.json()["fields"] if f["name"] == "amount")["normalized"]
                        == "36710.50"
                    )
                else:
                    assert source_file.status_code == result.status_code == 404
                    status = c.get(
                        f"/api/v1/documents/{job.document_id}/deletion-report", headers=_h(admin)
                    ).json()
                    assert status["status"] == ("purged" if i == 2 else "tombstoned")
                    assert bool(status["backup_expires_at"]) == (i == 2)
            assert _approve(c, jobs[0], second, item) == "resolved"
            response = c.post(
                "/api/v1/exports/batch",
                json=dict(job_ids=[j.job_id for j in jobs[:2]], format="json", workbook_locale="zh-CN"),
            )
            assert response.status_code == 200
            with zipfile.ZipFile(io.BytesIO(response.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                assert sum(r[2] == "amount" and r[3] == "当前引用" for r in book["证据定位"].values) == 2
    finally:
        restored.db.dispose()


def _intent(app, job):
    return dict(
        kind="tombstone",
        tenant_id=app.a.scope.tenant_id,
        workspace_id=app.a.scope.workspace_id,
        tombstone_id=job.document_id,
        at=now().isoformat(),
    )


def test_gate_stops_claims_reads_and_cli_until_replay(app, monkeypatch, capsys):
    ctx = app.ctx
    job = app.submit(generate(98017), "restore-fence")
    url = f"/api/v1/jobs/{job.job_id}"
    ledger = lc.DeletionLedger(lc.ledger_path(ctx.var_dir))
    event = _intent(app, job)
    ledger.append(event)
    stopped = threading.Event()
    original = lc.RecoveryGate.blocked

    def observe(gate):
        outcome = original(gate)
        if outcome and threading.current_thread().name.startswith("omniocr-worker-"):
            stopped.set()
        return outcome

    monkeypatch.setattr(lc.RecoveryGate, "blocked", observe)
    with TestClient(create_app(ctx, start_workers=True), headers=_h(app.a.api_key)) as c:
        assert stopped.wait(5)
        assert c.get("/api/v1/health").status_code == 200
        assert c.get("/api/v1/health/ready").status_code == 503
        assert c.get(url).json()["code"] == "RESTORE_LEDGER_PENDING"
        assert main(["parse", "missing.pdf", "--profile", "mock", "--var", str(ctx.var_dir)]) == 6
        assert json.loads(capsys.readouterr().out)["error"] == "RESTORE_LEDGER_PENDING"
        with ctx.db.tenant_session(app.a.scope) as s:
            assert s.get(Job, job.job_id).status == "queued"
        assert lc.apply_ledger(ctx.db, ctx.store, ledger)["outcomes"] == {"tombstoned": 1}
        assert c.get("/api/v1/health/ready").status_code == 200
        assert c.get(url).status_code == 404
        with ctx.db.tenant_session(app.a.scope) as s:
            assert s.get(Job, job.job_id).status == "cancelled"
        other = lc.DeletionLedger(ctx.var_dir / "different")
        other.append(dict(event, tombstone_id="doc_other"))
        other.path.replace(ledger.path)
        assert c.get(url).json()["code"] == "LEDGER_DIVERGED"
        assert c.get("/api/v1/health/ready").json()["code"] == "LEDGER_DIVERGED"


def test_no_publication_on_bad_inputs(app, tmp_path, capsys):
    ctx = app.ctx
    arc = tmp_path / "archive"
    dest = tmp_path / "restored"
    ledger = lc.DeletionLedger(lc.ledger_path(ctx.var_dir))
    job = app.submit(generate(98024), "recovery-refusals")
    with pytest.raises(lc.LifecycleError, match="SNAPSHOT_ACTIVE_JOBS"):
        snapshot.backup(ctx.var_dir, arc)
    assert not arc.exists()
    ctx.runner().run_until_idle()
    ledger.append(_intent(app, job))
    with pytest.raises(lc.LifecycleError, match="SNAPSHOT_LEDGER_NOT_CURRENT"):
        snapshot.backup(ctx.var_dir, arc)
    lc.apply_ledger(ctx.db, ctx.store, ledger)
    digest = snapshot.backup(ctx.var_dir, arc)["manifest_sha256"]
    args = ["lifecycle", "restore", "--snapshot", str(arc), "--var", str(dest)]

    def refused(code, path=ledger.path, pin=digest):
        assert main([*args, "--sha256", pin, "--ledger", str(path)]) == 6
        assert json.loads(capsys.readouterr().out) == {"error": code}
        assert not dest.exists()
        assert not list(tmp_path.glob(".omniocr-snapshot-*"))

    refused("SNAPSHOT_MANIFEST_MISMATCH", pin="0" * 64)
    refused("RESTORE_EXTERNAL_LEDGER_REQUIRED", arc / "ledger")
    refused("SNAPSHOT_MISSING_OR_UNSAFE_FILE", tmp_path / "missing")
    bad = tmp_path / "damaged"
    bad.touch()
    refused("LEDGER_TRUNCATED", bad)
    bad.write_bytes(b"\xff")
    refused("LEDGER_UNREADABLE", bad)
    bad.write_text("[]\n")
    refused("LEDGER_TAMPERED", bad)
    bad.write_text("")
    lc.DeletionLedger(bad).append(dict(_intent(app, job), kind="unknown"))
    refused("LEDGER_UNSUPPORTED", bad)
    db = arc / "omniocr.db"
    original = db.read_bytes()
    db.write_bytes(original + b"!")
    refused("SNAPSHOT_DATABASE_DAMAGED")
    db.write_bytes(original)
    blob = next((arc / "artifacts").glob("*/*/*"))
    blob.chmod(0o600)
    blob.write_bytes(b"x" * blob.stat().st_size)
    refused("SNAPSHOT_ARTIFACT_DAMAGED")
    blob.unlink()
    blob.symlink_to(ctx.var_dir / blob.relative_to(arc))
    refused("SNAPSHOT_MISSING_OR_UNSAFE_FILE")
    dest.mkdir()
    keep = dest / "unrelated"
    keep.write_bytes(b"keep")
    with pytest.raises(lc.LifecycleError, match="SNAPSHOT_TARGET_EXISTS"):
        snapshot.restore(arc, dest, digest, ledger.path)
    assert keep.read_bytes() == b"keep"


def test_hold_refuses_restore_before_publication(app, tmp_path):
    ctx = app.ctx
    job = app.submit(generate(98028), "recovery-hold")
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        s.get(Document, job.document_id).legal_hold = True
    archive = tmp_path / "backup"
    dest = tmp_path / "restored"
    pin = snapshot.backup(ctx.var_dir, archive)["manifest_sha256"]
    newer = lc.DeletionLedger(tmp_path / "latest")
    newer.append(_intent(app, job))
    with pytest.raises(lc.LifecycleError, match="RESTORE_HOLD_CONFLICT"):
        snapshot.restore(archive, dest, pin, newer.path)
    assert not dest.exists()
    assert snapshot.verify_backup(archive, pin)["status"] == "verified"
