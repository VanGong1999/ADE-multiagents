"""Entity mentions and candidate equivalence (FR-18.6).

Mentions come from extracted fields whose schema role names a party (buyer/seller/sender/recipient/...)
and from explicit identifiers in text (统一社会信用代码). Two mentions get a ``same_as`` candidate edge only
on hard evidence: the same identifier, or the same normalised name together with the same identifier.
Equal names without an identifier are not merged - two companies or devices may share a name - and are
listed as unresolved name collisions for review. No model is asked to decide identity."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import DocumentRevision

USCC = re.compile(r"(?<![0-9A-Z])[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}(?![0-9A-Z])")
PARTY_ROLES = {"buyer", "seller", "sender", "recipient", "issuer", "holder", "party", "payer", "payee"}


def norm_name(s: str) -> str:
    t = unicodedata.normalize("NFKC", s).lower().strip()
    t = re.sub(r"[\s,.()（）]+", " ", t).strip()
    return t


@dataclass(frozen=True)
class Mention:
    mention_id: str
    kind: str  # organization | identifier
    text: str
    name_key: str
    identifier: str | None
    atom_ids: tuple[str, ...]
    field_path: str | None = None
    role: str | None = None


@dataclass
class EntityResult:
    mentions: list[Mention] = field(default_factory=list)
    same_as: list[tuple[str, str, str]] = field(default_factory=list)  # (mention a, mention b, basis)
    name_collisions: list[tuple[str, str]] = field(default_factory=list)


def find_entities(
    rev: DocumentRevision, fields: list[dict[str, Any]], roles: dict[str, str | None]
) -> EntityResult:
    """``roles`` maps a field schema path to its semantic role."""
    res = EntityResult()
    ids_on_line: dict[str, str] = {}
    for p in rev.pages:
        for a in p.atoms:
            if a.kind == "line":
                m = USCC.search(a.text)
                if m:
                    ids_on_line[a.atom_id] = m.group(0)
                    res.mentions.append(
                        Mention(
                            f"m-id-{a.atom_id}",
                            "identifier",
                            m.group(0),
                            m.group(0),
                            m.group(0),
                            (a.atom_id,),
                        )
                    )
    for f in fields:
        role = roles.get(f.get("schema_path") or f["name"])
        if role not in PARTY_ROLES or not f.get("raw") or not f.get("evidence"):
            continue
        atoms = tuple(ev["atom_id"] for ev in f["evidence"])
        ident = next((ids_on_line[x] for x in atoms if x in ids_on_line), None)
        res.mentions.append(
            Mention(
                f"m-{f['name']}", "organization", f["raw"], norm_name(f["raw"]), ident, atoms, f["name"], role
            )
        )
    orgs = [m for m in res.mentions if m.kind == "organization"]
    for i, x in enumerate(orgs):
        for y in orgs[i + 1 :]:
            if x.identifier and x.identifier == y.identifier:
                res.same_as.append((x.mention_id, y.mention_id, "same_identifier"))
            elif x.name_key == y.name_key:
                res.name_collisions.append((x.mention_id, y.mention_id))
    idents = [mn for mn in res.mentions if mn.kind == "identifier"]
    for o in orgs:
        for idm in idents:
            if o.identifier == idm.identifier:
                res.same_as.append((o.mention_id, idm.mention_id, "identifier_on_same_line"))
    return res
