"""Local, pre-fusion routing. Never join two engines' partial readings into a match."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from omniocr.domain.ir import DocumentRevision
from omniocr.operations import template_route
from omniocr.schema.compiler import schema_digest

METHOD = "literal-pair-v1"


def clean(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).lower().split())


def validate(rules: Any) -> None:
    if not isinstance(rules, list) or not 1 <= len(rules) <= 6:
        raise ValueError
    seen = set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"terms", "schema"}:
            raise ValueError
        terms = rule["terms"]
        spec = rule["schema"]
        if (
            not isinstance(spec, dict)
            or set(spec) not in ({"template"}, {"name", "version"})
            or not isinstance(terms, list)
            or len(terms) != 2
            or not all(
                isinstance(x, str) and len(x) <= 48 and x.isprintable() and len(clean(x)) >= 2 for x in terms
            )
        ):
            raise ValueError
        first, second = sorted(map(clean, terms))
        if first in second or second in first or (first, second) in seen:
            raise ValueError
        seen.add((first, second))


class Vote(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    page_index: int = Field(ge=0)
    rules: list[int] = Field(max_length=6)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    method: Literal["literal-pair-v1"] = "literal-pair-v1"
    policy_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    label: str | None
    version: int | None
    digest: str | None
    reason: template_route.Reason | None
    pages: list[Vote]
    atoms: list[str] = Field(max_length=2)
    repeated_header: bool = False


def policy(opts: dict[str, Any]) -> str:
    rules = opts["body_rules"]
    pins = opts["body_pins"]
    validate(rules)
    if len(pins) != len(rules) or opts.get("body_method") != METHOD:
        raise ValueError
    for rule, pin in zip(rules, pins, strict=True):
        spec = rule["schema"]
        if (
            pin["digest"] != schema_digest(pin["document"])
            or (pin["source"] == "template" and spec != {"template": pin["name"]})
            or (pin["source"] == "registry" and spec != {"name": pin["name"], "version": pin["version"]})
            or pin["source"] not in ("registry", "template")
        ):
            raise ValueError
    data = json.dumps([METHOD, rules, [p["digest"] for p in pins]], sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


def votes(rules: list[dict[str, Any]], candidates: Iterable[tuple[int, str, str]]) -> list[Vote]:
    pairs = [tuple(map(clean, r["terms"])) for r in rules]
    masks: dict[tuple[int, str, int], int] = {}
    hits: dict[int, set[int]] = {}
    for page, engine, text in candidates:
        line = clean(text)
        for i, (a, b) in enumerate(pairs):
            key = (page, engine, i)
            mask = masks.get(key, 0) | int(a in line) | (2 if b in line else 0)
            if mask:
                masks[key] = mask
            if mask == 3:
                hits.setdefault(page, set()).add(i)
    return [Vote(page_index=p, rules=sorted(hits[p])) for p in sorted(hits)]


def first_read(opts: dict[str, Any], candidates: list[dict[str, Any]]) -> list[Vote]:
    return votes(opts["body_rules"], ((c["page_index"], c["engine_id"], c["text"]) for c in candidates))


def same_contract(texts: list[str], auto: template_route.TemplateRoute) -> bool:
    """Require one complete literal header on every page and one signed cover.

    Party registration data may resemble a licence. Only disregard that
    weak signal on a signature page, never a licence title or record marker.
    """
    if len(texts) < 2 or len(texts) != len(auto.pages):
        return False
    if not all(k in texts[0] for k in ("甲方", "乙方", "签订日期", "签订地点")):
        return False
    number = None
    for i, (text, vote) in enumerate(zip(texts, auto.pages, strict=True)):
        if (
            vote.page_index != i
            or vote.reason == "FAILED_PAGE"
            or set(vote.matches) - {"purchase_contract", "business_license"}
            or re.search(
                "营业执照|登记机关|营业期限|注册资本|发照日期|经营范围|成立日期|发票号码|开票日期|价税合计",
                text,
            )
            or (i and "签订地点" in text)
        ):
            return False
        if "business_license" in vote.matches and not (
            i > 0 and "签订日期" in text and "法定代表人" in text and "统一社会信用代码" in text
        ):
            return False
        codes = re.findall(r"(?:合同(?:编号|编码|号码?)|协议编号)[ \t]*[:：][ \t]*([^\s]+)", text)
        header = re.findall(
            r"(?m)^[ \t]*合同编号[ \t]*[:：][ \t]*([A-Za-z0-9_/-]{8,63})[ \t]*$",
            "\n".join(text.splitlines()[:8]),
        )
        if (
            len(header) != 1
            or codes != header
            or not re.search("[0-9]", header[0])
            or number is not None
            and header[0] != number
        ):
            return False
        number = header[0]
    return True


def decide(opts: dict[str, Any], rev: DocumentRevision, initial: list[Vote]) -> Decision:
    fingerprint = policy(opts)
    rules = opts["body_rules"]
    # Check the stored vote against the immutable first readings, then verify
    # both terms in the actual transcript. A losing engine cannot pick the schema.
    if initial != votes(rules, ((c.page_index, c.engine_id, c.text) for c in rev.candidates)):
        raise ValueError("changed classification")
    lines = [
        (p.page_index, a.atom_id, clean(a.text))
        for p in rev.pages
        for a in p.atoms
        if a.is_text_unit and a.text_span and not a.attributes.get("superseded_by")
    ]
    observed = votes(rules, ((page, "transcript", text) for page, _, text in lines))
    reason: template_route.Reason | None = None
    pin = None
    atoms: list[str] = []
    auto = template_route.decide(rev)
    repeated = False
    if (
        initial
        and initial[0].page_index == 0
        and all(v.rules == initial[0].rules for v in initial)
        and len(initial[0].rules) == 1
        and observed == initial
        and rules[initial[0].rules[0]]["schema"] == {"template": "purchase_contract"}
    ):
        pages = [
            "\n".join(
                a.text
                for a in p.atoms
                if a.is_text_unit and a.text_span and not a.attributes.get("superseded_by")
            )
            for p in rev.pages
        ]
        repeated = same_contract(pages, auto)
    if any(p.outcome != "ok" for p in rev.pages):
        reason = "FAILED_PAGE"
    elif any(len(p.rules) > 1 for p in initial) or observed != initial:
        reason = "AMBIGUOUS"
    elif not repeated and auto.reason in ("MULTIPLE_RECORDS", "MIXED_DOCUMENT", "AMBIGUOUS"):
        reason = auto.reason
    elif not repeated and len(initial) > 1:
        reason = "MIXED_DOCUMENT" if len({p.rules[0] for p in initial}) > 1 else "MULTIPLE_RECORDS"
    elif (
        not initial or initial[0].page_index != 0 or (len(rev.pages) > 1 and not auto.label and not repeated)
    ):
        reason = "NO_SIGNAL"
    else:
        idx = initial[0].rules[0]
        target = opts["body_pins"][idx]
        if target["source"] == "template" and auto.label and auto.label != target["name"]:
            reason = "AMBIGUOUS"
        else:
            pin = target
            atoms = [
                next(atom for page, atom, text in lines if page == 0 and clean(term) in text)
                for term in rules[idx]["terms"]
            ]
    return Decision(
        policy_sha256=fingerprint,
        reason=reason,
        pages=initial,
        atoms=atoms,
        repeated_header=repeated and pin is not None,
        label=pin["name"] if pin else None,
        version=pin["version"] if pin else None,
        digest=pin["digest"] if pin else None,
    )


def selected(opts: dict[str, Any], decision: Decision) -> dict[str, Any]:
    if decision.policy_sha256 != policy(opts):
        raise ValueError
    if not decision.label:
        return opts
    pin = opts["body_pins"][decision.pages[0].rules[0]]
    if (pin["name"], pin["version"], pin["digest"]) != (decision.label, decision.version, decision.digest):
        raise ValueError
    return {**opts, "schema": pin, "skills": {}, "memory": "off"}


def after_repair(opts: dict[str, Any], rev: DocumentRevision, original: Decision) -> Decision:
    """Re-anchor cues after line ids change. Repair may veto, never switch or promote a template."""
    if not original.label:
        return original
    current = votes(opts["body_rules"], ((c.page_index, c.engine_id, c.text) for c in rev.candidates))
    checked = decide(opts, rev, current)
    if (checked.pages, checked.label, checked.digest, checked.version) == (
        original.pages,
        original.label,
        original.digest,
        original.version,
    ):
        return checked
    return Decision(
        policy_sha256=original.policy_sha256,
        label=None,
        digest=None,
        version=None,
        pages=original.pages,
        atoms=[],
        reason=checked.reason or "AMBIGUOUS",
    )
