"""Egress gateway: decide, record, then (only if allowed) resolve the credential and send.

Every attempt leaves an audit row with sanitized metadata only: provider, path id, reasons, input hashes
and status. No payload content, no credential and no provider reasoning is stored or logged.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from omniocr.config import active_approval
from omniocr.domain.ids import TenantScope, new_id
from omniocr.egress.policy import EgressDecision, EgressPolicy, EgressRequest
from omniocr.egress.providers import ProviderEntry
from omniocr.egress.secrets import SecretRef, SecretUnavailable, redact
from omniocr.egress.transport import Transport, TransportError, TransportResponse, TransportTimeout
from omniocr.egress.usage import ApprovalUsage, BudgetExhausted
from omniocr.pipeline.kill_switch import KillSwitches
from omniocr.storage.db import Database
from omniocr.storage.models import AuditEvent, EgressQuota
from omniocr.storage.repo import Repo

BodyBuilder = Callable[[list[bytes], dict[str, Any]], tuple[bytes, str]]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class EgressDenied(PermissionError):
    def __init__(self, reasons: tuple[str, ...]) -> None:
        super().__init__(",".join(reasons))
        self.reasons = reasons


class UnknownDelivery(RuntimeError):
    """The request may have reached the provider; it must not be blindly resent."""


@dataclass(frozen=True)
class EgressResult:
    status: int
    body: bytes
    decision: EgressDecision


class EgressGateway:
    def __init__(self, db: Database, policy: EgressPolicy, transport: Transport) -> None:
        self.db = db
        self.policy = policy
        self.transport = transport
        self.usage = ApprovalUsage(policy.root / "var")

    def _audit(self, scope: TenantScope, action: str, target: str, data: dict[str, Any]) -> None:
        with self.db.tenant_session(scope) as s:
            Repo(s, scope).add(
                AuditEvent(
                    id=new_id("aud"),
                    tenant_id=scope.tenant_id,
                    actor=scope.principal_id,
                    action=action,
                    target=target,
                    data=data,
                )
            )

    def _consume_quota(self, provider: ProviderEntry) -> bool:
        """Atomically take one call from the approval window; never refunded once a send may happen."""
        approval = active_approval(provider.approval_id, self.policy.root) if provider.approval_id else None
        if approval is None or "start" not in approval.window:
            return False
        limit = min(provider.rate_profile.max_calls_per_window, int(approval.budget.get("max_calls", 0)))
        start = approval.window["start"].astimezone(UTC)
        for _ in range(2):
            try:
                with self.db.system_session() as s:
                    row = s.execute(
                        select(EgressQuota).where(EgressQuota.approval_id == approval.id).with_for_update()
                    ).scalar_one_or_none()
                    if row is None:
                        row = EgressQuota(approval_id=approval.id, window_start=start, used=0)
                        s.add(row)
                        s.flush()
                    elif _aware(row.window_start) != start:
                        row.window_start, row.used = start, 0
                    if row.used >= limit:
                        return False
                    try:
                        self.usage.consume_call(approval, provider.provider_id)
                    except BudgetExhausted:
                        return False
                    row.used += 1
                    return True
            except IntegrityError:
                continue
        return False

    def record_usage(self, provider: ProviderEntry, prompt_tokens: int, completion_tokens: int) -> None:
        if provider.approval_id:
            self.usage.record_tokens(provider.approval_id, prompt_tokens, completion_tokens)

    def call(
        self,
        scope: TenantScope,
        req: EgressRequest,
        build: BodyBuilder,
        *,
        on_send: Callable[[bytes], None] | None = None,
    ) -> EgressResult:
        with self.db.tenant_session(scope) as s:
            decision = self.policy.decide(s, scope, req)
            inputs: list[bytes] = []
            if decision.allowed:
                repo = Repo(s, scope)
                for aid in req.input_artifact_ids:
                    _, data = self.policy.store.read(repo, aid, include_hidden=True)
                    inputs.append(data)
        meta: dict[str, Any] = {
            "path_id": req.path_id,
            "prompt_id": req.prompt_id,
            "input_shas": list(decision.input_shas),
            "provider_digest": decision.provider.digest if decision.provider else None,
        }
        if not decision.allowed:
            self._audit(scope, "egress.denied", req.provider_id, {**meta, "reasons": list(decision.reasons)})
            raise EgressDenied(decision.reasons)
        provider = decision.provider
        assert provider is not None and provider.allowed_origin and provider.credential_ref
        body, content_type = build(inputs, req.params)
        rp = provider.rate_profile
        if len(body) > rp.max_request_bytes:
            self._audit(scope, "egress.denied", req.provider_id, {**meta, "reasons": ["request_too_large"]})
            raise EgressDenied(("request_too_large",))
        if (
            provider.kill_switch is None
            or (self.policy.root / provider.kill_switch).exists()
            or KillSwitches(self.db).engaged("egress", req.provider_id, scope.tenant_id) is not None
        ):
            self._audit(scope, "egress.denied", req.provider_id, {**meta, "reasons": ["kill_switch_engaged"]})
            raise EgressDenied(("kill_switch_engaged",))
        try:
            secret = SecretRef(provider.credential_ref).resolve()
        except SecretUnavailable:
            denied = {**meta, "reasons": ["credential_unavailable"]}
            self._audit(scope, "egress.denied", req.provider_id, denied)
            raise EgressDenied(("credential_unavailable",)) from None
        if not self._consume_quota(provider):
            self._audit(scope, "egress.denied", req.provider_id, {**meta, "reasons": ["call_limit_reached"]})
            raise EgressDenied(("call_limit_reached",))
        url = provider.allowed_origin + provider.allowed_path_ids[req.path_id]
        token = secret.reveal()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": content_type}
        meta["wire_digest"] = hashlib.sha256(body).hexdigest()
        try:
            # The observer persists a receipt of the exact final body before the first transport byte.
            # A failed receipt write aborts dispatch; the credential never enters the callback.
            if on_send is not None:
                on_send(body)
            resp: TransportResponse = self.transport.send(url, headers, body, rp.timeout_s)
        except TransportTimeout:
            self._audit(scope, "egress.unknown_delivery", req.provider_id, meta)
            raise UnknownDelivery("timeout after send") from None
        except TransportError as exc:
            msg = redact(str(exc).replace(token, "[REDACTED]"))[:200]
            self._audit(scope, "egress.failed", req.provider_id, {**meta, "error": msg})
            raise TransportError(msg) from None
        finally:
            del headers, secret
        if token.encode() in resp.body:
            del token
            self._audit(
                scope, "egress.failed", req.provider_id, {**meta, "error": "response_echoed_credential"}
            )
            raise TransportError("response_echoed_credential")
        del token
        self._audit(scope, "egress.sent", req.provider_id, {**meta, "status": resp.status})
        return EgressResult(resp.status, resp.body, decision)
