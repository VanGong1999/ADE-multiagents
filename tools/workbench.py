"""Start the local CPU workbench from a source checkout on macOS or Linux."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "var/launcher"
ENV = CACHE / "env"
WEB = ROOT / "web"
INPUTS = (
    "bundle.py",
    "package.json",
    "package-lock.json",
    "index.html",
    "src",
    "public",
    "e2e",
    "vite.config.ts",
    "playwright.config.ts",
    "tsconfig.json",
    "tsconfig.node.json",
)


def fingerprint(root: Path, names: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for name in names:
        item = root / name
        for path in sorted(item.rglob("*")) if item.is_dir() else [item]:
            if path.is_file() and path.name != ".DS_Store":
                digest.update(str(path.relative_to(root)).encode() + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def executable(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"请先安装 {name}. Missing {name}.")
    return str(Path(path).absolute())


def ui_version() -> str:
    evidence = set()
    for source in (WEB / "src").rglob("*.ts*"):
        evidence.update(re.findall(r"docs/audit/evidence/[a-zA-Z0-9_./-]+\.json", source.read_text()))
    return fingerprint(WEB, INPUTS) + fingerprint(ROOT, tuple(sorted(evidence)))


def valid_ui(directory: Path) -> bool:
    """Use the same source and asset checks as a packaged build, without installing Hatch."""
    if directory.is_symlink() or not (directory / "bundle.json").is_file():
        return False
    return (
        subprocess.run(
            [sys.executable, "-I", WEB / "bundle.py", "--check", directory],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def prepare_ui(offline: bool) -> Path:
    bundle = CACHE / "ui" / ui_version()
    if valid_ui(bundle):
        return bundle
    built = WEB / "dist"
    local = valid_ui(built)
    if not local and offline:
        raise SystemExit("前端缺失、损坏或已过期。Run once without --offline to rebuild the UI.")
    bundle.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, prefix=".build-", ignore_cleanup_errors=True) as directory:
        scratch = Path(directory) / "web"
        staged = scratch / "dist"
        if local:
            print("复用已校验的本机构建 · Reusing verified web/dist", flush=True)
            shutil.copytree(built, staged, symlinks=True)
        else:
            scratch.mkdir()
            (Path(directory) / "docs").symlink_to(ROOT / "docs", target_is_directory=True)
            for name in INPUTS:
                source = WEB / name
                if source.is_dir():
                    shutil.copytree(source, Path(scratch) / name)
                else:
                    shutil.copyfile(source, Path(scratch) / name)
            subprocess.run(
                [executable("npm"), "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=scratch, check=True
            )
            subprocess.run([executable("npm"), "run", "build"], cwd=scratch, check=True)
        if not valid_ui(staged):
            raise SystemExit("前端构建校验失败。UI assets do not match this checkout.")
        # Retain the previous cache until a replacement passes verification.
        previous = Path(directory) / "previous"
        if bundle.exists() or bundle.is_symlink():
            bundle.rename(previous)
        try:
            staged.rename(bundle)
        except OSError:
            if previous.exists() or previous.is_symlink():
                previous.rename(bundle)
            raise
    return bundle


def source_binding() -> tuple[Path, str]:
    site = ENV / "lib/python3.12/site-packages"
    return site / "omniocr-launcher.pth", os.path.relpath(ROOT / "src", site) + "\n"


def bind_source() -> None:
    """Keep the launcher's private dependency environment independent of the extraction path."""
    path, content = source_binding()
    if (path.parent / "_omniocr.pth").exists():
        raise SystemExit("仍存在旧版源码路径。Unexpected editable installation in launcher environment.")
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        stream.write(content)
    Path(stream.name).replace(path)


def prepare(offline: bool) -> Path:
    print("[1/4] Python 3.12 · CPU", flush=True)
    version = fingerprint(ROOT, ("uv.lock", "pyproject.toml"))
    marker = ENV / ".ready"
    binding, expected = source_binding()
    legacy = binding.parent / "_omniocr.pth"
    ready = marker.is_file() and marker.read_text() == version and (ENV / "bin/python").is_file()
    portable = binding.is_file() and binding.read_text() == expected and not legacy.exists()
    # Keep an existing offline checkout usable until its next online preparation.
    previous = offline and legacy.is_file() and legacy.read_text().strip() == str(ROOT / "src")
    if not ready or not (portable or previous):
        if offline:
            raise SystemExit("Python 环境缺失或已过期。Run once without --offline.")
        marker.unlink(missing_ok=True)
        os.environ["UV_PROJECT_ENVIRONMENT"] = str(ENV)
        subprocess.run(
            [
                executable("uv"),
                "sync",
                "--python",
                "3.12",
                "--frozen",
                "--no-dev",
                "--extra",
                "paddle",
                "--no-install-project",
            ],
            cwd=ROOT,
            check=True,
        )
        bind_source()
        marker.write_text(version)
    print("[2/4] 工作台界面 · Web UI", flush=True)
    return prepare_ui(offline)


