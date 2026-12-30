"""Default-deny egress policy (FR-33.2). Decisions are computed before any network I/O."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from omniocr.config import REPO_ROOT, Profile, active_approval
from omniocr.domain.ids import TenantScope
from omniocr.egress.providers import ProviderEntry, ProviderRegistry
from omniocr.egress.samples import SampleRegistry
from omniocr.storage.artifacts import ArtifactIntegrityError, ArtifactStore
from omniocr.storage.repo import Repo

PRIVATE_CLASSES = {"internal", "customer", "restricted"}
EGRESS_PROFILE_VALUE = "approved_public_sample"


@dataclass(frozen=True)
class EgressRequest:
    provider_id: str
    path_id: str
    prompt_id: str
    input_artifact_ids: tuple[str, ...]
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EgressDecision:
    allowed: bool
    reasons: tuple[str, ...]
    provider: ProviderEntry | None
    input_shas: tuple[str, ...]


class EgressPolicy:
    def __init__(
        self,
        profile: Profile,
        providers: ProviderRegistry,
        samples: SampleRegistry,
        store: ArtifactStore,
        root: Path = REPO_ROOT,
    ) -> None:
        self.profile = profile
        self.providers = providers
        self.samples = samples
        self.store = store
        self.root = root

    def decide(
        self, s: Session, scope: TenantScope, req: EgressRequest, now: datetime | None = None
    ) -> EgressDecision:
        now = now or datetime.now(UTC)
        reasons: list[str] = []
        if self.profile.egress.get("deepseek") != EGRESS_PROFILE_VALUE:
            reasons.append("profile_egress_disabled")
        provider = self.providers.get(req.provider_id)
        if provider is None:
            reasons.append("provider_unknown")
        else:
            reasons += self._provider_reasons(s, scope, provider, req, now)
        shas, lineage_reasons = self._lineage(Repo(s, scope), req.input_artifact_ids)
        reasons += lineage_reasons
        return EgressDecision(not reasons, tuple(dict.fromkeys(reasons)), provider, shas)

    def _provider_reasons(
        self, s: Session, scope: TenantScope, p: ProviderEntry, req: EgressRequest, now: datetime
    ) -> list[str]:
        r: list[str] = []
        if not p.enabled:
            r.append("provider_disabled")
        if p.contract_verified_at is None or p.effective_model_identity is None:
            r.append("contract_unverified")
        if p.kill_switch is None or (self.root / p.kill_switch).exists():
            r.append("kill_switch_engaged")
        approval = active_approval(p.approval_id, self.root, now) if p.approval_id else None
        if approval is None:
            r.append("approval_missing")
        if p.approval_expiry is not None and now > p.approval_expiry:
            r.append("approval_expired")
        if self.samples.approval_id is None or self.samples.approval_id != p.approval_id:
            r.append("sample_manifest_not_approved")
        if scope.tenant_id not in p.tenant_grants:
            r.append("tenant_not_granted")
        if scope.workspace_id not in p.workspace_grants:
            r.append("workspace_not_granted")
        if req.path_id not in p.allowed_path_ids:
            r.append("path_not_allowed")
        if req.prompt_id not in p.allowed_prompt_ids:
            r.append("prompt_not_allowed")
        if p.credential_ref is None:
            r.append("credential_ref_missing")
        return r

    def _lineage(self, repo: Repo, artifact_ids: tuple[str, ...]) -> tuple[tuple[str, ...], list[str]]:
        if not artifact_ids:
            return (), ["no_bound_inputs"]
        shas: list[str] = []
        reasons: list[str] = []
        for aid in artifact_ids:
            try:
                chain = self.store.lineage(repo, aid)
            except ArtifactIntegrityError:
                reasons.append("lineage_broken")
                continue
            shas.append(chain[0].sha256)
            if any(a.data_class in PRIVATE_CLASSES for a in chain):
                reasons.append("private_lineage")
            root = chain[-1]
            if self.samples.lookup(root.sha256) is None:
                reasons.append("lineage_root_not_approved_sample")
        return tuple(shas), reasons
