"""Verify original and PDF derivative remain separate throughout upload, rendering and export."""

import hashlib
import zipfile

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_review_handoff import _h

from omniocr.api.app import create_app
from omniocr.data_factory.synth import SynthDoc, generate
from omniocr.intake import office
from omniocr.intake.validate import MediaRejected, validate_media
from omniocr.storage.models import Document
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def package(tmp_path, extra=None):
    path = tmp_path / "contract.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "[Content_Types].xml",
            '<Types><Override PartName="/word/document.xml" '
            f'ContentType="{office.OFFICE[".docx"]}.main+xml"/></Types>',
        )
        z.writestr("_rels/.rels", "<Relationships/>")
        z.writestr("word/document.xml", "<document/>")
        if extra:
            z.writestr(*extra)
    return path


@pytest.mark.parametrize(
    "extra",
    [
        ("word/vbaProject.bin", "ignored"),
        ("word/embeddings/thing", "ignored"),
        ("../outside", "ignored"),
        (
            "word/_rels/document.xml.rels",
            '<Relationships><Relationship TargetMode="External" Type="image"/></Relationships>',
        ),
        ("word/foo.xml", "<!DOCTYPE a><a/>"),
    ],
)
def test_package_rejects_active_or_ambiguous_input(tmp_path, extra):
    with pytest.raises(ValueError):
        office.check_package(package(tmp_path, extra), ".docx")


def test_type_mismatch_and_disabled_converter(tmp_path, monkeypatch):
    path = package(tmp_path)
    office.check_package(path, ".docx")
    with pytest.raises(ValueError):
        office.check_package(path, ".xlsx")
    monkeypatch.delenv("OMNIOCR_SOFFICE", raising=False)
    with pytest.raises(MediaRejected, match="not enabled"):
        validate_media(path.name, path.read_bytes()[:32])
    monkeypatch.setattr(office, "executable", lambda: path)
    with pytest.raises(MediaRejected, match="unencrypted"):
        validate_media(path.name, b"%PDF-")
    assert validate_media("REPORT.DOCX", path.read_bytes()[:32]) == office.OFFICE[".docx"]


def test_office_revision_uses_pinned_pdf_without_overwriting_upload(app, tmp_path, monkeypatch):
    path = package(tmp_path)
    raw = path.read_bytes()
    pdf = generate(36, pages=1)
    app.register(SynthDoc(raw, pdf.ground_truth))
    monkeypatch.setattr(office, "executable", lambda: path)
    conversions = []

    def convert(source, media, *_):
        assert source.read_bytes() == raw and media == office.OFFICE[".docx"]
        conversions.append(1)
        return pdf.pdf

    monkeypatch.setattr(office, "convert", convert)
    headers = _h(app.a.api_key)
    with TestClient(create_app(app.ctx)) as client:
        assert client.get("/api/v1/engines", headers=headers).json()["office_conversion"]
        result = client.post("/api/v1/jobs", headers=headers, files={"file": (path.name, raw)})
        assert result.status_code == 202
        app.ctx.runner().run_until_idle()
        job = result.json()
        data = client.get(f"/api/v1/jobs/{job['job_id']}/result", headers=headers).json()
        assert data["document"]["source_sha256"] == hashlib.sha256(raw).hexdigest()
        assert data["office_pdf"]["sha256"] == hashlib.sha256(pdf.pdf).hexdigest()
        assert "artifact_id" not in data["office_pdf"]
        assert data["document"]["pages"][0]["render_artifact_id"]
        monkeypatch.setattr(office, "executable", lambda: None)
        export = client.post(
            f"/api/v1/documents/{job['document_id']}/exports",
            headers=headers,
            json={"format": "searchable_pdf"},
        )
        assert export.status_code == 201 and conversions == [1]
        with app.ctx.db.tenant_session(app.a.scope) as session:
            repo = Repo(session, app.a.scope)
            doc = repo.get(Document, job["document_id"])
            assert app.ctx.store.read(repo, doc.source_artifact_id)[1] == raw


@pytest.mark.parametrize("waiting", [False, True])
def test_cancelled_office_work_skips_preflight_or_leaves_queue(tmp_path, monkeypatch, waiting):
    from unittest.mock import Mock

    path = package(tmp_path)
    monkeypatch.setattr(office, "executable", lambda: path)
    check = Mock()
    slot = Mock()
    slot.acquire.return_value = False
    monkeypatch.setattr(office, "run_worker", check)
    monkeypatch.setattr(office, "_SLOT", slot)
    with pytest.raises(office.SandboxError, match="OFFICE_CANCELLED"):
        office.convert(
            path,
            office.OFFICE[".docx"],
            office.SandboxLimits(),
            512,
            lambda: not waiting or slot.acquire.called,
        )
    assert check.call_count == slot.acquire.call_count == int(waiting)
    slot.release.assert_not_called()


@pytest.mark.parametrize(
    ("output", "rss", "error"),
    [
        (b"%PDF-test", 1, None),
        (b"bad", 1, "OFFICE_CONVERSION_FAILED"),
        (b"%PDF-" + bytes(64), 1, "OFFICE_OUTPUT_LIMIT"),
        (b"%PDF-test", 2 << 30, "OFFICE_MEMORY_LIMIT"),
    ],
)
def test_conversion_bounds_and_private_copy(tmp_path, monkeypatch, output, rss, error):
    from unittest.mock import MagicMock, Mock

    import psutil

    path = package(tmp_path)
    original = path.read_bytes()
    monkeypatch.setattr(office, "executable", lambda: tmp_path / "test.app/Contents/MacOS/soffice")
    monkeypatch.setattr(office, "run_worker", Mock())
    process = MagicMock()
    process.__enter__.return_value = process
    process.poll.side_effect = [None, None] if error and error.endswith("LIMIT") else [None, 0, 0]
    process.wait.return_value = 0
    monitor = Mock()
    monitor.memory_info.return_value.rss = rss
    monkeypatch.setattr(psutil, "Process", lambda pid: monitor)
    roots = []

    def launch(command, *, cwd, env, **kwargs):
        roots.append(cwd)
        assert command[0] == "/usr/bin/sandbox-exec"
        assert env["HOME"] == str(cwd)
        assert (cwd / "input.docx").read_bytes() == original
        (cwd / "input.docx").write_bytes(b"changed")
        (cwd / "input.pdf").write_bytes(output)
        return process

    monkeypatch.setattr(office.subprocess, "Popen", launch)
    args = (path, office.OFFICE[".docx"], office.SandboxLimits(), 64, lambda: False)
    if error:
        with pytest.raises(office.SandboxError, match=error):
            office.convert(*args)
    else:
        assert office.convert(*args) == output
    assert process.kill.called == bool(error and error.endswith("LIMIT"))
    assert path.read_bytes() == original and not roots[0].exists()
