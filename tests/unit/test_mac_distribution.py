import io
import subprocess
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from tools.check_preview_package import MAC_FILES, mac_archive

from omniocr.cli.main import _open_mac_workbench


def make_source(tmp_path: Path, extra: str = "") -> Path:
    source = tmp_path / "demo.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        for name in (*MAC_FILES, "tools/workbench.py", *([extra] if extra else [])):
            member = tarfile.TarInfo("demo/" + name)
            data = name.encode()
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return source


def test_single_extraction_preserves_commands_and_excludes_local_files(tmp_path: Path) -> None:
    archive = tmp_path / "app.zip"
    (tmp_path / "local.key").write_text("private")
    mac_archive(make_source(tmp_path), archive)
    with zipfile.ZipFile(archive) as bundle:
        assert len(bundle.namelist()) == len(MAC_FILES) + 1
        for name in MAC_FILES:
            entry = bundle.getinfo(f"demo/{name}")
            assert bundle.read(entry) == name.encode()
            assert bool((entry.external_attr >> 16) & 0o111) == name.endswith(".command")


@pytest.mark.parametrize("extra", ["../escape", "/absolute", "TOOLS/workbench.py"])
def test_mac_archive_rejects_unsafe_or_colliding_names(tmp_path: Path, extra: str) -> None:
    with pytest.raises(ValueError, match="archive member"):
        mac_archive(make_source(tmp_path, extra), tmp_path / "app.zip")


def test_mac_open_only_passes_the_loopback_url(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("open", 5)) as run:
        _open_mac_workbench(54321)
    run.assert_called_once_with(
        ["/usr/bin/open", "http://127.0.0.1:54321/app/"], check=True, timeout=5, env={"PATH": "/usr/bin:/bin"}
    )
    assert "workbench" in capsys.readouterr().err


def test_mac_model_import_uses_local_python_and_does_not_replace_alias(tmp_path, monkeypatch):
    import json
    import os
    import shutil
    import sys

    if not shutil.which("zsh"):
        pytest.skip("requires zsh")
    root = tmp_path / "Mac 应用"
    env = root / "var/launcher/env"
    env.parent.mkdir(parents=True)
    env.symlink_to(sys.prefix, target_is_directory=True)
    script = root / "导入OCR模型.command"
    shutil.copy2(Path(__file__).resolve().parents[2] / script.name, script)
    monkeypatch.setenv("OMNIOCR_MAC_HOME", str(tmp_path / "独立 目录"))
    workspace = Path(os.environ["OMNIOCR_MAC_HOME"]) / "workbench"
    workspace.mkdir(parents=True)
    config = tmp_path / "我的 模型.json"
    row = dict(alias="paddle", name="Paddle", model="test/paddle", port=19010)
    config.write_text(json.dumps({"models": [row]}))

    def call():
        return subprocess.run([script, config.name], cwd=tmp_path, capture_output=True, text=True)

    assert call().returncode != 0
    (workspace / "cli").mkdir()
    (workspace / "cli/api_key").write_text("dummy-login")
    result = call()
    assert result.returncode == 0 and "dummy-login" not in result.stdout + result.stderr
    target = workspace / "ocr-models.json"
    original = target.read_bytes()
    assert json.loads(original)["models"][0]["alias"] == "paddle"
    config.write_text(json.dumps({"models": [dict(row, port=19012)]}))
    assert call().returncode != 0 and target.read_bytes() == original


def test_mac_folder_choice_resolves_before_launcher_changes_directory(tmp_path):
    import shutil

    if not shutil.which("zsh"):
        pytest.skip("requires zsh")
    root = tmp_path / "应用 目录"
    root.mkdir()
    start = root / "启动工作台.command"
    start.write_text('#!/bin/zsh -f\nprint -rl -- "$@"\n')
    start.chmod(0o700)
    script = root / "选择本地模型.command"
    shutil.copy2(Path(__file__).resolve().parents[2] / script.name, script)
    models = tmp_path / "外置 模型 [1]"
    models.mkdir()

    def call(arg):
        return subprocess.run([script, arg], cwd=tmp_path, capture_output=True, text=True, timeout=10)

    result = call(models.name)
    assert result.returncode == 0 and result.stdout.splitlines() == ["--select-paddle", str(models.resolve())]
    assert call("--default").stdout.splitlines() == ["--reset-paddle"]
    assert call("missing").returncode == 2
    script = root / "下载本地模型.command"
    shutil.copy2(Path(__file__).resolve().parents[2] / script.name, script)
    assert call(models.name).stdout.splitlines() == ["--install-paddle", str(models.resolve())]
    assert call("missing").returncode == 2
