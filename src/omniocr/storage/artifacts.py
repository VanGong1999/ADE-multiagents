"""Private content-addressed artifact store: stage -> verify hash -> commit pointer.

Files live under ``<root>/<tenant>/<sha[:2]>/<sha>`` and are never overwritten. Dedupe is per
tenant, so the existence of a hash in one tenant is never observable from another. The store is private
to the service account: directories 0700, committed blobs read-only 0400.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from omniocr.domain.ids import new_id
from omniocr.storage.models import Artifact
from omniocr.storage.repo import Repo


class ArtifactTombstoned(FileNotFoundError):
    """The artifact's document was deleted; it reads as absent for every caller."""


class ArtifactIntegrityError(RuntimeError):
    pass


class ArtifactTooLarge(ValueError):
    pass


@dataclass(frozen=True)
class Staged:
    path: Path
    sha256: str
    size: int


DATA_CLASSES = ("synthetic", "approved_public", "unclassified", "internal", "customer", "restricted")


def stricter_class(a: str, b: str) -> str:
    """Return the more restrictive of two data classes; unknown labels count as most restrictive."""
    rank = {c: i for i, c in enumerate(DATA_CLASSES)}
    top = len(DATA_CLASSES) - 1
    return DATA_CLASSES[max(rank.get(a, top), rank.get(b, top))]


class ArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        _private_dir(root)
        _private_dir(root / ".staging")

    def stage_stream(self, stream: BinaryIO, max_bytes: int, chunk: int = 1 << 20) -> Staged:
        h = hashlib.sha256()
        size = 0
        fd, tmp = tempfile.mkstemp(dir=self.root / ".staging")
        try:
            with os.fdopen(fd, "wb") as out:
                while True:
                    buf = stream.read(chunk)
                    if not buf:
                        break
                    size += len(buf)
                    if size > max_bytes:
                        raise ArtifactTooLarge(f"exceeds {max_bytes} bytes")
                    h.update(buf)
                    out.write(buf)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return Staged(Path(tmp), h.hexdigest(), size)

    def sweep_staging(self, max_age_s: float = 3600.0) -> int:
        """Remove abandoned uploads: only regular files directly inside this store's staging directory
        and older than ``max_age_s``; links and anything else are left alone."""
        cutoff = time.time() - max_age_s
        removed = 0
        for entry in os.scandir(self.root / ".staging"):
            if entry.is_file(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                os.unlink(entry.path)
                removed += 1
        return removed

    def stage_bytes(self, data: bytes) -> Staged:
        import io

        return self.stage_stream(io.BytesIO(data), max_bytes=len(data) + 1)

    def _final_path(self, tenant_id: str, sha: str) -> Path:
        return self.root / tenant_id / sha[:2] / sha

    def commit(
        self,
        repo: Repo,
        staged: Staged,
        *,
        kind: str,
        media_type: str,
        job_id: str | None = None,
        visible: bool = False,
        parent_id: str | None = None,
        data_class: str = "unclassified",
    ) -> Artifact:
        """``data_class`` can only narrow: a derivative keeps its parent's class if that is stricter."""
        parent = repo.get(Artifact, parent_id) if parent_id else None
        if parent_id and parent is None:
            raise ArtifactIntegrityError("parent artifact not in scope")
        if parent is not None:
            data_class = stricter_class(parent.data_class, data_class)
        final = self._final_path(repo.scope.tenant_id, staged.sha256)
        source = staged.path if staged.path.exists() else final
        if not source.exists() or _sha256_file(source) != staged.sha256:
            staged.path.unlink(missing_ok=True)
            raise ArtifactIntegrityError("staged content changed before commit")
        _private_dir(final.parent.parent)
        _private_dir(final.parent)
        if final.exists():
            if source is not final and _sha256_file(final) != staged.sha256:
                raise ArtifactIntegrityError("stored blob does not match its address")
            staged.path.unlink(missing_ok=True)
        else:
            os.chmod(staged.path, 0o400)
            os.replace(staged.path, final)
        art = Artifact(
            id=new_id("art"),
            tenant_id=repo.scope.tenant_id,
            workspace_id=repo.scope.workspace_id,
            kind=kind,
            sha256=staged.sha256,
            size_bytes=staged.size,
            media_type=media_type,
            storage_key=str(final.relative_to(self.root)),
            job_id=job_id,
            visible=visible,
            parent_artifact_id=parent_id,
            data_class=data_class,
        )
        repo.add(art)
        repo.s.flush()
        return art

    def put_bytes(
        self,
        repo: Repo,
        data: bytes,
        *,
        kind: str,
        media_type: str,
        job_id: str | None = None,
        visible: bool = False,
        parent_id: str | None = None,
        data_class: str = "unclassified",
    ) -> Artifact:
        return self.commit(
            repo,
            self.stage_bytes(data),
            kind=kind,
            media_type=media_type,
            job_id=job_id,
            visible=visible,
            parent_id=parent_id,
            data_class=data_class,
        )

    def lineage(self, repo: Repo, artifact_id: str, max_depth: int = 16) -> list[Artifact]:
        """Chain from ``artifact_id`` to its root; raises on a missing link, a cycle or excessive depth."""
        chain: list[Artifact] = []
        seen: set[str] = set()
        current: str | None = artifact_id
        while current is not None:
            if current in seen or len(chain) >= max_depth:
                raise ArtifactIntegrityError("lineage cycle or depth exceeded")
            seen.add(current)
            art = repo.get(Artifact, current)
            if art is None:
                raise ArtifactIntegrityError("lineage link missing")
            chain.append(art)
            current = art.parent_artifact_id
        return chain

    def _readable(self, repo: Repo, artifact_id: str, include_hidden: bool) -> tuple[Artifact, Path]:
        art = repo.get(Artifact, artifact_id)
        if art is not None and art.tombstoned_at is not None:
            raise ArtifactTombstoned(artifact_id)
        if art is None or (not art.visible and not include_hidden):
            raise FileNotFoundError(artifact_id)
        path = (self.root / art.storage_key).resolve()
        if self.root.resolve() not in path.parents:
            raise ArtifactIntegrityError("storage key escapes the store")
        return art, path

    def copy_verified(
        self, repo: Repo, artifact_id: str, target: Path, *, include_hidden: bool = False
    ) -> Artifact:
        """Make an exclusive sandbox copy in a caller-owned private directory."""
        art, path = self._readable(repo, artifact_id, include_hidden)
        digest = hashlib.sha256()
        remaining = art.size_bytes
        with path.open("rb") as source:
            dest = target.open("xb")
            try:
                with dest:
                    while chunk := source.read(1 << 20):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ArtifactIntegrityError(f"size mismatch for {artifact_id}")
                        digest.update(chunk)
                        dest.write(chunk)
                if remaining or digest.hexdigest() != art.sha256:
                    raise ArtifactIntegrityError(f"content mismatch for {artifact_id}")
            except BaseException:
                target.unlink(missing_ok=True)
                raise
        return art

    def read(self, repo: Repo, artifact_id: str, *, include_hidden: bool = False) -> tuple[Artifact, bytes]:
        art, path = self._readable(repo, artifact_id, include_hidden)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != art.sha256:
            raise ArtifactIntegrityError(f"hash mismatch for {artifact_id}")
        return art, data

    def path_of(self, art: Artifact) -> Path:
        return self.root / art.storage_key


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for buf in iter(lambda: fh.read(1 << 20), b""):
            h.update(buf)
    return h.hexdigest()
