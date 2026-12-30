"""FR-16.1/16.3/16.6 and FR-32.3: controlled schema compilation, bounded patterns, semantics, diff."""

from __future__ import annotations

import copy
import time
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from omniocr.schema.compat import diff
from omniocr.schema.compiler import (
    DIALECT,
    MAX_DEPTH,
    SchemaError,
    check_pattern,
    compile_json,
    compile_schema,
    from_pydantic,
    to_pydantic,
)
from omniocr.schema.templates import TEMPLATES


def obj(props: dict[str, Any], required: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": props,
        "required": required or [],
        **kw,
    }


def test_all_templates_compile_and_export_standard_schema() -> None:
    assert set(TEMPLATES) == {
        "purchase_contract",
        "vat_invoice",
        "purchase_receipt",
        "certificate",
        "business_license",
        "red_header_notice",
    }
    for doc in TEMPLATES.values():
        s = compile_schema(doc)
        std = s.standard_schema()
        assert "x-omniocr" not in str(std)
        assert std["$schema"] == DIALECT
        assert compile_schema(std).digest != s.digest  # semantics are part of the identity
    inv = compile_schema(TEMPLATES["vat_invoice"]).by_path()
    assert inv["line_items[].amount"].array_path == "line_items"
    assert inv["line_items"].semantics.key == ("name", "amount")
    assert inv["total"].semantics.derivation == "sum"
    assert inv["tax_rate"].semantics.role == "rate" and inv["tax_amount"].semantics.role == "tax"
    assert "line_items[]" not in inv


def test_digest_is_canonical() -> None:
    a = obj({"x": {"type": "string"}, "y": {"type": "number"}})
    b = obj({"y": {"type": "number"}, "x": {"type": "string"}})
    assert compile_schema(a).digest == compile_schema(b).digest


@pytest.mark.parametrize(
    ("doc", "where", "needle"),
    [
        (obj({"a": {"$ref": "https://evil.example/s.json"}}), "/properties/a", "only local"),
        (obj({"a": {"$ref": "#/$defs/missing"}}), "/properties/a", "unknown $ref"),
        (
            {**obj({"a": {"$ref": "#/$defs/n"}}), "$defs": {"n": obj({"c": {"$ref": "#/$defs/n"}})}},
            "/properties/a/properties/c",
            "recursive",
        ),
        (obj({"a": {"type": "string", "oneOf": []}}), "/properties/a", "unsupported keywords"),
        (obj({"a": {"type": ["string", "number"]}}), "/properties/a", "unions"),
        (obj({"a": {"anyOf": [{"type": "string"}, {"type": "number"}]}}), "/properties/a", "nullable"),
        ({"type": "object", "properties": {"a": {"type": "string"}}}, "/", "additionalProperties"),
        (obj({"a": {"type": "string"}}, ["b"]), "/", "required names"),
        (obj({"a-b": {"type": "string"}}), "/properties/a-b", "property names"),
        (obj({"a": {"type": "string", "format": "uri"}}), "/properties/a", "format"),
        (obj({"a": {"type": "string", "enum": ["x", "x"]}}), "/properties/a", "enum"),
        (obj({"a": {"type": "string", "pattern": "(a+)+$"}}), "/properties/a/pattern", "nested"),
        (obj({"a": {"type": "string", "pattern": "(a|aa)*$"}}), "/properties/a/pattern", "alternation"),
        (obj({"a": {"type": "string", "pattern": r"(a)\1"}}), "/properties/a/pattern", "backreference"),
        (obj({"a": {"type": "string", "pattern": "(?=a)a"}}), "/properties/a/pattern", "lookaround"),
        (
            obj({"a": {"type": "string", "x-omniocr": {"normalizer": "eval"}}}),
            "/properties/a/x-omniocr",
            "normalizer",
        ),
        (
            obj({"a": {"type": "string", "x-omniocr": {"run": "rm -rf /"}}}),
            "/properties/a/x-omniocr",
            "unknown",
        ),
        (
            obj({"a": {"type": "string", "x-omniocr": {"derivation": "sum", "derived_from": ["b"]}}}),
            "/properties/a/x-omniocr",
            "numeric",
        ),
        (
            obj({"a": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}}),
            "/properties/a/items",
            "arrays of arrays",
        ),
        (
            obj(
                {
                    "a": {
                        "type": "array",
                        "x-omniocr": {"key": ["zz"]},
                        "items": obj({"b": {"type": "string"}}),
                    }
                }
            ),
            "/properties/a/x-omniocr/key",
            "unknown key",
        ),
        ({**obj({"a": {"type": "string"}}), "$id": "https://x.example/s"}, "/$id", "urn:omniocr"),
        (
            {**obj({"a": {"type": "string"}}), "$schema": "http://json-schema.org/draft-07/schema#"},
            "/$schema",
            "2020-12",
        ),
    ],
)
def test_rejections_carry_json_path(doc: dict[str, Any], where: str, needle: str) -> None:
    with pytest.raises(SchemaError) as exc:
        compile_schema(doc)
    assert exc.value.path == where, exc.value
    assert needle in exc.value.message


