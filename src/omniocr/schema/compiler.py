"""Controlled JSON Schema 2020-12 subset compiler (FR-16.1) with field semantics (FR-16.3).

Only a closed set of keywords is accepted; anything else is a compile error with its JSON path. Local
``$ref`` into ``$defs`` is expanded (remote refs, recursion and unbounded expansion are refused). Size,
depth, field-count, enum and regular-expression complexity are bounded so a schema cannot become a
denial-of-service vector. OmniOCR semantics live under ``x-omniocr`` and are kept apart from the
standard validation keywords, so ``standard_schema()`` always exports a plain 2020-12 document.

Nothing in a schema is ever executed: normalizers and derivations are names from an allowlist."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from omniocr.schema.semantics import FieldSemantics, parse_semantics

DIALECT = "https://json-schema.org/draft/2020-12/schema"
MAX_SCHEMA_BYTES = 64 * 1024
MAX_DEPTH = 6
MAX_FIELDS = 300
MAX_ENUM = 200
MAX_PATTERN_LEN = 200
MAX_STRING_LEN = 4000
MAX_ITEMS = 5000
MAX_REF_EXPANSIONS = 200

FieldType = Literal["string", "number", "integer", "boolean", "date", "object", "array"]

_COMMON = {"type", "title", "description", "x-omniocr", "$comment", "examples", "default"}
_ALLOWED: dict[str, set[str]] = {
    "object": _COMMON | {"properties", "required", "additionalProperties"},
    "array": _COMMON | {"items", "minItems", "maxItems"},
    "string": _COMMON | {"minLength", "maxLength", "pattern", "format", "enum"},
    "number": _COMMON | {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "enum"},
    "integer": _COMMON | {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "enum"},
    "boolean": _COMMON,
}
_ROOT_EXTRA = {"$schema", "$id", "$defs"}
_FORMATS = {"date": "date", "date-time": "string", "email": "string"}
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


class SchemaError(ValueError):
    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path or '/'}: {message}")
        self.path = path or "/"
        self.message = message


@dataclass(frozen=True)
class CompiledField:
    path: str  # e.g. "invoice_no", "line_items[].amount"
    name: str
    type: FieldType
    required: bool
    nullable: bool
    constraints: dict[str, Any]
    semantics: FieldSemantics
    title: str | None = None
    description: str | None = None

    @property
    def is_leaf(self) -> bool:
        return self.type not in ("object", "array") or self.constraints.get("scalar_items") is not None

    @property
    def array_path(self) -> str | None:
        """The enclosing array path for fields inside array items, else None."""
        i = self.path.rfind("[]")
        return self.path[:i] if i >= 0 else None


@dataclass
class CompiledSchema:
    digest: str
    fields: list[CompiledField]
    source: dict[str, Any]
    title: str | None = None
    warnings: list[str] = field(default_factory=list)

    def leaves(self) -> list[CompiledField]:
        return [
            f for f in self.fields if f.type not in ("object", "array") or "scalar_items" in f.constraints
        ]

    def by_path(self) -> dict[str, CompiledField]:
        return {f.path: f for f in self.fields}

    def arrays(self) -> list[CompiledField]:
        return [f for f in self.fields if f.type == "array"]

    def standard_schema(self) -> dict[str, Any]:
        out: dict[str, Any] = strip_extensions(self.source)
        return out


def canonical(doc: Any) -> bytes:
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def schema_digest(doc: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(doc)).hexdigest()


def strip_extensions(doc: Any) -> Any:
    if isinstance(doc, dict):
        return {k: strip_extensions(v) for k, v in doc.items() if not k.startswith("x-")}
    if isinstance(doc, list):
        return [strip_extensions(v) for v in doc]
    return doc


# ---------------------------------------------------------------- regex complexity


def check_pattern(pattern: str) -> None:
    """Refuse patterns that can backtrack super-linearly or that need features outside a safe subset:
    nested unbounded quantifiers, quantified alternations, backreferences and lookarounds."""
    if len(pattern) > MAX_PATTERN_LEN:
        raise ValueError(f"pattern longer than {MAX_PATTERN_LEN}")
    sre_parse: Any = importlib.import_module("re._parser")  # stdlib internal parser (3.11+)
    c: Any = importlib.import_module("re._constants")
    try:
        tree = sre_parse.parse(pattern)
    except re.error as exc:
        raise ValueError(f"invalid pattern: {exc}") from exc
    ASSERT, ASSERT_NOT, BRANCH, SUBPATTERN = c.ASSERT, c.ASSERT_NOT, c.BRANCH, c.SUBPATTERN
    GROUPREF, GROUPREF_EXISTS, MAXREPEAT = c.GROUPREF, c.GROUPREF_EXISTS, c.MAXREPEAT
    MAX_REPEAT, MIN_REPEAT, POSSESSIVE_REPEAT = c.MAX_REPEAT, c.MIN_REPEAT, c.POSSESSIVE_REPEAT

    def has_branch(items: Any) -> bool:
        for op, av in items:
            if op == BRANCH:
                return True
            if op == SUBPATTERN and has_branch(av[-1]):
                return True
        return False

    def walk(items: Any, in_unbounded: bool, depth: int) -> None:
        if depth > 20:
            raise ValueError("pattern nesting too deep")
        for op, av in items:
            if op in (GROUPREF, GROUPREF_EXISTS):
                raise ValueError("backreferences are not allowed")
            if op in (ASSERT, ASSERT_NOT):
                raise ValueError("lookaround assertions are not allowed")
            if op in (MAX_REPEAT, MIN_REPEAT, POSSESSIVE_REPEAT):
                lo, hi, sub = av
                unbounded = hi == MAXREPEAT or hi > 50
                if unbounded and in_unbounded:
                    raise ValueError("nested unbounded quantifiers")
                if unbounded and has_branch(sub):
                    raise ValueError("quantified alternation")
                walk(sub, in_unbounded or unbounded, depth + 1)
            elif op == SUBPATTERN:
                walk(av[-1], in_unbounded, depth + 1)
            elif op == BRANCH:
                for b in av[1]:
                    walk(b, in_unbounded, depth + 1)

    walk(tree, False, 0)


# ---------------------------------------------------------------- compiler


class _Compiler:
    def __init__(self, root: dict[str, Any]) -> None:
        self.root = root
        self.defs = root.get("$defs") or {}
        self.fields: list[CompiledField] = []
        self.expansions = 0
        self.warnings: list[str] = []

    def resolve(
        self, node: dict[str, Any], path: str, stack: tuple[str, ...]
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        if "$ref" not in node:
            return node, stack
        ref = node["$ref"]
        if set(node) - {"$ref", "title", "description", "x-omniocr"}:
            raise SchemaError(path, "$ref cannot be combined with validation keywords")
        if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
            raise SchemaError(path, f"only local '#/$defs/<name>' references are allowed, got {ref!r}")
        name = ref[len("#/$defs/") :]
        if name in stack:
            raise SchemaError(path, f"recursive $ref {ref}")
        if name not in self.defs or not isinstance(self.defs[name], dict):
            raise SchemaError(path, f"unknown $ref {ref}")
        self.expansions += 1
        if self.expansions > MAX_REF_EXPANSIONS:
            raise SchemaError(path, "too many $ref expansions")
        target = dict(self.defs[name])
        for k in ("title", "description", "x-omniocr"):
            if k in node:
                target[k] = node[k]
        return self.resolve(target, path, (*stack, name))

    def node_type(self, node: dict[str, Any], path: str) -> tuple[str, bool, dict[str, Any]]:
        """Return (type, nullable, node); Pydantic's Optional[X] (anyOf [X, null]) is the one union."""
        if "anyOf" in node:
            opts = node["anyOf"]
            if (
                isinstance(opts, list)
                and len(opts) == 2
                and sum(1 for o in opts if isinstance(o, dict) and o.get("type") == "null") == 1
            ):
                other, _ = self.resolve(next(o for o in opts if o.get("type") != "null"), path, ())
                merged = {**{k: v for k, v in node.items() if k not in ("anyOf", "default")}, **other}
                t, _, n = self.node_type(merged, path)
                return t, True, n
            raise SchemaError(path, "anyOf is only supported as a nullable wrapper")
        tv = node.get("type")
        if isinstance(tv, list):
            non_null = [x for x in tv if x != "null"]
            if len(non_null) != 1 or len(tv) - len(non_null) > 1 or non_null[0] not in _ALLOWED:
                raise SchemaError(path, "type unions are not supported (only [T, 'null'])")
            return str(non_null[0]), True, node
        if tv not in _ALLOWED:
            raise SchemaError(path, f"unsupported or missing type {tv!r}")
        return str(tv), False, node

    def compile(
        self,
        node: dict[str, Any],
        path: str,
        jpath: str,
        depth: int,
        required: bool,
        stack: tuple[str, ...],
        emit: bool = True,
    ) -> None:
        if depth > MAX_DEPTH:
            raise SchemaError(jpath, f"nesting deeper than {MAX_DEPTH}")
        if not isinstance(node, dict):
            raise SchemaError(jpath, "schema node must be an object")
        node, stack = self.resolve(node, jpath, stack)
        t, nullable, node = self.node_type(node, jpath)
        allowed = _ALLOWED[t] | ({"anyOf"} if nullable else set())
        unknown = set(node) - allowed - ({"$schema", "$id", "$defs"} if depth == 0 else set())
        if unknown:
            raise SchemaError(jpath, f"unsupported keywords {sorted(unknown)}")
        try:
            sem = parse_semantics(node.get("x-omniocr"), t)
        except ValueError as exc:
            raise SchemaError(jpath + "/x-omniocr", str(exc)) from exc
        constraints: dict[str, Any] = {}
        ftype: FieldType = t  # type: ignore[assignment]
        if t == "string":
            fmt = node.get("format")
            if fmt is not None:
                if fmt not in _FORMATS:
                    raise SchemaError(jpath, f"unsupported format {fmt!r}")
                constraints["format"] = fmt
                if _FORMATS[fmt] == "date":
                    ftype = "date"
            for k in ("minLength", "maxLength"):
                if k in node:
                    v = node[k]
                    if not isinstance(v, int) or v < 0 or v > MAX_STRING_LEN:
                        raise SchemaError(jpath, f"{k} must be an integer within [0, {MAX_STRING_LEN}]")
                    constraints[k] = v
            constraints.setdefault("maxLength", MAX_STRING_LEN)
            if "pattern" in node:
                if not isinstance(node["pattern"], str):
                    raise SchemaError(jpath, "pattern must be a string")
                try:
                    check_pattern(node["pattern"])
                except ValueError as exc:
                    raise SchemaError(jpath + "/pattern", str(exc)) from exc
                constraints["pattern"] = node["pattern"]
        if t in ("number", "integer"):
            for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"):
                if k in node:
                    v = node[k]
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        raise SchemaError(jpath, f"{k} must be a number")
                    number = Decimal(str(v))
                    if not number.is_finite() or (k == "multipleOf" and number <= 0):
                        raise SchemaError(jpath + "/" + k, f"invalid {k} constraint")
                    constraints[k] = str(number)
        if "enum" in node:
            e = node["enum"]
            if (
                not isinstance(e, list)
                or not e
                or len(e) > MAX_ENUM
                or len({json.dumps(x) for x in e}) != len(e)
            ):
                raise SchemaError(jpath, f"enum must be a non-empty unique list of at most {MAX_ENUM}")
            constraints["enum"] = list(e)
        name = path.rsplit(".", 1)[-1].removesuffix("[]") if path else ""
        if path and emit:
            self.fields.append(
                CompiledField(
                    path,
                    name,
                    ftype,
                    required,
                    nullable,
                    constraints,
                    sem,
                    node.get("title") if isinstance(node.get("title"), str) else None,
                    node.get("description") if isinstance(node.get("description"), str) else None,
                )
            )
            if len(self.fields) > MAX_FIELDS:
                raise SchemaError(jpath, f"more than {MAX_FIELDS} fields")
        if t == "object":
            props = node.get("properties") or {}
            if not isinstance(props, dict):
                raise SchemaError(jpath, "properties must be an object")
            if node.get("additionalProperties") is not False:
                raise SchemaError(jpath, "additionalProperties must be false (closed objects)")
            req = node.get("required") or []
            if not isinstance(req, list) or not all(isinstance(r, str) for r in req):
                raise SchemaError(jpath, "required must be a list of names")
            missing = set(req) - set(props)
            if missing:
                raise SchemaError(jpath, f"required names not in properties: {sorted(missing)}")
            for pname, pnode in props.items():
                if not _NAME.match(pname):
                    raise SchemaError(
                        f"{jpath}/properties/{pname}", "property names must match [A-Za-z_][A-Za-z0-9_]*"
                    )
                child = f"{path}.{pname}" if path else pname
                self.compile(pnode, child, f"{jpath}/properties/{pname}", depth + 1, pname in req, stack)
        if t == "array":
            items = node.get("items")
            if not isinstance(items, dict):
                raise SchemaError(jpath, "items must be a single schema object (no tuple validation)")
            for k in ("minItems", "maxItems"):
                if k in node:
                    v = node[k]
                    if not isinstance(v, int) or v < 0 or v > MAX_ITEMS:
                        raise SchemaError(jpath, f"{k} must be within [0, {MAX_ITEMS}]")
                    self.fields[-1].constraints[k] = v
            self.fields[-1].constraints.setdefault("maxItems", MAX_ITEMS)
            arr = self.fields[-1]
            inner, _ = self.resolve(items, jpath + "/items", stack)
            it, _, _ = self.node_type(inner, jpath + "/items")
            if it == "array":
                raise SchemaError(jpath + "/items", "arrays of arrays are not supported")
            if it == "object":
                self.compile(items, f"{path}[]", jpath + "/items", depth + 1, True, stack, emit=False)
                leaf_names = {f.name for f in self.fields if f.path.startswith(f"{path}[].")}
                unknown_keys = set(sem.key) - leaf_names
                if unknown_keys:
                    raise SchemaError(jpath + "/x-omniocr/key", f"unknown key fields {sorted(unknown_keys)}")
            else:
                if sem.key:
                    raise SchemaError(jpath + "/x-omniocr/key", "key needs an array of objects")
                arr.constraints["scalar_items"] = it


