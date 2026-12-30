"""Record a Vite build and reject incomplete or stale distributable packages."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

WEB = Path(__file__).resolve().parent
DIST = WEB / "dist"
STAMP = DIST / "bundle.json"
REBUILD = "Run npm --prefix web ci and npm --prefix web run build before packaging."


def digest(paths: set[Path], output_root: Path | None = None) -> str:
    result = hashlib.sha256()
    for path in sorted(paths):
        if path.is_symlink():
            raise ValueError("Linked workbench asset")
        if path.is_file() and path.name != ".DS_Store":
            # Staged builds and launcher caches use the same canonical names as web/dist.
            name = path if output_root is None else DIST / path.relative_to(output_root)
            result.update(name.relative_to(WEB.parent).as_posix().encode() + b"\0")
            result.update(hashlib.sha256(path.read_bytes()).digest())
    return result.hexdigest()


NOTICE = Path("assets/THIRD_PARTY.txt")


def runtime_notices() -> str:
    """Copy the installed runtime licences verbatim, ordered by their lock-file paths."""
    lock = json.loads((WEB / "package-lock.json").read_text(encoding="utf-8"))
    lines = ["OmniOCR-Hub · Third-party web dependencies", ""]
    for name, info in sorted(lock["packages"].items()):
        if not name or info.get("dev"):
            continue
        if not name.startswith("node_modules/") or ".." in Path(name).parts:
            raise ValueError("Invalid dependency path")
        folder = WEB / name
        if not folder.resolve().is_relative_to((WEB / "node_modules").resolve()):
            raise ValueError("Dependency outside node_modules")
        metadata = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        if metadata["name"] != name.split("node_modules/")[-1] or metadata["version"] != info["version"]:
            raise ValueError(f"Installed version differs from lock for {name}")
        license_path = folder / "LICENSE"
        if license_path.is_symlink() or not license_path.is_file():
            raise ValueError(f"Review licence file for {name}")
        body = license_path.read_text(encoding="utf-8")
        if not body.strip():
            raise ValueError(f"Empty licence for {name}")
        lines.extend([f"--- {metadata['name']} {metadata['version']} ---", "", body, ""])
    return "\n".join(lines).rstrip("\n") + "\n"


def snapshot(dist: Path = DIST) -> dict[str, str]:
    if dist.is_symlink():
        raise ValueError("Linked workbench directory")
    html = (dist / "index.html").read_text(encoding="utf-8")
    assets = re.findall(r'(?:src|href)="/app/(assets/[^"]+)"', html)
    if (
        not any(p.endswith(".js") for p in assets)
        or not any(p.endswith(".css") for p in assets)
        or any(".." in Path(p).parts or not (dist / p).is_file() for p in assets)
    ):
        raise ValueError("Missing workbench entry point")
    inputs = {
        WEB / name
        for name in (
            "bundle.py",
            "index.html",
            "package.json",
            "package-lock.json",
            "vite.config.ts",
            "tsconfig.json",
            "tsconfig.node.json",
        )
    }
    for directory in ("src", "public"):
        inputs.update((WEB / directory).rglob("*"))
    for source in (WEB / "src").rglob("*.ts*"):
        for name in re.findall(
            r"docs/audit/evidence/[a-zA-Z0-9_./-]+\.json", source.read_text(encoding="utf-8")
        ):
            if ".." in Path(name).parts:
                raise ValueError("Invalid evidence reference")
            inputs.add(WEB.parent / name)
    outputs = set(dist.rglob("*")) - {dist / STAMP.name}
    return {"inputs": digest(inputs), "outputs": digest(outputs, dist)}


def verify(dist: Path = DIST) -> None:
    stamp = dist / STAMP.name
    try:
        if stamp.is_symlink() or json.loads(stamp.read_text(encoding="utf-8")) != snapshot(dist):
            raise ValueError("Workbench digest mismatch")
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Workbench missing, modified or stale. {REBUILD}") from error


if __name__ == "__main__":
    if sys.argv[1:2] == ["--check"] and len(sys.argv) in (2, 3):
        verify(Path(sys.argv[2]) if len(sys.argv) == 3 else DIST)
    elif sys.argv[1:] == ["--notices"]:
        target = WEB / "public" / NOTICE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(runtime_notices(), encoding="utf-8")
    elif sys.argv[1:] == ["--record"]:
        lock = WEB / "package-lock.json"
        if lock.exists() and json.loads(lock.read_text(encoding="utf-8")).get("packages"):
            expected = runtime_notices().encode()
            if any((root / NOTICE).read_bytes() != expected for root in [WEB / "public", DIST]):
                raise ValueError("Refresh notices with python3 web/bundle.py --notices and rebuild")
        STAMP.write_text(json.dumps(snapshot(), sort_keys=True) + "\n", encoding="utf-8")
    else:
        raise SystemExit("Usage: python3 bundle.py --notices | --record | --check [directory]")
else:
    from hatchling.builders.hooks.plugin.interface import BuildHookInterface

    class CustomBuildHook(BuildHookInterface):
        def initialize(self, version: str, build_data: dict[str, Any]) -> None:
            # Editable installs run from source and may build their UI later.
            if version != "editable":
                verify()
