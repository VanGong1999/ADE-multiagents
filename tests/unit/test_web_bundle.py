import shutil
import subprocess
import sys
from pathlib import Path


def test_workbench_freshness(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    script = web / "bundle.py"
    shutil.copyfile(Path(__file__).resolve().parents[2] / "web/bundle.py", script)
    evidence = "docs/audit/evidence/phase-99/sample.json"
    files = {
        "web/src/App.tsx": f'import sample from "../../{evidence}?raw"',
        evidence: "{}",
        "web/public/logo.svg": "<svg/>",
        "web/dist/index.html": '<script src="/app/assets/main.js"></script><link href="/app/assets/m.css">',
        "web/dist/assets/main.js": "import('./lazy.js')",
        "web/dist/assets/m.css": "body {}",
        "web/dist/assets/lazy.js": "export default 1",
        "web/package-lock.json": "{}",
    }

    def run(flag: str, success: bool) -> None:
        result = subprocess.run(
            [sys.executable, "-I", str(script), flag], capture_output=True, text=True, check=False
        )
        assert (result.returncode == 0) == success, result.stderr
        if not success and flag == "--check":
            assert "npm --prefix web run build" in result.stderr

    for name, value in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)
    run("--check", False)
    run("--record", True)
    run("--check", True)
    for name, value in files.items():
        path = tmp_path / name
        if name.endswith((".css", "lazy.js")):
            path.unlink()
        else:
            path.write_text(value + " ")
        run("--check", False)
        if name.endswith(".css"):
            run("--record", False)
        path.write_text(value)
    run("--check", True)
    (web / "dist/extra.js").touch()
    run("--check", False)


def test_runtime_notices_match_pinned_packages_and_dist(tmp_path: Path) -> None:
    import json

    web = tmp_path / "web"
    module = web / "node_modules" / "app-lib"
    module.mkdir(parents=True)
    script = web / "bundle.py"
    shutil.copyfile(Path(__file__).resolve().parents[2] / "web/bundle.py", script)
    lock = {
        "packages": {
            "": {},
            "node_modules/app-lib": {"version": "1.2.3"},
            "node_modules/dev-tools": {"version": "0.1", "dev": True},
        }
    }
    (web / "package-lock.json").write_text(json.dumps(lock))
    metadata = module / "package.json"
    metadata.write_text('{"name":"app-lib","version":"1.2.3"}')
    licence = module / "LICENSE"
    licence.write_text("Full licence text\nCopyright holder\n")
    assets = web / "dist/assets"
    assets.mkdir(parents=True)
    (assets / "main.js").write_text("export default 1")
    (assets / "main.css").write_text("body {}")
    (web / "dist/index.html").write_text(
        '<script src="/app/assets/main.js"></script><link href="/app/assets/main.css">'
    )

    def run(flag: str, success: bool) -> None:
        result = subprocess.run([sys.executable, "-I", str(script), flag], capture_output=True, check=False)
        assert (result.returncode == 0) == success, result.stderr

    run("--record", False)
    run("--notices", True)
    notice = web / "public/assets/THIRD_PARTY.txt"
    assert "app-lib 1.2.3" in notice.read_text() and licence.read_text() in notice.read_text()
    assert "dev-tools" not in notice.read_text()
    shutil.copyfile(notice, assets / notice.name)
    run("--record", True)
    run("--check", True)
    (assets / notice.name).write_text("short")
    run("--record", False)
    shutil.copyfile(notice, assets / notice.name)
    metadata.write_text('{"name":"app-lib","version":"1.2.4"}')
    run("--notices", False)
    run("--record", False)
