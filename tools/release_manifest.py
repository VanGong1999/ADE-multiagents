"""Verify the actual release archives and record public build provenance without uploading inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def web_notices() -> str:
    lock = json.loads((ROOT / "web/package-lock.json").read_text())
    notices = ["OmniOCR-Hub workbench runtime dependencies"]
    for location, entry in sorted(lock["packages"].items()):
        if not location or entry.get("dev"):
            continue
        installed = ROOT / "web" / location
        package = json.loads((installed / "package.json").read_text())
        if package["version"] != entry["version"]:
            raise ValueError("stale web dependency")
        notices.extend(
            [package["name"] + " " + package["version"], (installed / "LICENSE").read_text().strip()]
        )
    return "\n\n".join(notices) + "\n"


def require_members(names: set[str], expected: set[str]) -> None:
    missing = expected - names
    if missing:
        raise ValueError(f"missing distribution members: {sorted(missing)}")
    for name in names:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or set(path.parts)
            & {"..", "approvals", "var", ".git", "node_modules", "__pycache__", ".env", "OmniOCR-output"}
            or path.suffix.lower() in {".db", ".sqlite", ".pem", ".key", ".onnx", ".safetensors"}
        ):
            raise ValueError("unsafe distribution member")


def inspect_archives(wheel: Path, source: Path) -> dict[str, int]:
    prefix = "omniocr/resources/web/dist/"
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
        (notice,) = (n for n in names if n.endswith(".dist-info/licenses/LICENSE"))
        if z.read(notice) != (ROOT / "LICENSE").read_bytes():
            raise ValueError("license differs from repository")
        require_members(
            names,
            {
                prefix + "index.html",
                "omniocr/cli/main.py",
                "omniocr/resources/licenses/THIRD_PARTY.md",
                "omniocr/resources/licenses/sbom.cdx.json",
            },
        )
        assets = set(
            re.findall(r'(?:href|src)="(?:/app/|\./)?(assets/[^"]+)"', z.read(prefix + "index.html").decode())
        )
        if not any(name.endswith(".js") for name in assets):
            raise ValueError("missing workbench entry script")
        require_members(names, {prefix + asset for asset in assets})
        dist = ROOT / "web/dist"
        built = {prefix + f.relative_to(dist).as_posix(): f for f in dist.rglob("*") if f.is_file()}
        if {n for n in names if n.startswith(prefix) and not n.endswith("/")} != set(built):
            raise ValueError("incomplete workbench distribution")
        if any(z.read(n) != f.read_bytes() for n, f in built.items()):
            raise ValueError("stale workbench asset")
        if web_notices() != (ROOT / "docs/licenses/WEB_NOTICES.txt").read_text():
            raise ValueError("regenerate WEB_NOTICES.txt from the locked install")
        for file in ("THIRD_PARTY.md", "sbom.cdx.json", "WEB_NOTICES.txt"):
            if z.read("omniocr/resources/licenses/" + file) != (ROOT / "docs/licenses" / file).read_bytes():
                raise ValueError("stale dependency manifest")
        modules = {p.relative_to(ROOT / "src").as_posix() for p in (ROOT / "src/omniocr").rglob("*.py")}
        require_members(names, modules)
        if any(z.read(name) != (ROOT / "src" / name).read_bytes() for name in modules):
            raise ValueError("stale Python module")
    with tarfile.open(source) as tar:
        roots = {PurePosixPath(n).parts[0] for n in tar.getnames()}
        if len(roots) != 1 or any(m.issym() or m.islnk() for m in tar.getmembers()):
            raise ValueError("unexpected source tree")
        require_members(set(tar.getnames()), set())
        root = roots.pop()
        files = {m.name.removeprefix(root + "/") for m in tar.getmembers() if m.isfile()}
        require_members(
            files,
            {
                "README.md",
                "README.en.md",
                "examples/contract_fields.json",
                "examples/sdk_quickstart.py",
                "web/dist/index.html",
            },
        )
        for item in (
            "LICENSE",
            "README.md",
            "README.en.md",
            "uv.lock",
            "pyproject.toml",
            "examples/contract_fields.json",
            *("src/" + n for n in modules),
            *("web/dist/" + n.removeprefix(prefix) for n in built),
        ):
            member = tar.extractfile(root + "/" + item)
            if member is None or member.read() != (ROOT / item).read_bytes():
                raise ValueError("stale source archive member")
        links: set[str] = set()
        for name in ("README.md", "README.en.md"):
            reader = tar.extractfile(root + "/" + name)
            if reader is None:
                raise ValueError("README missing")
            links.update(
                link.split("#", 1)[0]
                for link in re.findall(r"\]\(([^ )]+)", reader.read().decode())
                if not link.startswith(("#", "http:", "https:", "mailto:"))
            )
        require_members(files, links)
    return {
        "modules": len(modules),
        "web_files": len(built),
        "entry_assets": len(assets),
        "readme_targets": len(links),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    (wheel,) = args.directory.glob("*.whl")
    (source,) = args.directory.glob("*.tar.gz")
    counts = inspect_archives(wheel, source)
    git = "git"

    def query(*argv: str) -> str:
        return subprocess.check_output([git, *argv], cwd=ROOT, text=True).strip()

    manifest = {
        "commit": query("rev-parse", "HEAD"),
        "dirty": bool(query("status", "--porcelain")),
        "inputs": {n: digest(ROOT / n) for n in ("uv.lock", "web/package-lock.json", "pyproject.toml")},
        "archives": {p.name: digest(p) for p in (wheel, source)},
        "checked": counts,
    }
    (args.directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
