"""Submit up to 20 contracts to the local workbench and save one XLSX per result.

Set OMNIOCR_URL and OMNIOCR_KEY_FILE (or OMNIOCR_API_KEY), then run
python examples/sdk_quickstart.py contract.pdf scan.png
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx

from omniocr.domain.upload_batch import MAX_BATCH_FILES, upload_batch_key
from omniocr.sdk import ApiError, Client, TimeoutError_


def save_export(source: Path, data: bytes) -> Path:
    """Never replace an existing file, even for repeated runs or same-stem scans."""
    for i in range(1, 101):
        out = source.with_suffix(".xlsx" if i == 1 else f".{i}.xlsx")
        created = False
        try:
            with open(out, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
                created = True
                stream.write(data)
        except FileExistsError:
            continue
        except OSError:
            if created:
                out.unlink(missing_ok=True)
            raise
        return out
    raise FileExistsError("too many existing exports")


def process(sdk: Client, paths: tuple[str, ...], *, serial: bool, batch_key: str | None) -> int:
    caps = sdk.capabilities()
    if not any(o["op"] == "submit" and o["allowed"] for o in caps["operations"]):
        print("this key may not submit jobs", file=sys.stderr)
        return 2
    key = upload_batch_key(len(paths), batch_key)
    print(f"Resume with --batch-key {key} and the same files in the same order.", file=sys.stderr)
    if serial:
        print("Submitting one file at a time. Waiting up to 20 minutes between uploads.", file=sys.stderr)

    def progress(index: int, job_id: str) -> None:
        print(f"[{index + 1}/{len(paths)}] accepted {job_id}", file=sys.stderr, flush=True)

    batch = sdk.submit_batch(
        paths,
        options={"schema": {"template": "purchase_contract"}},
        batch_key=key,
        serial_timeout=1200 if serial else None,
        on_submitted=progress,
    )
    print(f"batch {batch['batch_id']}", file=sys.stderr)
    complete = 0
    for item in batch["files"]:
        index = item["index"]
        source = Path(paths[index])
        print(f"[{index + 1}/{len(paths)}] {source.name!r}", file=sys.stderr)
        if item["status"] != "submitted":
            print(item.get("error", item["status"]), file=sys.stderr)
            continue
        job_id = item["job_id"]
        if item.get("wait_error"):
            print(f"{job_id} {item['wait_error']}. Accepted job was not cancelled.", file=sys.stderr)
            continue
        try:
            final = sdk.wait(job_id, timeout=1200 if serial else 600)
            print(f"{job_id} {final['status']}", file=sys.stderr)
            if final["status"] not in ("succeeded", "partial"):
                print(final.get("error_code"), file=sys.stderr)
                continue
            result = sdk.result(job_id)
            for field in result["fields"]:
                page = field["evidence"][0]["page_index"] + 1 if field["evidence"] else None
                print(f"{field['name']}: {field['raw']!r} [{field['disposition']}] page={page}")
            data = sdk.export(result["document_id"], "xlsx", revision=result["revision"])
            out = save_export(source, data)
            print(f"wrote {str(out)!r}", file=sys.stderr)
            complete += int(final["status"] == "succeeded")
        except (ApiError, TimeoutError_, httpx.HTTPError, OSError) as exc:
            print(exc.code if isinstance(exc, ApiError) else type(exc).__name__, file=sys.stderr)
    print(f"{complete}/{len(paths)} fully processed", file=sys.stderr)
    return 0 if complete == len(paths) else 3


def main(*paths: str, serial: bool = False, batch_key: str | None = None) -> int:
    url = os.getenv("OMNIOCR_URL")
    key_file = os.getenv("OMNIOCR_KEY_FILE")
    if not url or not 1 <= len(paths) <= MAX_BATCH_FILES:
        print(f"set OMNIOCR_URL and supply 1..{MAX_BATCH_FILES} contracts", file=sys.stderr)
        return 2
    try:
        key = Path(key_file).read_text().strip() if key_file else os.getenv("OMNIOCR_API_KEY")
        if not key:
            print("set OMNIOCR_KEY_FILE or OMNIOCR_API_KEY", file=sys.stderr)
            return 2
        with Client(url, key) as sdk:
            return process(sdk, paths, serial=serial, batch_key=batch_key)
    except (ApiError, httpx.HTTPError, OSError, ValueError) as exc:
        print(exc.code if isinstance(exc, ApiError) else type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+")
    parser.add_argument("--serial", action="store_true", help="wait for each job before uploading the next")
    parser.add_argument("--batch-key", help="resume a batch with the same ordered files and options")
    args = parser.parse_args()
    raise SystemExit(main(*args.files, serial=args.serial, batch_key=args.batch_key))
