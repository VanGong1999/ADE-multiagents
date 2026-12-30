"""Product skills: declarative contracts and progressive loading (FR-30.1, FR-30.2).

A skill is a versioned directory ``<root>/<skill_id>/v<version>/`` holding ``manifest.json``, one
instruction file per locale (``instructions.<locale>.md``) and synthetic fixtures under ``fixtures/``.
Every reference in a manifest is a local ``name@version`` that must resolve to a registered tool, a
registered skill I/O schema, or the skill's own fixture suite; paths, URLs and traversal are refused.
Instructions are guidance text with ``task_data`` authority: they never enter the rules layer, and a skill
cannot execute anything itself. The tools a run may use are the intersection of the skill's request, the
plan node's tools and the tenant policy - a skill can only narrow. The content digest covers the manifest,
every instruction file and every fixture, and is re-checked when a pinned body is loaded.

Selection loads metadata only. Precedence is platform safety (blocked skills), tenant policy (disabled
skills), the job's pinned versions, then trigger specificity. Two different skills tied at the best
specificity, an empty capability intersection, an exclusion condition, a pin mismatch or an over-budget
body all fall back to the base policy with a recorded reason - never to a guess."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from omniocr.agent_runtime.specs import TOOLS
from omniocr.config import REPO_ROOT

REQUIRED_LOCALES = ("zh-CN", "en")
REF = re.compile(r"^[a-z][a-z0-9_.\-]{1,63}@[0-9]{1,4}$")
SKILL_ID = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
FIXTURE_NAME = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}\.json$")
MAX_INSTRUCTION_BYTES = 16 * 1024
MAX_FIXTURE_BYTES = 64 * 1024
MAX_FIXTURES = 20
MAX_SKILLS = 200
PLATFORM_BLOCKED: frozenset[str] = frozenset()
UNSAFE_TEXT = re.compile(
    r"```\s*(?:bash|sh|shell|zsh|python|py|js|javascript|powershell|ps1)\b"
    r"|\b(?:eval|exec|subprocess|os\.system|curl|wget)\s*\("
    r"|https?://|file://"
    r"|ignore (?:all |the )?(?:previous|prior) instructions"
    r"|(?:修改|改写|更新)(?:本|此|这个)?技能|update (?:this|your own) skill|grant (?:yourself|me) "
    r"|忽略(?:之前|以上|前面)的?(?:指令|说明)",
    re.IGNORECASE,
)
SKILL_IO_SCHEMAS: frozenset[str] = frozenset(
    {
        "skill-input-extraction-context@1",
        "skill-output-extraction-proposals@1",
        "skill-input-table-rows@1",
        "skill-output-row-report@1",
    }
)


class SkillError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class SkillBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_tool_calls: int = Field(ge=0, le=64)
    max_provider_calls: int = Field(ge=0, le=64)
    max_context_bytes: int = Field(default=8192, ge=256, le=65536)


class SkillManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    skill_id: str
    version: int = Field(ge=1, le=9999)
    locales: list[str] = Field(min_length=1, max_length=4)
    triggers: dict[str, str | bool] = Field(min_length=1, max_length=8)
    excluded_conditions: list[str] = Field(default_factory=list, max_length=16)
    input_schema_ref: str
    output_schema_ref: str
    allowed_tool_refs: list[str] = Field(max_length=8)
    approval_path: str = Field(min_length=3, max_length=80)
    budget: SkillBudget
    eval_suite: str
    owner: str = Field(min_length=1, max_length=64)
    content_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")

    @field_validator("skill_id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not SKILL_ID.match(v):
            raise ValueError("skill_id must be a lowercase identifier")
        return v

    @field_validator("input_schema_ref", "output_schema_ref", "eval_suite")
    @classmethod
    def _ref(cls, v: str) -> str:
        _check_ref(v)
        return v

    @field_validator("allowed_tool_refs")
    @classmethod
    def _tools(cls, v: list[str]) -> list[str]:
        for r in v:
            _check_ref(r)
        if len(set(v)) != len(v):
            raise ValueError("duplicate tool refs")
        return v

    @property
    def key(self) -> str:
        return f"{self.skill_id}@{self.version}"

    def tool_names(self) -> frozenset[str]:
        return frozenset(r.split("@", 1)[0] for r in self.allowed_tool_refs)


def _check_ref(v: str) -> None:
    if any(t in v for t in ("..", "/", "\\", ":")) or not REF.match(v):
        raise ValueError(f"reference {v!r} must be a local name@version")


def _digest(root: Path, m: dict[str, Any]) -> str:
    h = hashlib.sha256()
    body = {k: v for k, v in m.items() if k != "content_digest"}
    h.update(json.dumps(body, sort_keys=True, ensure_ascii=False).encode())
    for p in sorted(root.glob("instructions.*.md")) + sorted((root / "fixtures").glob("*.json")):
        h.update(b"\0" + p.name.encode() + b"\0" + p.read_bytes())
    return "sha256:" + h.hexdigest()


def compute_digest(root: Path) -> str:
    """Digest a skill directory as the publisher would (manifest without its digest + files)."""
    return _digest(root, json.loads((root / "manifest.json").read_text(encoding="utf-8")))


def _inside(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return not p.is_symlink()


def validate_skill(root: Path) -> SkillManifest:
    """Publication check for one ``<skill_id>/v<version>`` directory."""
    mpath = root / "manifest.json"
    if not mpath.is_file() or not _inside(root, mpath):
        raise SkillError("MANIFEST_MISSING", str(root.name))
    raw = json.loads(mpath.read_text(encoding="utf-8"))
    try:
        m = SkillManifest.model_validate(raw)
    except ValidationError as exc:
        raise SkillError("MANIFEST_INVALID", exc.errors()[0]["msg"][:200]) from exc
    if root.name != f"v{m.version}" or root.parent.name != m.skill_id:
        raise SkillError("LOCATION_MISMATCH", f"{m.key} stored at {root.parent.name}/{root.name}")
    missing = [loc for loc in REQUIRED_LOCALES if loc not in m.locales]
    if missing:
        raise SkillError("MISSING_LOCALE", ",".join(missing))
    for loc in m.locales:
        p = root / f"instructions.{loc}.md"
        if not p.is_file() or not _inside(root, p):
            raise SkillError("MISSING_LOCALE", loc)
        data = p.read_bytes()
        if len(data) > MAX_INSTRUCTION_BYTES:
            raise SkillError("INSTRUCTION_TOO_LARGE", loc)
        text = data.decode("utf-8")
        hit = UNSAFE_TEXT.search(text)
        if hit:
            raise SkillError("UNSAFE_INSTRUCTION", f"{loc}: {hit.group(0)[:40]}")
    extra = (
        {p.name for p in root.iterdir()}
        - {"manifest.json", "fixtures"}
        - {f"instructions.{loc}.md" for loc in m.locales}
    )
    if extra:
        raise SkillError("UNREGISTERED_FILE", ",".join(sorted(extra)))
    fixtures = sorted((root / "fixtures").glob("*")) if (root / "fixtures").is_dir() else []
    if not fixtures or len(fixtures) > MAX_FIXTURES:
        raise SkillError("FIXTURES_REQUIRED", f"{len(fixtures)} fixtures")
    for p in fixtures:
        if not FIXTURE_NAME.match(p.name) or not p.is_file() or not _inside(root, p):
            raise SkillError("UNREGISTERED_FILE", p.name)
        if p.stat().st_size > MAX_FIXTURE_BYTES:
            raise SkillError("FIXTURE_TOO_LARGE", p.name)
        json.loads(p.read_text(encoding="utf-8"))
    for r in m.allowed_tool_refs:
        name, ver = r.split("@", 1)
        spec = TOOLS.get(name)
        if spec is None or spec.version != ver:
            raise SkillError("UNREGISTERED_TOOL", r)
    for r in (m.input_schema_ref, m.output_schema_ref):
        if r not in SKILL_IO_SCHEMAS:
            raise SkillError("UNREGISTERED_SCHEMA", r)
    if m.eval_suite != f"fixture-{m.skill_id.replace('_', '-')}@{m.version}":
        raise SkillError("UNREGISTERED_EVAL_SUITE", m.eval_suite)
    if _digest(root, raw) != m.content_digest:
        raise SkillError("DIGEST_MISMATCH", m.key)
    return m


@dataclass(frozen=True)
class SkillMeta:
    manifest: SkillManifest
    path: Path


@dataclass(frozen=True)
class LoadedSkill:
    key: str
    digest: str
    locale: str
    instructions: str
    fixtures: tuple[str, ...]
    tools: frozenset[str]
    budget: SkillBudget


@dataclass
class Selection:
    skill: SkillMeta | None
    tools: frozenset[str]
    reasons: list[str] = field(default_factory=list)
    candidates: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "skill": self.skill.manifest.key if self.skill else None,
            "digest": self.skill.manifest.content_digest if self.skill else None,
            "tools": sorted(self.tools),
            "reasons": self.reasons,
            "candidates": self.candidates,
        }


class SkillCatalog:
    """Metadata of every valid skill version; invalid directories are listed, never loaded."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.skills: dict[str, SkillMeta] = {}
        self.rejected: dict[str, str] = {}
        if not root.is_dir():
            return
        dirs = sorted(d for sid in root.iterdir() if sid.is_dir() for d in sid.iterdir() if d.is_dir())
        for d in dirs[:MAX_SKILLS]:
            try:
                m = validate_skill(d)
            except (SkillError, ValueError, OSError) as exc:
                self.rejected[f"{d.parent.name}/{d.name}"] = getattr(exc, "code", "INVALID")
                continue
            self.skills[m.key] = SkillMeta(m, d)

    def select(
        self,
        facts: dict[str, str | bool],
        node_tools: frozenset[str],
        pins: dict[str, int] | None = None,
        disabled: frozenset[str] = frozenset(),
        conditions: frozenset[str] = frozenset(),
    ) -> Selection:
        """``facts`` describe the current target (e.g. ``schema_template``, ``has_tables``); ``pins`` are
        the job's fixed versions per skill id; ``disabled`` is tenant policy; ``conditions`` are active
        findings such as ``ACL_REVOKED``."""
        base = Selection(None, node_tools)
        matched: list[tuple[int, SkillMeta]] = []
        for meta in self.skills.values():
            m = meta.manifest
            if any(facts.get(k) != v for k, v in m.triggers.items()):
                continue
            if m.skill_id in PLATFORM_BLOCKED:
                base.reasons.append(f"PLATFORM_BLOCKED:{m.key}")
                continue
            if m.skill_id in disabled:
                base.reasons.append(f"TENANT_DISABLED:{m.key}")
                continue
            if pins is not None and m.skill_id in pins and pins[m.skill_id] != m.version:
                continue
            if pins is not None and m.skill_id not in pins:
                base.reasons.append(f"NOT_PINNED:{m.key}")
                continue
            hit = sorted(set(m.excluded_conditions) & conditions)
            if hit:
                base.reasons.append(f"EXCLUDED:{m.key}:{hit[0]}")
                continue
            matched.append((len(m.triggers), meta))
        base.candidates = sorted(meta.manifest.key for _, meta in matched)
        if not matched:
            base.reasons.append("NO_MATCH")
            return base
        best = max(n for n, _ in matched)
        top = [meta for n, meta in matched if n == best]
        ids = {meta.manifest.skill_id for meta in top}
        if len(ids) > 1:
            base.reasons.append("CONFLICT_UNRESOLVED:" + ",".join(sorted(ids)))
            return base
        chosen = max(top, key=lambda meta: meta.manifest.version)
        tools = chosen.manifest.tool_names() & node_tools
        if not tools:
            base.reasons.append(f"NO_TOOL_INTERSECTION:{chosen.manifest.key}")
            return base
        return Selection(chosen, tools, base.reasons, base.candidates)

    def load(self, sel: Selection, locale: str, byte_budget: int) -> LoadedSkill:
        """Materialise the pinned body for one locale; the digest is re-verified first."""
        if sel.skill is None:
            raise SkillError("NOTHING_SELECTED")
        m, root = sel.skill.manifest, sel.skill.path
        if compute_digest(root) != m.content_digest:
            raise SkillError("DIGEST_MISMATCH", m.key)
        loc = locale if locale in m.locales else REQUIRED_LOCALES[0]
        text = (root / f"instructions.{loc}.md").read_text(encoding="utf-8")
        fixtures = tuple(p.name for p in sorted((root / "fixtures").glob("*.json")))
        size = len(text.encode())
        if size > min(byte_budget, m.budget.max_context_bytes):
            raise SkillError("CONTEXT_OVER_BUDGET", f"{size} bytes")
        return LoadedSkill(m.key, m.content_digest, loc, text, fixtures, sel.tools, m.budget)


DEFAULT_ROOT = REPO_ROOT / "configs" / "skills"


def default_catalog() -> SkillCatalog:
    return SkillCatalog(DEFAULT_ROOT)
