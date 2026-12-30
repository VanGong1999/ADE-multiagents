"""Schema drafts from examples (FR-16.5, FR-32.3).

Drafts are proposals: every field is optional until a person edits and publishes the schema, and the
origin (kind, input digest, generator version) is recorded. Inputs are data only — example JSON is
inspected structurally, PDF AcroForm names are read in the sandbox, nothing is executed. Model-suggested
drafts need an approved text-model route and stay disabled (BLOCKED on approval A3)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from omniocr.schema.compiler import DIALECT, MAX_DEPTH, MAX_FIELDS, CompiledSchema, canonical, compile_schema

GENERATOR = "omniocr.schema.drafts/1"
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ASCII_NAME = re.compile(r"[^a-z0-9_]+")


class DraftError(ValueError):
    pass


class _Names:
    def __init__(self) -> None:
        self.used: set[str] = set()
        self.n = 0

    def make(self, label: str) -> tuple[str, list[str]]:
        """Return (property name, aliases). Non-ASCII labels become aliases of a neutral name."""
        base = _ASCII_NAME.sub("_", label.strip().lower()).strip("_")
        if not base or not base[0].isalpha() or len(base) > 60:
            self.n += 1
            base = f"field_{self.n}"
        name, k = base, 2
        while name in self.used:
            name, k = f"{base}_{k}", k + 1
        self.used.add(name)
        alias = label.strip()[:64]
        return name, ([alias] if alias and alias != name else [])


def _node(ftype: str, aliases: list[str], **extra: Any) -> dict[str, Any]:
    node: dict[str, Any] = {"type": ftype, **extra}
    if aliases:
        node["x-omniocr"] = {"aliases": aliases}
    return node


def _infer(value: Any, depth: int, count: list[int]) -> dict[str, Any]:
    count[0] += 1
    if count[0] > MAX_FIELDS:
        raise DraftError(f"example declares more than {MAX_FIELDS} fields")
    if depth > MAX_DEPTH - 1:
        raise DraftError(f"example nests deeper than {MAX_DEPTH - 1}")
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string", "format": "date"} if _DATE.match(value) else {"type": "string"}
    if value is None:
        return {"type": ["string", "null"]}
    if isinstance(value, dict):
        return _object(value, depth + 1, count)
    if isinstance(value, list):
        if not value:
            return {"type": "array", "items": {"type": "string"}}
        if all(isinstance(v, dict) for v in value):
            merged: dict[str, Any] = {}
            for v in value[:50]:
                for k, x in v.items():
                    merged.setdefault(k, x)
            return {"type": "array", "items": _object(merged, depth + 1, count)}
        if any(isinstance(v, (dict, list)) for v in value):
            raise DraftError("arrays must hold only objects or only scalars")
        return {"type": "array", "items": _infer(value[0], depth + 1, count)}
    raise DraftError(f"unsupported example value {type(value).__name__}")


def _object(example: dict[str, Any], depth: int, count: list[int]) -> dict[str, Any]:
    names = _Names()
    props: dict[str, Any] = {}
    for label, value in example.items():
        name, aliases = names.make(str(label))
        node = _infer(value, depth, count)
        if aliases:
            node["x-omniocr"] = {"aliases": aliases}
        props[name] = node
    return {"type": "object", "additionalProperties": False, "properties": props, "required": []}


def _finish(
    title: str, root: dict[str, Any], origin: dict[str, Any]
) -> tuple[CompiledSchema, dict[str, Any]]:
    doc = {
        "$schema": DIALECT,
        "$id": f"urn:omniocr:draft:{origin['input_sha256'][:16]}",
        "title": title,
        **root,
    }
    return compile_schema(doc), {**origin, "generator": GENERATOR}


def from_example(title: str, example: Any) -> tuple[CompiledSchema, dict[str, Any]]:
    if not isinstance(example, dict) or not example:
        raise DraftError("example must be a non-empty JSON object")
    digest = hashlib.sha256(canonical(example)).hexdigest()
    return _finish(title, _object(example, 0, [0]), {"kind": "example_json", "input_sha256": digest})


def from_field_names(title: str, labels: list[str]) -> tuple[CompiledSchema, dict[str, Any]]:
    if not labels or len(labels) > MAX_FIELDS or not all(isinstance(x, str) and x.strip() for x in labels):
        raise DraftError(f"labels must be 1..{MAX_FIELDS} non-empty strings")
    names = _Names()
    props = {}
    for label in labels:
        name, aliases = names.make(label)
        props[name] = _node("string", aliases)
    digest = hashlib.sha256(json.dumps(labels, ensure_ascii=False).encode()).hexdigest()
    root = {"type": "object", "additionalProperties": False, "properties": props, "required": []}
    return _finish(title, root, {"kind": "field_names", "input_sha256": digest})


_FORM_KIND = {
    "text": "string",
    "combobox": "string",
    "listbox": "string",
    "checkbox": "boolean",
    "radio": "string",
}


def from_acroform(title: str, pdf: Path) -> tuple[CompiledSchema, dict[str, Any]]:
    from omniocr.intake.sandbox import SandboxError, run_worker  # noqa: PLC0415

    try:
        out = run_worker(["acroform", str(pdf)])
    except SandboxError as exc:
        raise DraftError(f"acroform read failed: {exc.code}") from exc
    fields = [f for f in out.get("fields", []) if f.get("kind") in _FORM_KIND]
    if not fields:
        raise DraftError("the PDF has no AcroForm data fields")
    names = _Names()
    props: dict[str, Any] = {}
    for f in fields:
        label = str(f["name"]).rsplit(".", 1)[-1].split("[", 1)[0] or str(f["name"])
        name, aliases = names.make(label)
        props[name] = _node(_FORM_KIND[f["kind"]], aliases)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    root = {"type": "object", "additionalProperties": False, "properties": props, "required": []}
    return _finish(title, root, {"kind": "acroform", "input_sha256": digest, "fields_found": len(fields)})
