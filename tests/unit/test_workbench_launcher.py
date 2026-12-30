import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from tools import workbench


def test_offline_cache_requires_matching_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "checkout with spaces"
    env = root / "cache/env"
    (env / "bin").mkdir(parents=True)
    (root / "web").mkdir()
    script = root / "web/bundle.py"
    shutil.copyfile(workbench.WEB / "bundle.py", script)
    monkeypatch.setattr(workbench, "ROOT", root)
    monkeypatch.setattr(workbench, "ENV", env)
    monkeypatch.setattr(workbench, "CACHE", env.parent)
    monkeypatch.setattr(workbench, "WEB", root / "web")
    monkeypatch.setattr(workbench, "INPUTS", ("src",))
    monkeypatch.setenv("PATH", "")
    for name in ("uv.lock", "pyproject.toml"):
        (root / name).touch()
    with pytest.raises(SystemExit, match="Python"):
        workbench.prepare(True)
    (env / "bin/python").touch()
    binding, _ = workbench.source_binding()
    binding.parent.mkdir(parents=True)
    workbench.bind_source()
    (env / ".ready").write_text(workbench.fingerprint(root, ("uv.lock", "pyproject.toml")))
    source = root / "web/src/example.tsx"
    source.parent.mkdir(parents=True)
    source.write_text('import raw from "../../docs/audit/evidence/sample.json?raw";')
    data = root / "docs/audit/evidence/sample.json"
    data.parent.mkdir(parents=True)
    data.write_text("[]")
    with pytest.raises(SystemExit, match="前端"):
        workbench.prepare(True)
    bundle = env.parent / "ui" / workbench.ui_version()
    bundle.mkdir(parents=True)
    (bundle / "index.html").touch()
    with pytest.raises(SystemExit, match="前端"):
        workbench.prepare(True)
    dist = root / "web/dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<script src="/app/assets/main.js"></script><link href="/app/assets/main.css">'
    )
    (assets / "main.js").write_text("import('./lazy.js')")
    (assets / "lazy.js").write_text("export default 1")
    (assets / "main.css").write_text("body {}")
    subprocess.run([sys.executable, "-I", str(script), "--record"], check=True)
    # The known local build repairs even an incomplete cache without uv or npm.
    assert workbench.prepare(True) == bundle
    lazy = bundle / "assets/lazy.js"
    assert lazy.read_text() == "export default 1"
    lazy.unlink()
    assert workbench.prepare(True) == bundle and lazy.is_file()
    lazy.write_text("modified")
    assert workbench.prepare(True) == bundle and lazy.read_text() == "export default 1"
    shutil.rmtree(dist)
    assert workbench.prepare(True) == bundle
    lazy.unlink()
    with pytest.raises(SystemExit, match="前端"):
        workbench.prepare(True)
    lazy.write_text("export default 1")
    data.write_text("[1]")
    with pytest.raises(SystemExit, match="前端"):
        workbench.prepare(True)
    data.write_text("[]")
    source.write_text("export const updated = true;")
    with pytest.raises(SystemExit, match="前端"):
        workbench.prepare(True)
    (root / "uv.lock").write_text("new")
    with pytest.raises(SystemExit, match="Python"):
        workbench.prepare(True)


def test_launcher_follows_moved_folder_without_using_previous_source(tmp_path, monkeypatch):
    root = tmp_path / "解压 路径"
    env = root / "var/launcher/env"
    site = env / "lib/python3.12/site-packages"
    site.mkdir(parents=True)
    (root / "src/omniocr").mkdir(parents=True)
    (root / "src/omniocr/__init__.py").write_text("here = 'moved'")
    monkeypatch.setattr(workbench, "ROOT", root)
    monkeypatch.setattr(workbench, "ENV", env)
    workbench.bind_source()
    moved = root.rename(tmp_path / "第二个 位置")
    (root / "src/omniocr").mkdir(parents=True)
    (root / "src/omniocr/__init__.py").write_text("here = 'old'")
    relocated = moved / site.relative_to(root)
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            "import sys,site;site.addsitedir(sys.argv[1]);import omniocr;assert omniocr.here=='moved'",
            relocated,
        ],
        check=True,
    )
    assert not any(str(tmp_path) in p.read_text() for p in relocated.glob("*.pth"))