def server_tokens(work: Path, supplied: dict[str, str]) -> dict[str, str]:
    """Pass only referenced OCR credentials to serve, never to dependency setup."""
    config = work / "ocr-models.json"
    if not supplied or config.is_symlink() or not config.is_file():
        return {}
    try:
        with config.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            return {}
        rows = json.loads(data)["models"]
        if not isinstance(rows, list):
            return {}
        return {
            name: supplied[name]
            for row in rows
            if isinstance(row, dict)
            and row.get("enabled", True) is True
            and isinstance(name := row.get("token_env"), str)
            and re.fullmatch(r"OMNIOCR_OCR_[A-Z0-9_]{1,48}", name)
            and name in supplied
        }
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        # The CLI validates the complete registration when loading the workspace.
        return {}


def saved_paddle(file: Path) -> Path | None:
    """A broken choice must not silently start an installation elsewhere."""
    if not os.path.lexists(file):
        return None
    if not file.is_symlink() and file.is_file() and file.stat().st_size <= 16384:
        try:
            value = json.loads(file.read_bytes())
            if isinstance(value, str) and value.startswith("/") and "\x00" not in value:
                return Path(value)
        except (ValueError, RecursionError):
            pass
    raise SystemExit("模型位置记录损坏。请用「选择本地模型.command」重新选择或恢复默认。")


