"""Stable submission slots shared by local CLI and Python API clients."""

import re
import uuid

MAX_BATCH_FILES = 20


def upload_batch_key(count: int, key: str | None) -> str:
    if not 1 <= count <= MAX_BATCH_FILES:
        raise ValueError(f"expected 1..{MAX_BATCH_FILES} files")
    if key is None:
        return "files-" + uuid.uuid4().hex
    if not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", key):
        raise ValueError("expected an opaque 16..80 character batch key")
    return key


def slot_key(batch: str, index: int) -> str:
    return f"upload-slot-{batch}-{index}"
