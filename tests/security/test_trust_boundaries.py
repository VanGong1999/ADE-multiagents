"""FR-35.1 trust boundaries: the API process never parses PDFs and never resolves provider credentials;
the parser only runs in the sandboxed worker subprocess."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from omniocr.config import REPO_ROOT
from omniocr.data_factory.synth import generate

pytestmark = pytest.mark.security

SRC = REPO_ROOT / "src" / "omniocr"
PARSERS = {"pypdfium2", "fitz", "pdfplumber", "pikepdf", "PIL"}


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_only_sandbox_worker_imports_pdf_parsers() -> None:
    offenders = {
        str(p.relative_to(SRC)): sorted(
            n for n in _imports(p) if n.split(".")[0] in {"pypdfium2", "fitz", "pikepdf"}
        )
        for p in SRC.rglob("*.py")
    }
    assert {k: v for k, v in offenders.items() if v} == {
        "intake/sandbox_worker.py": ["pypdfium2", "pypdfium2.raw"],
        "intake/zygote.py": ["pypdfium2"],
    }


def test_sandbox_side_modules_are_only_started_as_child_processes() -> None:
    """The worker and the fork server run as ``python -I -m`` children; nothing in the coordinator imports
    them, so their parser imports never load into a process holding secrets or database handles."""
    side = {"sandbox_worker", "zygote"}
    importers = set()
    for p in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            mods: set[str] = set()
            if isinstance(node, ast.Import):
                mods = {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                mods = {f"{node.module or ''}.{a.name}" for a in node.names} | {node.module or ""}
            if any(m.split(".")[-1] in side for m in mods):
                importers.add(str(p.relative_to(SRC)))
    assert importers == {"intake/zygote.py"}


def test_raster_decoders_only_in_sandbox_paths() -> None:
    """PIL (untrusted raster decode) is confined to code that runs inside the sandbox subprocess (the
    worker and the CV decode module); the API and the coordinator never import it or the CV package."""
    pil = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if any(n.split(".")[0] == "PIL" for n in _imports(p))
    }
    assert pil == {"cv/decode.py", "intake/sandbox_worker.py"}
    for p in [*(SRC / "api").glob("*.py"), *(SRC / "pipeline").glob("*.py")]:
        assert not any(
            n.startswith("omniocr.cv") or n.split(".")[0] in {"PIL", "cv2"} for n in _imports(p)
        ), p


def test_grounding_depends_only_on_domain() -> None:
    for p in (SRC / "grounding").glob("*.py"):
        own = {n for n in _imports(p) if n.startswith("omniocr")}
        assert all(n.startswith(("omniocr.domain", "omniocr.grounding")) for n in own), (p, own)
        assert not {n.split(".")[0] for n in _imports(p)} & {
            "cv2",
            "PIL",
            "sqlalchemy",
            "fastapi",
            "httpx",
        }, p


def test_api_modules_do_not_import_credentials_or_shell() -> None:
    for p in (SRC / "api").glob("*.py"):
        names = _imports(p)
        assert not {"omniocr.egress.secrets", "omniocr.egress.gateway", "subprocess"} & names, p


def test_api_process_never_parses_or_resolves_secrets(tmp_path: Path) -> None:
    """A real upload through the API in a fresh interpreter: no PDF parser module is ever loaded and no
    credential is ever resolved in that process; the inspect stage runs the parser in a subprocess."""
    doc = generate(7)
    (tmp_path / "in.pdf").write_bytes(doc.pdf)
    (tmp_path / "gt.json").write_text(json.dumps(doc.ground_truth, ensure_ascii=False), encoding="utf-8")
    script = textwrap.dedent(
        f"""
        import io, json, sys
        from omniocr.egress import secrets
        def _boom(self):
            raise SystemExit("credential resolved in API process")
        secrets.SecretRef.resolve = _boom
        from fastapi.testclient import TestClient
        from omniocr.api.app import create_app
        from omniocr.app_context import build_context
        from omniocr.identity.service import IdentityService
        ctx = build_context(__import__("pathlib").Path({str(tmp_path / "var")!r}))
        ids = IdentityService(ctx.db)
        boot = ids.bootstrap("t")
        admin = ids.authenticate(boot.api_key)
        op = ids.create_principal(admin, "op", {{"operator"}})
        key = ids.create_api_key(admin, op)
        pdf = open({str(tmp_path / "in.pdf")!r}, "rb").read()
        sha = __import__("hashlib").sha256(pdf).hexdigest()
        (ctx.fixture_dir / f"{{sha}}.json").write_text(open({str(tmp_path / "gt.json")!r}).read())
        with TestClient(create_app(ctx)) as c:
            r = c.post("/api/v1/jobs", headers={{"Authorization": "Bearer " + key}},
                       files={{"file": ("a.pdf", pdf, "application/pdf")}})
            assert r.status_code == 202, r.text
            ctx.runner().run_until_idle()
            job = c.get(r.json()["status_url"], headers={{"Authorization": "Bearer " + key}}).json()
        loaded = sorted(m for m in sys.modules if m.split(".")[0] in {sorted(PARSERS)!r})
        print(json.dumps({{"status": job["status"], "loaded": loaded}}))
        """
    )
    out = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=180, check=False
    )
    assert out.returncode == 0, out.stderr[-2000:]
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert res["status"] in {"succeeded", "partial"}
    assert res["loaded"] == [], res["loaded"]


def test_parser_blocks_unused_pillow_math_modules():
    """Check ordinary imports under the actual worker audit hook without executing image math."""
    probe = """
from omniocr.intake.sandbox_worker import main
main([])
from PIL import Image, ImageOps, ImageCms
for name in ("PIL.ImageMath", "PIL._imagingmath"):
    try:
        __import__(name)
    except PermissionError as exc:
        assert "ImageMath denied" in str(exc)
    else:
        raise AssertionError(name)
"""
    subprocess.run([sys.executable, "-I", "-c", probe], check=True, timeout=15, capture_output=True)
