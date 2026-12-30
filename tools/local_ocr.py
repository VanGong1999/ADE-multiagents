"""Run the local CLI with a private sibling directory for all disposable work."""

import os
import re
import stat
import sys
import tempfile
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "OmniOCR-output"


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or path.resolve(strict=True) != path.absolute()
    ):
        raise PermissionError("unsafe output directory")
    return path


def local_scope(root: Path, name: Path) -> Path:
    """Resolve a short scope name without allowing the operator to redirect ledgers."""
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}", str(name)):
        sys.exit("Use a short GLM scope name, without path components.")
    folder = private_dir(root / "scopes") / name
    if folder.is_symlink():
        sys.exit("Unexpected scope symlink.")
    if folder.exists():
        private_dir(folder)
        for key in ("calls", "permit.json", "disabled"):
            path = folder / key
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                sys.exit("Unexpected scope entry.")
    return folder


def main(argv: list[str]) -> int:
    os.umask(0o077)
    if os.geteuid() == 0 or os.environ.get("OMNIOCR_DSN"):
        sys.exit("Use an unprivileged account and a local database.")
    try:
        root = private_dir(DEFAULT_ROOT)
        scratch = private_dir(root / "scratch")
        runs = private_dir(root / "runs")
        workspace = private_dir(root / "workspace")
        cache = private_dir(root / "cache")
    except (OSError, RuntimeError):
        sys.exit("Expected private directories owned by the current user (0700, no symlinks).")
    for key in ("TMPDIR", "TMP", "TEMP"):
        os.environ[key] = str(scratch)
    tempfile.tempdir = str(scratch)
    os.environ["OMNIOCR_PRIVATE_TMP"] = "1"
    os.environ["OMNIOCR_VAR"] = str(workspace)
    os.environ["XDG_CACHE_HOME"] = str(cache)
    from omniocr.cli.main import build_parser

    args = build_parser().parse_args(argv)
    if hasattr(args, "var") and Path(args.var) != workspace:
        sys.exit("Use the local workspace. For a different --var use the regular omniocr CLI.")
    if args.cmd == "parse":
        if args.out:
            sys.exit("This launcher creates a new output directory per batch. Omit --out.")
        args.out = tempfile.mkdtemp(prefix="batch-", dir=runs)
    elif args.cmd == "glm-scope":
        args.out = local_scope(root, args.out)
    elif args.cmd == "serve" and args.glm_scope:
        args.glm_scope = local_scope(root, args.glm_scope)
    elif args.cmd not in {"serve", "workspace", "inspect", "doctor", "capabilities"}:
        sys.exit("Use the standard omniocr CLI for this operation.")
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
