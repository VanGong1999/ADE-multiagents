"""Scoped, bounded derivation cache (FR-35.2).

Keys always carry tenant, workspace, source hash, stage, a configuration snapshot and the data class,
so identical bytes in another tenant or workspace never share an entry. The cache is a reconstructible
view: losing it changes latency only. Callers must authorize the action before consulting it.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class CacheKey:
    tenant_id: str
    workspace_id: str
    stage: str
    source_sha256: str
    snapshot: str
    data_class: str

    def __post_init__(self) -> None:
        for name in ("tenant_id", "workspace_id", "stage", "source_sha256", "snapshot", "data_class"):
            if not getattr(self, name):
                raise ValueError(f"cache key requires {name}")

    @property
    def digest(self) -> str:
        parts = (
            self.tenant_id,
            self.workspace_id,
            self.stage,
            self.source_sha256,
            self.snapshot,
            self.data_class,
        )
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


class ScopedCache[V]:
    def __init__(
        self,
        max_entries: int = 256,
        *,
        max_bytes: int | None = None,
        measure: Callable[[V], int] | None = None,
    ) -> None:
        if (max_bytes is None) != (measure is None) or (max_bytes is not None and max_bytes <= 0):
            raise ValueError("byte limits require a positive budget and a size function")
        self.max_bytes = max_bytes
        self._measure = measure
        self._size_bytes = 0
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self.max_entries = max_entries
        self._data: OrderedDict[str, tuple[CacheKey, V, int]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: CacheKey) -> V | None:
        with self._lock:
            item = self._data.get(key.digest)
            if item is None or item[0] != key:
                self.misses += 1
                return None
            self._data.move_to_end(key.digest)
            self.hits += 1
            return item[1]

    @property
    def size_bytes(self) -> int:
        with self._lock:
            return self._size_bytes

    def put(self, key: CacheKey, value: V) -> None:
        # Measure outside the lock. Values must remain unchanged after insertion.
        size = self._measure(value) if self._measure else 0
        if size < 0:
            raise ValueError("negative cache charge")
        digest = key.digest
        with self._lock:
            if old := self._data.pop(digest, None):
                self._size_bytes -= old[2]
            # An uncacheable replacement must not leave the previous value live
            # or evict the rest of the working set.
            if self.max_bytes is not None and size > self.max_bytes:
                return
            while len(self._data) >= self.max_entries or (
                self.max_bytes is not None and self._size_bytes + size > self.max_bytes
            ):
                self._size_bytes -= self._data.popitem(last=False)[1][2]
            self._data[digest] = (key, value, size)
            self._size_bytes += size

    def invalidate_tenant(self, tenant_id: str) -> int:
        with self._lock:
            doomed = [d for d, (k, _, _) in self._data.items() if k.tenant_id == tenant_id]
            for d in doomed:
                self._size_bytes -= self._data.pop(d)[2]
            return len(doomed)

    def __len__(self) -> int:
        return len(self._data)
