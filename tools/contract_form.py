"""Generate a private offline annotation form from local contract PDFs without reading predictions."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

from omniocr.intake.sandbox import SandboxError, run_worker
from omniocr.intake.validate import validate_media


def build_form(files: list[Path], excluded: set[str], output: Path) -> None:
    if not files or not excluded or any(not re.fullmatch("[0-9a-f]{64}", sha) for sha in excluded):
        raise ValueError("missing sources or invalid exclusion list")
    seen = excluded.copy()
    records = []
    for index, file in enumerate(files, 1):
        path = file.resolve(strict=True)
        if not path.is_file() or path.suffix.lower() != ".pdf" or path.stat().st_size > 256 << 20:
            raise ValueError(f"invalid or oversized PDF at position {index}")
        with path.open("rb") as fh:
            media = validate_media(path.name, fh.read(1024))
            fh.seek(0)
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        if digest in seen:
            raise ValueError(f"duplicate or excluded PDF at position {index}")
        seen.add(digest)
        pages = run_worker(["inspect", str(path), media])["page_count"]
        if pages < 1:
            raise ValueError(f"empty PDF at position {index}")
        records.append(dict(sha=digest, pages=pages, url=path.as_uri()))
    template = Path(__file__).with_name("contract_form.html").read_text(encoding="utf-8")
    data = json.dumps(records).replace("<", r"\u003c")
    with open(output, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as fh:
        fh.write(template.replace("__DOCUMENTS__", data))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("excluded", type=Path, help="Development and calibration SHA-256 list")
    parser.add_argument("output", type=Path, help="New private .html file")
    parser.add_argument("pdfs", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        build_form(args.pdfs, set(args.excluded.read_text().splitlines()), args.output)
    except FileExistsError:
        parser.error("Output already exists. Choose a new filename.")
    except (OSError, SandboxError):
        parser.error("Check private file access and PDF integrity.")
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Created offline form for {len(args.pdfs)} documents. Keep the file private.")


if __name__ == "__main__":
    main()