def test_cross_field_semantics_are_checked() -> None:
    num = {"type": "number"}
    bad_rel = obj({"a": {"type": "string", "x-omniocr": {"relations": [{"kind": "same_row", "with": "zz"}]}}})
    with pytest.raises(SchemaError, match="relation target"):
        compile_schema(bad_rel)
    bad_dep = obj(
        {
            "t": {**num, "x-omniocr": {"derivation": "sum", "derived_from": ["a", "s"]}},
            "a": num,
            "s": {"type": "string"},
        }
    )
    with pytest.raises(SchemaError, match="numeric sibling"):
        compile_schema(bad_dep)
    with pytest.raises(SchemaError, match="regions"):
        compile_schema(obj({"a": {"type": "string", "x-omniocr": {"regions": ["anywhere"]}}}))
    amt = compile_schema(TEMPLATES["vat_invoice"]).by_path()["line_items[].amount"].semantics
    assert amt.relations == (("same_row", "line_items[].name"),) and amt.regions == ("table_cell",)


def test_depth_size_and_duplicate_limits() -> None:
    node: dict[str, Any] = {"type": "string"}
    for _ in range(MAX_DEPTH + 1):
        node = obj({"n": node})
    with pytest.raises(SchemaError, match="nesting deeper"):
        compile_schema(node)
    with pytest.raises(SchemaError, match="larger than"):
        compile_schema(obj({f"f{i}": {"type": "string", "description": "x" * 400} for i in range(200)}))
    with pytest.raises(SchemaError, match="more than 300"):
        compile_schema(obj({f"f{i}": {"type": "string"} for i in range(301)}))
    with pytest.raises(SchemaError, match="duplicate key"):
        compile_json('{"type":"object","type":"object"}')
    with pytest.raises(SchemaError, match="non-finite"):
        compile_json(
            '{"type":"object","additionalProperties":false,"properties":{"a":{"type":"number",'
            '"maximum":NaN}}}'
        )


def test_ref_fan_out_is_bounded() -> None:
    defs = {"leaf": {"type": "string"}}
    doc = {**obj({f"f{i}": {"$ref": "#/$defs/leaf"} for i in range(250)}), "$defs": defs}
    with pytest.raises(SchemaError, match="too many"):
        compile_schema(doc)


def test_accepted_patterns_run_linearly_on_hostile_input() -> None:
    import re

    for p in (r"^\d{8,20}$", r"^[0-9A-Z]{18}$", r"^[A-Za-z0-9][A-Za-z0-9\-_/]{1,63}$", r"^(ab|cd)$"):
        check_pattern(p)
        t = time.perf_counter()
        re.match(p, "a" * 50_000 + "!")
        assert time.perf_counter() - t < 0.05


def test_pydantic_round_trip_and_value_model() -> None:
    class Line(BaseModel):
        name: str
        qty: int | None = None

    class Doc(BaseModel):
        no: str
        when: date
        lines: list[Line]
        extra: Line | None = None

    s = from_pydantic(Doc)
    paths = set(s.by_path())
    assert {"no", "when", "lines", "lines[].name", "lines[].qty", "extra", "extra.name"} <= paths
    assert s.by_path()["when"].type == "date"
    assert s.by_path()["extra"].nullable

    M = to_pydantic(compile_schema(TEMPLATES["vat_invoice"]))
    ok = M(invoice_no="12345678", total="113.00", line_items=[{"name": "A", "amount": "100"}])
    assert ok.total == Decimal("113.00")
    with pytest.raises(ValidationError):
        M(invoice_no="1", total="1", surprise="x")


def _with(doc: dict[str, Any], path: list[str], value: Any) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    cur = out
    for p in path[:-1]:
        cur = cur[p]
    if value is None:
        del cur[path[-1]]
    else:
        cur[path[-1]] = value
    return out


def test_semantic_diff_classifies_changes() -> None:
    base = TEMPLATES["purchase_contract"]
    a = compile_schema(base)
    assert not diff(a, a).changes

    def kinds(new: dict[str, Any]) -> dict[str, str]:
        return {c.kind: c.severity for c in diff(a, compile_schema(new)).changes}

    assert kinds(_with(base, ["properties", "amount", "x-omniocr", "unit"], "USD")) == {
        "unit_changed": "breaking"
    }
    renamed = _with(base, ["properties", "contract_no"], None)
    renamed["properties"]["contract_id"] = base["properties"]["contract_no"]
    renamed["required"] = ["contract_id", "amount"]
    assert kinds(renamed) == {"renamed": "breaking"}
    added = _with(base, ["properties", "memo"], {"type": "string"})
    assert kinds(added) == {"added_optional": "compatible"}
    added_req = _with(added, ["required"], ["contract_no", "amount", "memo"])
    assert kinds(added_req)["added_required"] == "breaking"
    assert kinds(_with(base, ["required"], ["contract_no"])) == {"required_changed": "compatible"}
    assert kinds(_with(base, ["properties", "sign_date", "format"], None)) == {"type_changed": "breaking"}
    email = _with(base, ["properties", "signer", "format"], "email")
    assert kinds(email) == {"format_changed": "breaking"}
    looser = _with(base, ["properties", "contract_no", "pattern"], None)
    assert kinds(looser) == {"pattern_changed": "compatible"}
    no_ev = _with(base, ["properties", "amount", "x-omniocr", "evidence_required"], False)
    assert kinds(no_ev) == {"evidence_required_changed": "breaking"}
    t = _with(base, ["properties", "amount", "type"], "string")
    assert kinds(t) == {"type_changed": "breaking"}


@pytest.mark.parametrize("step", [0, -1, float("inf"), float("nan")])
def test_requires_positive_finite_multiple(step):
    with pytest.raises(SchemaError, match="multipleOf"):
        compile_schema(obj({"price": {"type": "number", "multipleOf": step}}))
