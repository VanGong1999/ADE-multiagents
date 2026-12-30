"""Build a read-only manifest of approved internal documents (approval A2).

Source roots are listed in ``var/internal/sources.json`` (gitignored, never committed). Files are only
opened for reading to hash them; nothing is copied, moved or modified. The manifest is written under
``var/internal/`` and must not leave the machine. Prints counts only, never names or content."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from omniocr.config import active_approval  # noqa: E402

EXTS = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(REPO / "var" / "internal" / "manifest.jsonl"))
    args = ap.parse_args(argv)
    appr = active_approval("A2")
    if appr is None:
        print("A2 approval missing, expired or kill-switched", file=sys.stderr)
        return 2
    sources = json.loads((REPO / "var" / "internal" / "sources.json").read_text(encoding="utf-8"))
    limit = int(appr.budget.get("max_documents", 0))
    seen: set[str] = set()
    rows = []
    for src in sources:
        root, group, kind = Path(src["root"]), src["group"], src["kind"]
        keyword = src.get("name_contains")
        for p in sorted(root.iterdir()):
            if not p.is_file() or p.is_symlink() or p.suffix.lower() not in EXTS:
                continue
            if keyword and keyword not in p.name:
                continue
            digest = _sha256(p)
            if digest in seen:
                continue
            seen.add(digest)
            rows.append(
                {
                    "path": str(p),
                    "sha256": digest,
                    "bytes": p.stat().st_size,
                    "media_type": EXTS[p.suffix.lower()],
                    "group": group,
                    "kind": kind,
                    "lineage": "internal",
                }
            )
            if len(rows) >= limit:
                break
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    by: dict[str, int] = {}
    for r in rows:
        by[f"{r['kind']}:{r['media_type']}"] = by.get(f"{r['kind']}:{r['media_type']}", 0) + 1
    print(json.dumps({"documents": len(rows), "by_kind_media": by}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