def test_old_launcher_only_reuses_the_matching_checkout_offline(tmp_path, monkeypatch):
    env = tmp_path / "var/launcher/env"
    monkeypatch.setattr(workbench, "ROOT", tmp_path)
    monkeypatch.setattr(workbench, "ENV", env)
    monkeypatch.setattr(workbench, "prepare_ui", lambda offline: tmp_path)
    (env / "bin").mkdir(parents=True)
    (env / "bin/python").touch()
    (env / ".ready").write_text(workbench.fingerprint(tmp_path, ("uv.lock", "pyproject.toml")))
    source, _ = workbench.source_binding()
    source.parent.mkdir(parents=True)
    legacy = source.parent / "_omniocr.pth"
    legacy.write_text(str(tmp_path / "src"))
    assert workbench.prepare(True) == tmp_path
    legacy.write_text(str(tmp_path / "old/src"))
    with pytest.raises(SystemExit, match="Python"):
        workbench.prepare(True)
    with pytest.raises(SystemExit, match="editable"):
        workbench.bind_source()


def test_only_active_local_ocr_token_reaches_server(tmp_path):
    import json

    tokens = {
        "OMNIOCR_OCR_LOCAL": "fixture",
        "OMNIOCR_OCR_OFF": "other",
        "OMNIOCR_OCR_UNUSED": "other",
        "OMNIOCR_CUSTOM_ENGINES": "unexpected",
    }
    assert workbench.server_tokens(tmp_path, tokens) == {}
    file = tmp_path / "ocr-models.json"
    file.write_text(
        json.dumps(
            {
                "models": [
                    {"token_env": "OMNIOCR_OCR_LOCAL"},
                    {"token_env": "OMNIOCR_OCR_OFF", "enabled": False},
                    {"token_env": "OMNIOCR_CUSTOM_ENGINES"},
                ]
            }
        )
    )
    assert workbench.server_tokens(tmp_path, tokens) == {"OMNIOCR_OCR_LOCAL": "fixture"}
    for invalid in ("broken", "[]", '{"models":null}', '{"models":[null]}'):
        file.write_text(invalid)
        assert workbench.server_tokens(tmp_path, tokens) == {}


@pytest.mark.parametrize("data", [b"BAD", b'""', b'"relative"', b'"/bad\\u0000name"', b"{}", b" " * 16385])
def test_damaged_model_location_never_falls_back(tmp_path, data):
    pref = tmp_path / "paddle-location.json"
    pref.write_bytes(data)
    with pytest.raises(SystemExit, match="重新选择"):
        workbench.saved_paddle(pref)


def test_existing_model_choice_is_verified_before_saving_and_before_reuse(tmp_path, monkeypatch):
    import os

    home = tmp_path / "数据 目录"
    models = tmp_path / "外置 模型"
    models.mkdir()
    pref = home / "paddle-location.json"
    monkeypatch.setenv("OMNIOCR_MAC_HOME", str(home))
    monkeypatch.delenv("OMNIOCR_PADDLE_DIR", raising=False)
    monkeypatch.setattr(workbench, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(workbench, "prepare", lambda offline: tmp_path / "ui")
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)

    def launch(python, args, env):
        assert env["OMNIOCR_PADDLE_DIR"] == str(models)
        assert workbench.saved_paddle(pref) == models
        raise SystemExit(0)

    monkeypatch.setattr(os, "execve", launch)
    monkeypatch.setattr(os, "umask", lambda _: 0o077)
    # Run against a throwaway environment, as the launcher strips all OMNIOCR variables.
    monkeypatch.setattr(os, "environ", dict(os.environ))
    for extra in [["--select-paddle", str(models)], [], ["--offline"]]:
        os.environ["OMNIOCR_MAC_HOME"] = str(home)
        os.environ.pop("OMNIOCR_PADDLE_DIR", None)
        monkeypatch.setattr(
            sys, "argv", ["workbench", "--mac-launcher", "--workspace", str(home / "work"), *extra]
        )
        commands.clear()
        with pytest.raises(SystemExit) as result:
            workbench.main()
        result.value.__traceback__ = None
        assert result.value.code == 0
        assert commands[0][-3:] == ["omniocr.cli.models", models, "--check"]
        assert commands[1][4:6] == ["workspace", "init"]
    assert pref.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("failure", ["download", "offline", "symlink", "init"])
