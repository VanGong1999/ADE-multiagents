"""NFR-01 malicious inputs through the normal intake/pipeline path.

Archives, SVG, HTML and executables are refused by extension + signature before storage (no zip slip
surface); filenames are sanitised; workers are argv-only (see test_sandbox_limits / test_trust_boundaries).
This file covers what those do not: decompression-bomb images are refused from the header before any
pixel is decoded, and active PDF content (JavaScript actions, embedded files) is recorded but never run,
extracted, exported or returned."""

from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.cv.decode import DecodeError, decode_frames
from omniocr.intake.sandbox import SandboxError, run_worker
from omniocr.intake.validate import MediaRejected, validate_media
from omniocr.storage.models import Job

pytestmark = pytest.mark.security

CANARY = b"ATTACHMENT-CANARY-7f3c9e"


def _png_bomb(w: int, h: int) -> bytes:
    """A 1-bit PNG whose header declares w x h; the zero rows compress to almost nothing."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = b"\x00" * (1 + (w + 7) // 8)
    comp = zlib.compressobj(9)
    body = b"".join(comp.compress(row) for _ in range(h)) + comp.flush()
    ihdr = struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def _active_pdf() -> bytes:
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R /OpenAction 5 0 R"
        b" /Names << /JavaScript 6 0 R /EmbeddedFiles 8 0 R >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R"
        b" /Resources << /Font << /F1 7 0 R >> >> >>",
        None,
        b"<< /S /JavaScript /JS (app.alert\\('x'\\); this.exportDataObject\\({cName: 'secret.txt'}\\);) >>",
        b"<< /Names [(boot) 5 0 R] >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Names [(secret.txt) 9 0 R] >>",
        b"<< /Type /Filespec /F (secret.txt) /EF << /F 10 0 R >> >>",
        None,
    ]
    content = b"BT /F1 24 Tf 20 100 Td (Invoice 42) Tj ET"
    streams = {4: (b"", content), 10: (b"/Type /EmbeddedFile ", CANARY)}
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        if body is None:
            extra, data = streams[i]
            body = (
                b"<< "
                + extra
                + b"/Length "
                + str(len(data)).encode()
                + b" >>\nstream\n"
                + data
                + b"\nendstream"
            )
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


@pytest.mark.parametrize("w,h", [(20_000, 20_000), (11_000, 10_000)])
def test_decompression_bomb_is_refused_from_the_header(w: int, h: int) -> None:
    bomb = _png_bomb(w, h)
    assert len(bomb) < 200_000
    with pytest.raises(DecodeError) as exc:
        decode_frames(bomb)
    assert exc.value.code == "PIXEL_LIMIT"


def test_bomb_upload_fails_the_job_with_an_explicit_code(tmp_path: Path) -> None:
    app = _make_app(build_context(tmp_path / "var", profile="mock"))
    res = app.ctx.intake.submit(app.a.scope, "scan.png", io.BytesIO(_png_bomb(20_000, 20_000)), "bomb", {})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "failed"
        assert job.error_code == "IMAGE_TOO_LARGE"


def test_sandbox_inspect_reports_the_bomb_without_decoding(tmp_path: Path) -> None:
    path = tmp_path / "bomb.png"
    path.write_bytes(_png_bomb(20_000, 20_000))
    with pytest.raises(SandboxError) as exc:
        run_worker(["inspect", str(path), "image/png"])
    assert exc.value.code == "IMAGE_TOO_LARGE"


@pytest.mark.parametrize(
    "name,head",
    [
        ("evil.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>"),
        ("page.html", b"<html><script>alert(1)</script>"),
        ("bundle.zip", b"PK\x03\x04../../etc/passwd"),
        ("scan.png", b"<svg onload=alert(1)>"),
    ],
)
def test_markup_and_archives_are_refused_before_storage(name: str, head: bytes) -> None:
    with pytest.raises(MediaRejected):
        validate_media(name, head)


def test_active_pdf_content_is_recorded_never_run_or_extracted(tmp_path: Path) -> None:
    pdf = _active_pdf()
    src = tmp_path / "active.pdf"
    src.write_bytes(pdf)
    info = run_worker(["inspect", str(src), "application/pdf"])
    active = info["active_content"]
    assert active["javascript_actions"] >= 1 and active["attachments"] == 1
    assert {"/JavaScript", "/EmbeddedFile", "/OpenAction"} <= set(active["markers"])

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    res = app.ctx.intake.submit(
        app.a.scope, "active.pdf", io.BytesIO(pdf), "active", {"engines": ["FIXTURE"]}
    )
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "succeeded", job.error_code
    assert _result(app, res.job_id, "inspect")["active_content"]["attachments"] == 1
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        r = c.get(f"/api/v1/jobs/{res.job_id}/result", headers={"Authorization": f"Bearer {app.a.api_key}"})
    assert r.status_code == 200 and "Invoice 42" in r.text
    assert CANARY.decode() not in r.text
    holders = [p for p in (tmp_path / "var").rglob("*") if p.is_file() and CANARY in p.read_bytes()]
    # only the preserved original holds the attachment bytes
    assert len(holders) == 1 and holders[0].read_bytes() == pdf
