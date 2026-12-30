"""FR-17.4 bilingual address regression: house number, building and suite are verified per subfield; a
value present in the source but omitted counts as an error, an absent one stays missing, and sender and
recipient never borrow each other's evidence."""

from __future__ import annotations

import json
from typing import Any

from tests.unit.extraction_helpers import Builder, page_artifacts

from omniocr.domain.ids import TenantScope
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.grounding import GroundingContext, ground
from omniocr.extraction.parse import Proposal
from omniocr.extraction.providers import ProposeEnv, RulesProvider, ScriptedTextLLM
from omniocr.schema.compiler import compile_schema

ENV = ProposeEnv(TenantScope("ten_x", "ws_x", "pr_x", frozenset({"operator"})), lambda b: "art_ctx")


def _s(aliases: list[str], **kw: Any) -> dict[str, Any]:
    return {"type": "string", "x-omniocr": {"aliases": aliases, **kw}}


def _addr(aliases: list[str], role: str) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "x-omniocr": {"aliases": aliases, "role": role},
        "properties": {
            "house_no": _s(["门牌号", "House No."]),
            "building": _s(["楼栋", "Building"]),
            "suite": _s(["室号", "Suite"]),
        },
    }


SCHEMA = compile_schema(
    {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:omniocr:test:address",
        "title": "address_regression",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "sender": _addr(["发件人地址", "Sender address"], "sender"),
            "recipient": _addr(["收件人地址", "Recipient address"], "recipient"),
        },
        "required": [],
    }
)
LINES = [
    "发件人地址 Sender address",
    "门牌号 House No.：12 楼栋 Building：B 室号 Suite：301",
    "收件人地址 Recipient address",
    "门牌号 House No.：88 楼栋 Building：C",
]
TRUTH = {
    "sender.house_no": "12",
    "sender.building": "B",
    "sender.suite": "301",
    "recipient.house_no": "88",
    "recipient.building": "C",
    "recipient.suite": None,  # truly absent in the source
}


def _prop(path: str, value: str, atoms: tuple[str, ...]) -> Proposal:
    return Proposal("t", 0, path, path, None, value, atoms, None)


def test_subfields_are_grounded_to_their_own_address_block() -> None:
    rev = Builder([LINES]).build()
    g = GroundingContext.build(rev, page_artifacts(rev), SCHEMA)
    f = SCHEMA.by_path()
    assert ground(_prop("sender.house_no", "12", ("p0-l1",)), f["sender.house_no"], g).supported
    assert ground(_prop("recipient.house_no", "88", ("p0-l3",)), f["recipient.house_no"], g).supported
    stolen = ground(_prop("recipient.house_no", "12", ("p0-l1",)), f["recipient.house_no"], g)
    assert not stolen.supported, stolen.reasons
    crossed = ground(_prop("sender.suite", "88", ("p0-l3",)), f["sender.suite"], g)
    assert not crossed.supported, crossed.reasons
    wrong_part = ground(_prop("sender.building", "301", ("p0-l1",)), f["sender.building"], g)
    assert not wrong_part.supported, wrong_part.reasons


def _score(fields: list[dict[str, Any]]) -> dict[str, str]:
    by = {f["path"]: f for f in fields}
    out = {}
    for path, want in TRUTH.items():
        got = by.get(path, {}).get("normalized")
        if want is None:
            out[path] = "kept_missing" if got is None else "fabricated"
        else:
            out[path] = "correct" if got == want else "omitted" if got is None else "wrong"
    return out


def test_engine_scores_omissions_as_errors_and_keeps_absent_fields_missing() -> None:
    rev = Builder([LINES]).build()

    def respond(prompt: str, ch: Any, focus: tuple[str, ...]) -> bytes:
        return json.dumps(
            {
                "fields": [
                    {"path": "sender.house_no", "value": "12", "atoms": ["p0-l1"]},
                    {"path": "sender.building", "value": "B", "atoms": ["p0-l1"]},
                    # sender.suite omitted although present -> must count as an error, not as missing
                    {"path": "recipient.house_no", "value": "88", "atoms": ["p0-l3"]},
                    {"path": "recipient.building", "value": "C", "atoms": ["p0-l3"]},
                    {"path": "recipient.suite", "value": "301", "atoms": ["p0-l1"]},  # borrowed from sender
                ]
            }
        ).encode()

    out = ExtractionEngine(SCHEMA, [ScriptedTextLLM(respond)]).run(rev, page_artifacts(rev), ENV)
    score = _score(out.fields)
    assert score["sender.suite"] == "omitted"
    assert score["recipient.suite"] == "kept_missing"
    assert {p: s for p, s in score.items() if p not in ("sender.suite", "recipient.suite")} == {
        "sender.house_no": "correct",
        "sender.building": "correct",
        "recipient.house_no": "correct",
        "recipient.building": "correct",
    }
    suite = next(f for f in out.fields if f["path"] == "recipient.suite")
    assert suite["disposition"] in ("unsupported", "missing") and suite["normalized"] is None

    rules = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    assert _score(rules.fields)["recipient.suite"] == "kept_missing"