def c_type(fields: list[CompiledField], path: str) -> str | None:
    return next((f.type for f in fields if f.path == path), None)


def compile_schema(doc: Any) -> CompiledSchema:
    if not isinstance(doc, dict):
        raise SchemaError("/", "schema must be a JSON object")
    raw = canonical(doc)
    if len(raw) > MAX_SCHEMA_BYTES:
        raise SchemaError("/", f"schema larger than {MAX_SCHEMA_BYTES} bytes")
    if "$schema" in doc and doc["$schema"] != DIALECT:
        raise SchemaError("/$schema", f"only {DIALECT} is supported")
    if "$id" in doc and not (isinstance(doc["$id"], str) and doc["$id"].startswith("urn:omniocr:")):
        raise SchemaError("/$id", "$id must be a local urn:omniocr: identifier (no remote resolution)")
    defs = doc.get("$defs") or {}
    if not isinstance(defs, dict):
        raise SchemaError("/$defs", "$defs must be an object")
    if doc.get("type") != "object":
        raise SchemaError("/", "root must be type object")
    c = _Compiler(doc)
    c.compile(doc, "", "", 0, True, ())
    if not c.fields:
        raise SchemaError("/", "schema declares no fields")
    paths = {f.path for f in c.fields}
    for f in c.fields:
        for _, other in f.semantics.relations:
            if other not in paths or other == f.path:
                raise SchemaError(f.path, f"relation target {other!r} is not another field")
        base = f.path.rsplit(".", 1)[0] + "." if "." in f.path else ""
        for dep in f.semantics.derived_from:
            target = base + dep
            if target not in paths or c_type(c.fields, target) not in ("number", "integer"):
                raise SchemaError(f.path, f"derived_from {dep!r} must name a numeric sibling field")
    return CompiledSchema(
        schema_digest(doc),
        c.fields,
        doc,
        doc.get("title") if isinstance(doc.get("title"), str) else None,
        c.warnings,
    )