def remember_paddle(file: Path, models: Path) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=file.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(str(models), stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            temp.replace(file)
        finally:
            temp.unlink(missing_ok=True)


def check_sample() -> None:
    """Exercise the same local CLI and E04 subprocess as a user, with a private throwaway workspace."""
    from reportlab.pdfgen.canvas import Canvas

    import omniocr
    from omniocr.exports.service import verify_zip

    if Path(omniocr.__file__).resolve() != ROOT / "src/omniocr/__init__.py":
        raise SystemExit("源码来自其他位置。请在当前目录重新准备运行环境。")
    with tempfile.TemporaryDirectory(prefix="omniocr-check-") as folder:
        temp = Path(folder)
        source = temp / "sample.pdf"
        pdf = Canvas(str(source), pagesize=(360, 160), invariant=1)
        pdf.setFont("Helvetica", 20)
        pdf.drawString(26, 98, "Contract No: ABC-123456")
        pdf.drawString(26, 45, "Total: 12890.50")
        pdf.save()
        output = temp / "result"
        run = subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "omniocr.cli.main",
                "parse",
                source,
                "--profile",
                "cpu",
                "--engine",
                "E04",
                "--native-text",
                "off",
                "--repair",
                "off",
                "--var",
                temp / "workspace",
                "--out",
                output,
                "--timeout",
                "90",
            ],
            cwd=temp,
            timeout=120,
            capture_output=True,
            check=True,
        )
        report = json.loads(run.stdout)
        doc = json.loads((output / "result.json").read_bytes())["document"]
        if (
            report["status"] != "succeeded"
            or report["scope"] != "offline_real"
            or doc["source_sha256"] != hashlib.sha256(source.read_bytes()).hexdigest()
            or {candidate["engine_id"] for candidate in doc["candidates"]} != {"E04"}
            or "ABC-123456" not in doc["text"].split()
            or "12890.50" not in doc["text"].split()
        ):
            raise SystemExit("试读未通过。请核对 PP-OCRv5 Mobile 模型和本机运行环境。")
        verify_zip((output / "export.zip").read_bytes())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline", action="store_true", help="require existing dependencies, UI and weights"
    )
    parser.add_argument("--mac-launcher", action="store_true", help=argparse.SUPPRESS)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--paddle", type=Path, help="PP-OCRv5 Mobile directory for this session")
    choice.add_argument("--install-paddle", type=Path, help=argparse.SUPPRESS)
    choice.add_argument("--select-paddle", type=Path, help=argparse.SUPPRESS)
    choice.add_argument("--check-offline", action="store_true", help=argparse.SUPPRESS)
    choice.add_argument("--reset-paddle", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--workspace", type=Path, default=ROOT / "var/workbench")
    parser.add_argument("--open-browser", action="store_true", help="open the local workbench on macOS")
    args = parser.parse_args()
    if args.check_offline:
        if not args.mac_launcher or Path(sys.prefix).resolve() != ENV.resolve():
            parser.error("请使用当前程序文件夹内的「检查离线环境.command」。")
        args.offline = True
    os.umask(0o077)
    preference = None
    if args.mac_launcher:
        if not os.getenv("OMNIOCR_MAC_HOME"):
            parser.error("请从「启动工作台.command」运行。")
        home = Path(os.environ["OMNIOCR_MAC_HOME"]).expanduser().resolve()
        preference = home / "paddle-location.json"
    if args.reset_paddle or args.select_paddle or args.install_paddle:
        if not preference:
            parser.error("请使用「下载本地模型.command」或「选择本地模型.command」。")
        if args.reset_paddle:
            preference.unlink(missing_ok=True)
            print("已清除模型位置记录。模型和工作区均保留。请双击「启动工作台.command」使用默认位置。")
            return
    override = args.paddle or os.getenv("OMNIOCR_PADDLE_DIR")
    selected = args.select_paddle
    if args.install_paddle:
        parent = args.install_paddle.expanduser().resolve()
        if args.offline or not parent.is_dir():
            parser.error("下载模型需要联网并选择已有文件夹。请确认外置盘已连接。")
        override = parent / "ppocrv5-mobile"
        if override.is_symlink() or (override.exists() and not override.is_dir()):
            parser.error("目标 ppocrv5-mobile 必须是普通目录。请另选位置。")
    elif not selected and preference and not override:
        selected = saved_paddle(preference)
    base = preference.parent if preference else ROOT / "var"
    models = Path(selected or override or base / "models/ppocrv5-mobile").expanduser().resolve()
    if selected and not models.is_dir():
        parser.error("已选模型目录不可用。请连接外置盘，或使用「选择本地模型.command」重新选择或恢复默认。")
    work = args.workspace.expanduser().resolve()
    for path in (models, work):
        if path.parts[1:2] == ("Volumes",) and len(path.parts) >= 3 and not Path(*path.parts[:3]).is_dir():
            parser.error("请先挂载外置磁盘。External volume unavailable.")
    tokens = {k: v for k, v in os.environ.items() if k.startswith("OMNIOCR_OCR_")}
    for key in tuple(os.environ):
        if key.startswith("OMNIOCR_") or key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"):
            del os.environ[key]
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / "startup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.environ["OMNIOCR_WEB_DIST"] = str(prepare(args.offline))
        os.environ["OMNIOCR_PADDLE_DIR"] = str(models)
        print("[3/4] 校验识别模型 · PP-OCRv5 Mobile", flush=True)
        python = str(ENV / "bin/python")
        if args.install_paddle:
            print(f"Hugging Face · 下载或续传至 {models}", flush=True)
            download = subprocess.run([python, "-I", "-m", "omniocr.cli.models", models], check=False)
            if download.returncode:
                parser.error("模型安装失败，未更改位置。检查网络和磁盘后，重新选择同一父目录可续传。")
        elif selected or args.check_offline:
            print(f"仅校验本地文件 · {models}", flush=True)
            check = subprocess.run([python, "-I", "-m", "omniocr.cli.models", models, "--check"], check=False)
            if check.returncode:
                parser.error("模型校验失败，未更改位置。请用「选择本地模型.command」选择完整目录或恢复默认。")
        elif args.offline:
            if not models.is_dir():
                parser.error("本地模型目录缺失。Model directory unavailable offline.")
            subprocess.run(
                [
                    ENV / "bin/python",
                    "-I",
                    "-c",
                    "import sys; from pathlib import Path; "
                    "from omniocr.engines.paddle_mobile import PaddleMobile; "
                    "PaddleMobile(Path(sys.argv[1]))",
                    models,
                ],
                check=True,
            )
        else:
            subprocess.run([python, "-I", "-m", "omniocr.cli.models", models], check=True)
        if args.check_offline:
            print("[4/4] 合成 PDF · 关闭文字层 · 本机识别编号和金额并验证 ZIP", flush=True)
            try:
                check_sample()
            except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                parser.error(f"离线检查失败（{type(exc).__name__}）。请检查可用空间、依赖和模型后重试。")
            print("离线检查通过 · ABC-123456 · 12890.50 · ZIP 已验证。可双击「启动工作台.command」。")
            return
        print("[4/4] 打开 workbench 地址，用 key_file 中的内容登录。Ctrl+C to stop.", flush=True)
        work.mkdir(parents=True, exist_ok=True)
        guard = (work / ".launcher.lock").open("a")
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("此工作区已启动。Workspace already running.")
        os.set_inheritable(guard.fileno(), True)
        cli = [python, "-I", "-m", "omniocr.cli.main"]
        subprocess.run([*cli, "workspace", "init", "--var", work], check=True)
        if preference and (args.select_paddle or args.install_paddle):
            remember_paddle(preference, models)
            print("已记住模型位置。下次双击启动时会再次校验。", flush=True)
    launch = [*cli, "serve", "--profile", "cpu", "--var", str(work), "--host", "127.0.0.1", "--port", "0"]
    if args.open_browser and sys.platform == "darwin":
        launch.append("--open-browser")
    os.execve(python, launch, {**os.environ, **server_tokens(work, tokens)})  # noqa: S606 - replace this process with the isolated local CLI


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"启动失败。Startup failed ({exc}). Check uv, npm, disk and model files.")