def test_failed_install_preserves_location(tmp_path, monkeypatch, failure):
    import os

    parent = tmp_path / "SSD"
    parent.mkdir()
    target = parent / "ppocrv5-mobile"
    if failure == "symlink":
        target.symlink_to(tmp_path)
    pref = tmp_path / "paddle-location.json"
    workbench.remember_paddle(pref, tmp_path)
    monkeypatch.setattr(os, "environ", {"OMNIOCR_MAC_HOME": str(tmp_path)})
    monkeypatch.setattr(os, "umask", lambda _: 0o077)
    monkeypatch.setattr(workbench, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(workbench, "prepare", lambda offline: tmp_path / "ui")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if len(calls) == 2:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, int(failure == "download"))

    monkeypatch.setattr(subprocess, "run", run)
    args = [
        "workbench",
        "--mac-launcher",
        "--workspace",
        str(tmp_path / "work"),
        "--install-paddle",
        str(parent),
    ]
    if failure == "offline":
        args.append("--offline")
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(subprocess.CalledProcessError if failure == "init" else SystemExit):
        workbench.main()
    assert workbench.saved_paddle(pref) == tmp_path
    assert len(calls) == {"download": 1, "init": 2}.get(failure, 0)
    if calls:
        assert calls[0][-2:] == ["omniocr.cli.models", target]


@pytest.mark.parametrize("failure", ["wrong_value", "partial", "other_engine", "unexpected_source", "mock"])
def test_offline_sample_requires_actual_matching_ocr(tmp_path, monkeypatch, failure):
    import hashlib
    import json

    folders = []

    def simulate(command, **kwargs):
        folders.append(kwargs["cwd"])
        assert command[command.index("--native-text") + 1] == "off"
        assert command[command.index("--engine") + 1] == "E04"
        assert Path(command[command.index("--var") + 1]).parent == folders[0]
        assert 0 < kwargs["timeout"] <= 120
        source = folders[0] / "sample.pdf"
        output = folders[0] / "result"
        output.mkdir()
        doc = {
            "source_sha256": "wrong"
            if failure == "unexpected_source"
            else hashlib.sha256(source.read_bytes()).hexdigest(),
            "text": "ABC-123456 12890.501" if failure == "wrong_value" else "ABC-123456 12890.50",
            "candidates": [{"engine_id": "PDF_TEXT" if failure == "other_engine" else "E04"}],
        }
        (output / "result.json").write_text(json.dumps({"document": doc}))
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                {
                    "scope": "mock" if failure == "mock" else "offline_real",
                    "status": "partial" if failure == "partial" else "succeeded",
                }
            ),
        )

    monkeypatch.setattr(subprocess, "run", simulate)
    with pytest.raises(SystemExit, match="试读未通过"):
        workbench.check_sample()
    assert len(folders) == 1 and not folders[0].exists()


def test_offline_check_only_uses_pinned_installation_without_workspace(tmp_path, monkeypatch):
    import os

    models = tmp_path / "models/ppocrv5-mobile"
    models.mkdir(parents=True)
    work = tmp_path / "workbench"
    environment = tmp_path / "fake-runtime"
    monkeypatch.setattr(workbench, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(workbench, "ENV", environment)
    monkeypatch.setattr(sys, "prefix", str(environment))
    monkeypatch.setattr(
        sys, "argv", ["workbench", "--mac-launcher", "--check-offline", "--workspace", str(work)]
    )
    monkeypatch.setattr(os, "umask", lambda _: 0o077)
    monkeypatch.setattr(os, "environ", {"OMNIOCR_MAC_HOME": str(tmp_path), "OMNIOCR_OCR_TEST": "test"})
    calls = []

    def verify(command, **kwargs):
        assert command[-3:] == ["omniocr.cli.models", models, "--check"]
        calls.append("verified")
        return subprocess.CompletedProcess(command, 0)

    def check():
        assert "OMNIOCR_OCR_TEST" not in os.environ
        assert os.environ["OMNIOCR_PADDLE_DIR"] == str(models)
        calls.append("sample")

    monkeypatch.setattr(workbench, "prepare", lambda offline: calls.append(offline) or tmp_path)
    monkeypatch.setattr(workbench, "check_sample", check)
    monkeypatch.setattr(subprocess, "run", verify)
    monkeypatch.setattr(os, "execve", lambda *args: pytest.fail("server started"))
    workbench.main()
    assert calls == [True, "verified", "sample"]
    assert not work.exists() and not (tmp_path / "paddle-location.json").exists()