def compile_json(text: str | bytes) -> CompiledSchema:
    if len(text) > MAX_SCHEMA_BYTES:
        raise SchemaError("/", f"schema larger than {MAX_SCHEMA_BYTES} bytes")

    def no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise SchemaError("/", f"duplicate key {k!r}")
            out[k] = v
        return out

    def no_constant(name: str) -> Any:
        raise SchemaError("/", f"non-finite number {name}")

    try:
        doc = json.loads(text, object_pairs_hook=no_dupes, parse_constant=no_constant)
    except json.JSONDecodeError as exc:
        raise SchemaError("/", f"invalid JSON: {exc.msg}") from exc
    return compile_schema(doc)


# ---------------------------------------------------------------- Pydantic interop


def from_pydantic(model: type[Any]) -> CompiledSchema:
    """Import a Pydantic model through its generated JSON Schema (no model code is executed later)."""
    doc = model.model_json_schema(mode="validation")
    doc = _close_objects(doc)
    doc["$schema"] = DIALECT
    return compile_schema(doc)


def _close_objects(doc: Any) -> Any:
    if isinstance(doc, dict):
        out = {k: _close_objects(v) for k, v in doc.items() if k not in ("default",)}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    if isinstance(doc, list):
        return [_close_objects(v) for v in doc]
    return doc


