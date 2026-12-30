"""NFR-06 structured logs: one JSON object per line built only from allowlisted, low-cardinality fields.

Document text, OCR output, prompts, credentials and free-form exception messages never enter a record:
values must be numbers, booleans or short machine identifiers, everything else is replaced. A plain
``log.info("...")`` keeps only its level, logger and exception type, never the formatted message.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import IO, Any

from omniocr.egress.secrets import looks_secret

FIELDS = frozenset(
    {
        "event",
        "request_id",
        "tenant_id",
        "job_id",
        "node",
        "stage",
        "attempt",
        "status",
        "code",
        "duration_ms",
        "queued_ms",
        "method",
        "route",
        "http_status",
        "engine",
        "units",
        "worker",
    }
)
_TOKEN = re.compile(r"[A-Za-z0-9_.:/{}@#-]{1,120}")
_KEY = "omniocr"


def clean(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in fields.items():
        if k not in FIELDS:
            continue
        if v is None or isinstance(v, bool | int | float):
            out[k] = v
            continue
        s = str(v)
        out[k] = "[REDACTED]" if looks_secret(s) else (s if _TOKEN.fullmatch(s) else "[DROPPED]")
    return out


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
        }
        fields = getattr(record, _KEY, None)
        out.update(clean(fields) if isinstance(fields, dict) else {"event": "unstructured"})
        if record.exc_info and record.exc_info[0] is not None:
            out["exc_type"] = record.exc_info[0].__name__
        return json.dumps(out, ensure_ascii=False, sort_keys=True)


def event(logger: logging.Logger, name: str, level: int = logging.INFO, **fields: Any) -> None:
    if logger.isEnabledFor(level):
        logger.log(level, name, extra={_KEY: {"event": name, **fields}})


def configure(stream: IO[str] | None = None, level: int = logging.INFO) -> logging.Handler:
    """Route the ``omniocr`` logger tree to one JSON handler (idempotent)."""
    root = logging.getLogger("omniocr")
    for h in list(root.handlers):
        if isinstance(h.formatter, JsonFormatter):
            root.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False
    return handler
