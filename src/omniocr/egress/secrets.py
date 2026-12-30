"""Server-side secret references for third-party providers (FR-33.1).

Configuration, jobs, events, logs and API responses only ever carry the reference (``env:NAME``).
The value is resolved inside the egress gateway at send time and lives in a ``Secret`` whose repr,
str and serialisation are redacted.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

_REF = re.compile(r"^env:([A-Z][A-Z0-9_]{2,63})$")
_SECRET_LIKE = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|authorization)\s*[:=]\s*\S{8,}"),
]


class SecretUnavailable(RuntimeError):
    pass


class Secret:
    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret(***)"

    __str__ = __repr__

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("secrets are not serialisable")


@dataclass(frozen=True)
class SecretRef:
    ref: str

    def __post_init__(self) -> None:
        if not _REF.fullmatch(self.ref):
            raise ValueError("credential_ref must look like env:NAME")

    @property
    def name(self) -> str:
        m = _REF.fullmatch(self.ref)
        assert m is not None
        return m.group(1)

    def resolve(self) -> Secret:
        value = os.environ.get(self.name)
        if not value:
            raise SecretUnavailable(f"{self.name} is not set")
        return Secret(value)


def load_env_file(path: object, names: frozenset[str]) -> list[str]:
    """Copy only the named variables from a dotenv file into the process environment (existing values
    win). Returns the names loaded, never values."""
    from pathlib import Path  # noqa: PLC0415

    p = Path(str(path))
    if not p.is_file():
        return []
    loaded = []
    for line in p.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().partition("=")
        name = name.strip().removeprefix("export ").strip()
        if not sep or name not in names or os.environ.get(name):
            continue
        os.environ[name] = value.strip().strip("'\"")
        loaded.append(name)
    return loaded


def looks_secret(text: str) -> bool:
    return any(p.search(text) for p in _SECRET_LIKE)


def redact(text: str) -> str:
    for p in _SECRET_LIKE:
        text = p.sub("[REDACTED]", text)
    return text
