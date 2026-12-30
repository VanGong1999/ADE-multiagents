import os
import subprocess
import sys
from pathlib import Path

import pytest
from tools.local_ocr import private_dir

from omniocr.intake.sandbox import _env


@pytest.mark.parametrize("variant", ["fresh", "reused", "public", "symlink"])
def test_private_output_directory(tmp_path, variant):
    directory = tmp_path / "output"
    if variant == "symlink":
        directory.symlink_to(tmp_path)
    if variant in ("public", "reused"):
        directory.mkdir(mode=0o700)
    if variant == "public":
        directory.chmod(0o755)
    if variant in ("public", "symlink"):
        with pytest.raises(PermissionError):
            private_dir(directory)
    else:
        assert private_dir(directory).stat().st_mode & 0o777 == 0o700


def test_sandbox_tempfile_uses_private_workdir(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIOCR_PRIVATE_TMP", "1")
    env = _env(str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-I", "-c", "import tempfile;print(tempfile.gettempdir())"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=10,
    )
    assert Path(result.stdout.strip()) == tmp_path
    assert not (env.keys() & {"HOME", "DEEPSEEK_API_KEY", "OMNIOCR_DSN"})


def test_local_launcher_rejects_other_database(tmp_path):
    result = subprocess.run(
        [sys.executable, "tools/local_ocr.py", "workspace", "init"],
        env={**os.environ, "OMNIOCR_DSN": "sqlite:///never.db"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0 and "local database" in result.stderr


@pytest.mark.parametrize("enabled", [False, True])
def test_local_launcher_does_not_change_regular_ocr_environments(tmp_path, monkeypatch, enabled):
    import tempfile

    from omniocr.engines.base import EngineError, PageInput
    from omniocr.engines.tesseract import TesseractCliProvider

    if enabled:
        monkeypatch.setenv("OMNIOCR_PRIVATE_TMP", "1")
    else:
        monkeypatch.delenv("OMNIOCR_PRIVATE_TMP", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda _: "/private-tools/bin/tesseract")
    seen = []

    def capture(argv, **kw):
        assert argv[0] == "/private-tools/bin/tesseract"
        seen.append(kw["env"])
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(subprocess, "run", capture)
    page = PageInput(tmp_path / "input.png", 400, 500, 200, 0, "0" * 64, "chi_sim")
    with pytest.raises(EngineError):
        TesseractCliProvider().recognize(page, 5)
    extra = {"TMPDIR": str(tmp_path)} if enabled else {}
    assert seen == [{"OMP_THREAD_LIMIT": "1", "PATH": "/usr/bin:/bin", **extra}]
    assert _env(str(tmp_path)).get("TMPDIR") == extra.get("TMPDIR")
    assert "TMPDIR" not in _env()


def test_tesseract_uses_canonical_raster_path(tmp_path, monkeypatch):
    """On macOS Leptonica can fail on /tmp but successfully read /private/tmp."""
    from omniocr.engines.base import EngineError, PageInput
    from omniocr.engines.tesseract import TesseractCliProvider

    folder = tmp_path / "real"
    folder.mkdir()
    alias = tmp_path / "link"
    alias.symlink_to(folder, target_is_directory=True)
    image = alias / "ocr.png"
    image.touch()
    monkeypatch.setattr("shutil.which", lambda _: "/tools/tesseract")
    seen = []

    def capture(argv, **kw):
        seen.append(argv[1])
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(subprocess, "run", capture)
    with pytest.raises(EngineError):
        TesseractCliProvider().recognize(PageInput(image, 400, 500, 200, 0, "0" * 64, "chi_sim"), 5)
    assert seen == [str(folder.resolve() / "ocr.png")]
