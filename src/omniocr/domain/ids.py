"""Identifiers and tenant scope."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field

_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def new_id(prefix: str) -> str:
    """Sortable, URL-safe id: <prefix>_<ms timestamp base32><80 random bits base32>."""
    ts = int(time.time() * 1000)
    rnd = secrets.randbits(80)
    out = []
    for value, width in ((ts, 10), (rnd, 16)):
        chars = []
        for _ in range(width):
            chars.append(_ALPHABET[value & 31])
            value >>= 5
        out.append("".join(reversed(chars)))
    return f"{prefix}_{''.join(out)}"


@dataclass(frozen=True)
class TenantScope:
    tenant_id: str
    workspace_id: str
    principal_id: str
    roles: frozenset[str] = field(default_factory=frozenset)
    credential_id: str | None = field(default=None, compare=False)

    def has(self, role: str) -> bool:
        return role in self.roles or "admin" in self.roles
