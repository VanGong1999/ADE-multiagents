"""Private, offline SQLite snapshots. No live service, migration, network or credential bootstrap."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from alembic.script import ScriptDirectory

from omniocr.intake import lifecycle as lc
from omniocr.storage.artifacts import ArtifactStore
from omniocr.storage.db import MIGRATIONS_DIR, Database

_DB = "omniocr.db"
_MANIFEST = "manifest.json"
_HEX = re.compile("[0-9a-f]{64}")


def _file(path: Path) -> Path:
    if not path.is_file() or path.is_symlink():
        raise lc.LifecycleError("SNAPSHOT_MISSING_OR_UNSAFE_FILE")
    return path


def _digest(path: Path) -> str:
    with _file(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def _stage(source: Path, target: Path) -> Iterator[Path]:
    """Publish only after the entire copy is verified, on the target filesystem."""
    if not source.is_dir() or source.is_symlink():
        raise lc.LifecycleError("SNAPSHOT_SOURCE_INVALID")
    if target.is_symlink() or target.exists():
        raise lc.LifecycleError("SNAPSHOT_TARGET_EXISTS")
    if target.resolve().is_relative_to(source.resolve()):
        raise lc.LifecycleError("SNAPSHOT_TARGET_NESTED")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent.resolve(), prefix=".omniocr-snapshot-") as tmp:
        work = Path(tmp)
        yield work
        if target.exists() or target.is_symlink():
            raise lc.LifecycleError("SNAPSHOT_TARGET_EXISTS")
        work.rename(target)


def _readonly(path: Path, *, offline: bool) -> sqlite3.Connection:
    # The live source can have a WAL. An offline image must be a single pinned file.
    uri = _file(path).resolve().as_uri() + "?mode=ro" + ("&immutable=1" if offline else "")
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.create_function("unicode_lower", 1, str.lower, deterministic=True)
    return con


def _check_database(db: sqlite3.Connection) -> str:
    if (
        db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
        or db.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise lc.LifecycleError("SNAPSHOT_DATABASE_INVALID")
    head = ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()
    if not head or db.execute("SELECT version_num FROM alembic_version").fetchall() != [(head,)]:
        raise lc.LifecycleError("SNAPSHOT_SCHEMA_MISMATCH")
    if db.execute(
        "SELECT 1 FROM jobs WHERE status NOT IN ('succeeded','partial','failed','cancelled') LIMIT 1"
    ).fetchone():
        raise lc.LifecycleError("SNAPSHOT_ACTIVE_JOBS")
    return head


def _blobs(db: sqlite3.Connection, root: Path, target: Path | None) -> tuple[int, int]:
    """Use only unpurged database references. Never copy loose files or staging."""
    total = size = 0
    rows = db.execute(
        "SELECT DISTINCT tenant_id,sha256,size_bytes,storage_key FROM artifacts "
        "WHERE purged_at IS NULL ORDER BY storage_key"
    )
    for tenant, sha, length, key in rows:
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tenant)
            or not _HEX.fullmatch(sha)
            or key != f"{tenant}/{sha[:2]}/{sha}"
            or length < 0
        ):
            raise lc.LifecycleError("SNAPSHOT_ARTIFACT_INVALID")
        source = _file(root / key)
        if any(d.is_symlink() for d in (root, source.parent, source.parent.parent)):
            raise lc.LifecycleError("SNAPSHOT_MISSING_OR_UNSAFE_FILE")
        if source.stat().st_size != length:
            raise lc.LifecycleError("SNAPSHOT_ARTIFACT_DAMAGED")
        check = source
        if target:
            check = target / key
            check.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            check.parent.parent.chmod(0o700)
            shutil.copyfile(source, check)
            check.chmod(0o400)
        if _digest(check) != sha:
            raise lc.LifecycleError("SNAPSHOT_ARTIFACT_DAMAGED")
        total += 1
        size += length
    return total, size


def _metadata(
    image: Path, source: Path, target: Path | None = None, *, ledger: lc.DeletionLedger | None = None
) -> dict[str, Any]:
    with closing(_readonly(image, offline=True)) as db:
        head = _check_database(db)
        state = db.execute(
            "SELECT applied_seq,chain_head FROM lifecycle_state WHERE id=?", (lc.STATE_ID,)
        ).fetchone()
        seq, chain = state or (0, None)
        if ledger is not None:
            entries = ledger.entries()
            if seq != len(entries) or chain != (entries[-1]["hash"] if entries else None):
                raise lc.LifecycleError("SNAPSHOT_LEDGER_NOT_CURRENT")
        count, size = _blobs(db, source / "artifacts", target)
    return {
        "format": "omniocr-sqlite-v1",
        "schema_revision": head,
        "ledger_seq": seq,
        "database_sha256": _digest(image),
        "blobs": count,
        "blob_bytes": size,
    }


def backup(source: Path, target: Path) -> dict[str, Any]:
    """Take a consistent SQLite copy out of a drained workspace, including committed WAL data."""
    if os.environ.get("OMNIOCR_DSN"):
        raise lc.LifecycleError("SNAPSHOT_LOCAL_SQLITE_ONLY")
    ledger = lc.DeletionLedger(lc.ledger_path(source))
    with _stage(source, target) as work:
        image = work / _DB
        image.touch(mode=0o600)
        deadline = time.monotonic() + 300

        def progress(status: int, remaining: int, pages: int) -> None:
            if time.monotonic() > deadline:
                raise lc.LifecycleError("SNAPSHOT_DATABASE_TIMEOUT")

        with closing(_readonly(source / _DB, offline=False)) as src, closing(sqlite3.connect(image)) as dest:
            src.backup(dest, pages=512, progress=progress, sleep=0.05)
            dest.execute("PRAGMA journal_mode=DELETE")
        root = work / "artifacts"
        root.mkdir(mode=0o700)
        manifest = _metadata(image, source, root, ledger=ledger)
        file = work / _MANIFEST
        file.write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
        file.chmod(0o600)
        digest = _digest(file)
    return {"status": "backed_up", "manifest_sha256": digest, **manifest}


def _pinned_manifest(folder: Path, digest: str) -> dict[str, Any]:
    path = _file(folder / _MANIFEST)
    with path.open("rb") as f:
        raw = f.read(4097)
    if not _HEX.fullmatch(digest) or len(raw) > 4096 or hashlib.sha256(raw).hexdigest() != digest:
        raise lc.LifecycleError("SNAPSHOT_MANIFEST_MISMATCH")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("format") != "omniocr-sqlite-v1":
        raise lc.LifecycleError("SNAPSHOT_MANIFEST_INVALID")
    return data


def _validate(folder: Path, digest: str, work: Path | None = None) -> dict[str, Any]:
    pinned = _pinned_manifest(folder, digest)
    image = _file(folder / _DB)
    root = None
    if work:
        shutil.copyfile(image, work / _DB)
        image = work / _DB
        image.chmod(0o600)
        root = work / "artifacts"
        root.mkdir(mode=0o700)
    if _digest(image) != pinned.get("database_sha256"):
        raise lc.LifecycleError("SNAPSHOT_DATABASE_DAMAGED")
    if _metadata(image, folder, root) != pinned:
        raise lc.LifecycleError("SNAPSHOT_MANIFEST_MISMATCH")
    return pinned


def verify_backup(folder: Path, digest: str) -> dict[str, Any]:
    return {"status": "verified", "manifest_sha256": digest, **_validate(folder, digest)}


def restore(folder: Path, target: Path, digest: str, ledger_path: Path) -> dict[str, Any]:
    """Restore to a new local workspace. The current ledger is an independent input."""
    if os.environ.get("OMNIOCR_DSN") or os.environ.get("OMNIOCR_DELETION_LEDGER"):
        raise lc.LifecycleError("RESTORE_REQUIRES_LOCAL_PATHS")
    if ledger_path.resolve().is_relative_to(folder.resolve()):
        raise lc.LifecycleError("RESTORE_EXTERNAL_LEDGER_REQUIRED")
    if "?" in str(target.resolve()):
        raise lc.LifecycleError("SNAPSHOT_TARGET_INVALID")
    with _file(ledger_path).open("rb") as latest, _stage(folder, target) as work:
        snapshot = _validate(folder, digest, work)
        fcntl.flock(latest, fcntl.LOCK_SH | fcntl.LOCK_NB)
        ledger = lc.DeletionLedger(lc.ledger_path(work))
        ledger.path.parent.mkdir(mode=0o700)
        with ledger.path.open("xb") as out:
            shutil.copyfileobj(latest, out)
        ledger.path.chmod(0o600)
        db = Database(f"sqlite:///{work / _DB}")
        try:
            report = lc.apply_ledger(db, ArtifactStore(work / "artifacts"), ledger)
            status = lc.ledger_status(db, ledger)
            if not status["ready"]:
                raise lc.LifecycleError(str(status["reason"]))
        finally:
            db.dispose()
        # Check the actual post-purge database including its WAL before publication.
        with closing(_readonly(work / _DB, offline=False)) as con:
            _check_database(con)
            count, size = _blobs(con, work / "artifacts", None)
        if _digest(ledger_path) != _digest(ledger.path):
            raise lc.LifecycleError("RESTORE_LEDGER_CHANGED")
    return {
        "status": "restored",
        "manifest_sha256": digest,
        "schema_revision": snapshot["schema_revision"],
        "blobs": count,
        "blob_bytes": size,
        **report,
    }