def to_pydantic(schema: CompiledSchema, name: str = "Extracted") -> type[Any]:
    """Build a Pydantic model for validating extracted values (Decimal for numbers, date for dates)."""
    from datetime import date as _date  # noqa: PLC0415

    from pydantic import ConfigDict, create_model  # noqa: PLC0415

    def build(prefix: str, mname: str) -> type[Any]:
        fields: dict[str, Any] = {}
        if prefix:
            direct = [f for f in schema.fields if f.path.rsplit(".", 1)[0] == prefix and f.path != prefix]
        else:
            direct = [f for f in schema.fields if "." not in f.path]
        for f in direct:
            py: Any
            if f.type == "object":
                py = build(f.path, f"{mname}_{f.name}")
            elif f.type == "array":
                item: Any = (
                    _SCALAR[f.constraints["scalar_items"]]
                    if "scalar_items" in f.constraints
                    else build(f"{f.path}[]", f"{mname}_{f.name}_item")
                )
                py = list[item]
            else:
                py = _SCALAR[f.type]
            if f.nullable or not f.required:
                py = py | None
            fields[f.name] = (py, ... if f.required and not f.nullable else None)
        model: type[Any] = create_model(mname, __config__=ConfigDict(extra="forbid"), **fields)
        return model

    _SCALAR: dict[str, Any] = {
        "string": str,
        "number": Decimal,
        "integer": int,
        "boolean": bool,
        "date": _date,
    }
    return build("", name)
