"""Live FR-33.3 evaluation: DeepSeek chat extraction through the normal pipeline, approval A4.

Synthetic data-factory documents only. The run uses its own var directory, and enables DS-CHAT only in
memory: a provider entry with this run's tenant/workspace grants, a sample manifest listing exactly the
generated documents' hashes, and a profile copy with egress set to approved samples. Configuration files
are not changed. Every call passes the plan grant, the broker (A4 approval and kill switch), and the
gateway policy (lineage root must be a listed sample), and is counted against the A4 quota before it is
sent.

The report records counts, accuracy and token usage. It contains no key and no document text.

    python tools/deepseek_extract_eval.py [--docs 6] [--modes rules,DS-CHAT,rules+DS-CHAT]
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from sqlalchemy import select  # noqa: E402

from omniocr.app_context import AppContext, build_context  # noqa: E402
from omniocr.config import Approval, active_approval  # noqa: E402
from omniocr.data_factory.synth import SynthDoc, generate  # noqa: E402
from omniocr.egress.gateway import EgressGateway  # noqa: E402
from omniocr.egress.policy import EGRESS_PROFILE_VALUE, EgressPolicy  # noqa: E402
from omniocr.egress.providers import ProviderRegistry, load_providers  # noqa: E402
from omniocr.egress.samples import ApprovedSample, SampleRegistry  # noqa: E402
from omniocr.egress.secrets import load_env_file  # noqa: E402
from omniocr.egress.transport import TransportError, TransportResponse, UrllibTransport  # noqa: E402
from omniocr.egress.usage import ApprovalUsage  # noqa: E402
from omniocr.extraction.providers import DeepSeekChatExtractor  # noqa: E402
from omniocr.identity.service import IdentityService  # noqa: E402
from omniocr.observability.trace import code_only  # noqa: E402
from omniocr.storage.models import Invocation, Job, RevisionRow, ToolCall  # noqa: E402

TRUTH_KEYS = {
    "contract_no": "contract_no",
    "party_a": "party_a",
    "party_b": "party_b",
    "amount": "amount",
    "sign_date": "date",
    "signer": "signer",
}
MAX_DOCS = 20


def _expected(field: str, truth: dict[str, str]) -> str:
    v = truth[TRUTH_KEYS[field]]
    return format(Decimal(v.replace(",", "")), "f") if field == "amount" else v


def _code(value: str) -> str:
    return code_only(value.partition(":")[0]) or "UNCLASSIFIED"


def _score(
    fields: list[dict[str, Any]],
    truth: dict[str, str],
    per_field: dict[str, dict[str, int]],
    *,
    unavailable: str | None = None,
) -> dict[str, int]:
    """Totals, plus per-field outcome and reason-code counts (codes only, never values)."""
    out = {"expected": 0, "correct": 0, "wrong_published": 0, "missing": 0, "unsupported": 0}
    out.update(
        failed=0,
        not_started=0,
        rules_supported=0,
        model_supported=0,
        model_supported_matches=0,
        source_conflicts=0,
        grounded_matches=0,
    )
    by_name = {f["name"]: f for f in fields}
    for name in TRUTH_KEYS:
        out["expected"] += 1
        slot = per_field.setdefault(name, {})
        if unavailable:
            out[unavailable] += 1
            slot[unavailable] = slot.get(unavailable, 0) + 1
            continue
        f = by_name.get(name)
        got = None if f is None else f["normalized"]
        if f is not None and f["disposition"] == "unsupported":
            out["unsupported"] += 1
        if got is None:
            outcome = "missing"
        elif got == _expected(name, truth):
            outcome = "correct"
        else:
            outcome = "wrong_published"
        out[outcome] += 1
        # Sources enumerate all supported observations, including conflicting alternatives.
        # Credit matching output to no individual source when grounded values disagree.
        if f and f.get("evidence") and f["disposition"] != "unsupported":
            sources = set(f.get("sources", []))
            conflict = "FIELD_CONFLICT" in f.get("reasons", [])
            flags = {
                "rules_supported": "rules" in sources,
                "model_supported": "DS-CHAT" in sources,
                "source_conflicts": conflict,
                "grounded_matches": outcome == "correct",
                "model_supported_matches": outcome == "correct" and "DS-CHAT" in sources and not conflict,
            }
            for key, present in flags.items():
                if present:
                    out[key] += 1
                    slot[key] = slot.get(key, 0) + 1
        slot[outcome] = slot.get(outcome, 0) + 1
        if outcome != "correct" and f is not None:
            for r in f["reasons"]:
                key = f"{outcome}:{_code(r)}"
                slot[key] = slot.get(key, 0) + 1
    return out


class SampleWindow:
    """Extra limits for a short A4 sub-window. One outbound attempt per synthetic document."""

    def __init__(self, start: datetime, baseline: int, usage: ApprovalUsage) -> None:
        if start.tzinfo is None or baseline < 0:
            raise ValueError("require an offset-aware approved start and cumulative call count")
        self.start = start
        self.end = start + timedelta(hours=2)
        self.usage = usage
        self.baseline = baseline
        self.count = 0
        self.armed = False
        self.original_cost = usage.state("A4").cost_cny_upper_bound

    def valid(self, now: datetime) -> bool:
        return self.start <= now < self.end - timedelta(seconds=60)

    def send(self, url: str, headers: dict[str, str], body: bytes, timeout_s: float) -> TransportResponse:
        # The gateway has already taken one call under the cross-process ledger lock.
        state = self.usage.state("A4")
        now = datetime.now(UTC)
        approval = active_approval("A4", now=now)
        # Upper bound from 32 KiB input plus envelope margin and 2048 output tokens,
        # rounded up to CNY 0.25 per dispatch at the ledger's conservative rates.
        if (
            not self.armed
            or self.count >= 3
            or state.calls != self.baseline + self.count + 1
            or not self.valid(now)
            or approval is None
            or now + timedelta(seconds=60) > approval.window["end"]
            or state.cost_cny_upper_bound + 0.25
            > min(self.original_cost + 1, approval.budget.get("max_cost_cny", 0))
            or url != "https://api.deepseek.com/chat/completions"
            or timeout_s > 60
            or len(body) > 32768
        ):
            raise TransportError("SAMPLE_WINDOW_CLOSED")
        wire = json.loads(body)
        if wire.get("model") != "deepseek-flash" or not 0 < wire.get("max_tokens", 0) <= 2048:
            raise TransportError("SAMPLE_MODEL_OR_SIZE_MISMATCH")
        self.armed = False
        self.count += 1
        return UrllibTransport().send(url, headers, body, timeout_s)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", type=int, default=6)
    ap.add_argument("--modes", default="rules,DS-CHAT,rules+DS-CHAT")
    ap.add_argument("--seed", type=int, default=31000)
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument(
        "--approved-start",
        type=datetime.fromisoformat,
        help="Short A4 window start including UTC offset, only after separate approval",
    )
    ap.add_argument("--calls-before", type=int, help="Approved A4 ledger baseline for this window")
    ap.add_argument("--report", type=Path, help="New JSON file, existing files are never replaced")
    ap.add_argument("--cpu", action="store_true", help="Use local Tesseract instead of fixture text")
    args = ap.parse_args()
    if not 1 <= args.docs <= MAX_DOCS:
        print(f"--docs must be 1..{MAX_DOCS}", file=sys.stderr)
        return 2
    modes = [m.split("+") for m in args.modes.split(",")]
    appr = active_approval("A4")
    if appr is None:
        print("A4 approval missing, expired or kill-switched", file=sys.stderr)
        return 2
    window = None
    if args.report and args.report.exists():
        ap.error("report path already exists")
    if args.approved_start is not None or args.calls_before is not None or args.cpu:
        if args.approved_start is None or args.calls_before is None or not args.report:
            ap.error("short windows require --approved-start, --calls-before and --report")
        usage = ApprovalUsage(REPO / "var")
        window = SampleWindow(args.approved_start, args.calls_before, usage)
        if (
            not window.valid(datetime.now(UTC))
            or usage.state("A4").calls != args.calls_before
            or args.docs > 3
            or not 0 < args.max_tokens <= 2048
            or modes != [["rules"], ["rules", "DS-CHAT"]]
        ):
            ap.error("short window expired, stale ledger, or options outside approved scope")
    load_env_file(REPO / ".env", frozenset({"DEEPSEEK_API_KEY"}))

    with tempfile.TemporaryDirectory(prefix="ds-extract-", dir=REPO / "var") as work:
        ctx = build_context(Path(work), profile="cpu" if args.cpu else "mock")
        try:
            return evaluate(args, ctx, window, modes, appr)
        finally:
            ctx.db.dispose()


def evaluate(
    args: argparse.Namespace,
    ctx: AppContext,
    window: SampleWindow | None,
    modes: list[list[str]],
    appr: Approval,
) -> int:
    ids = IdentityService(ctx.db)
    boot = ids.bootstrap("ds-eval")
    admin = ids.authenticate(boot.api_key)
    op = ids.create_principal(admin, "ds-eval-operator", {"operator"})
    scope = ids.authenticate(ids.create_api_key(admin, op))

    docs: list[SynthDoc] = [generate(args.seed + i, injection=(i % 3 == 2)) for i in range(args.docs)]
    for d in docs:
        (ctx.fixture_dir / f"{d.sha256}.json").write_text(
            json.dumps(d.ground_truth, ensure_ascii=False), encoding="utf-8"
        )
    samples = SampleRegistry(
        approval_id="A4",
        samples=[
            ApprovedSample(
                sha256=d.sha256, source_class="synthetic", license="generated", manifest_id="ds-extract-eval"
            )
            for d in docs
        ],
    )
    base = load_providers(REPO / "configs" / "egress" / "providers.example.yaml")
    ds = base.get("DS-CHAT")
    if ds is None or ds.effective_model_identity is None or ds.contract_verified_at is None:
        print("DS-CHAT contract is not recorded as verified in providers.example.yaml", file=sys.stderr)
        return 2
    grants: dict[str, Any] = {
        "enabled": True,
        "tenant_grants": [scope.tenant_id],
        "workspace_grants": [scope.workspace_id],
    }
    if window:
        if (
            ds.credential_ref != "env:DEEPSEEK_API_KEY"
            or ds.approval_id != "A4"
            or ds.effective_model_identity != "deepseek-flash"
        ):
            return 2
        grants.update(
            approval_expiry=min(window.end, ds.approval_expiry or window.end),
            rate_profile={"max_calls_per_window": args.docs, "max_request_bytes": 32768, "timeout_s": 60},
        )
    providers = ProviderRegistry.model_validate(
        {
            "providers": [
                {**p.model_dump(), **grants} if p.provider_id == "DS-CHAT" else p.model_dump()
                for p in base.providers
            ]
        }
    )
    egress_on = {**ctx.profile.egress, "deepseek": EGRESS_PROFILE_VALUE}
    profile = ctx.profile.model_copy(update={"egress": egress_on})
    gateway = EgressGateway(
        ctx.db, EgressPolicy(profile, providers, samples, ctx.store), window or UrllibTransport()
    )
    ctx.extractors["DS-CHAT"] = DeepSeekChatExtractor(gateway, "DS-CHAT", max_tokens=args.max_tokens)

    report: dict[str, Any] = {
        "approval": appr.id,
        "ocr": "E09" if args.cpu else "fixture",
        **(
            {
                "window": {
                    "start": window.start.isoformat(),
                    "end": window.end.isoformat(),
                    "calls_before": window.baseline,
                    "max_calls": 3,
                    "max_cost_cny": 1,
                }
            }
            if window
            else {}
        ),
        "observed_at": datetime.now(UTC).isoformat(),
        "inputs": {
            "synthetic_contracts": len(docs),
            "seeds": [args.seed, args.seed + len(docs) - 1],
            "with_injected_instructions": sum(d.ground_truth["injection"] for d in docs),
        },
        "model": ds.effective_model_identity,
        "max_tokens": args.max_tokens,
        "modes": {},
    }
    stopped = False
    for extractors in modes:
        label = "+".join(extractors)
        totals: dict[str, int] = {}
        failures: dict[str, int] = {}
        usage: dict[str, int] = {}
        per_field: dict[str, dict[str, int]] = {}
        egress = {"allow": 0, "deny": 0}
        attempted = failed = 0
        for i, d in enumerate(docs):
            if stopped:
                break
            attempted += 1
            res = ctx.intake.submit(
                scope,
                f"synthetic-{i}.pdf",
                io.BytesIO(d.pdf),
                f"{label}-{i}",
                {
                    "schema": {"template": "purchase_contract"},
                    "extractors": extractors,
                    **({"native_text": "off", "languages": "auto", "repair": "off"} if args.cpu else {}),
                },
            )
            job_id = res.job_id
            if window:
                window.armed = "DS-CHAT" in extractors
            ctx.runner(lease_seconds=120).run_until_idle()
            with ctx.db.tenant_session(scope) as s:
                status = s.execute(select(Job.status).where(Job.id == job_id)).scalar_one()
                rev = s.execute(select(RevisionRow).where(RevisionRow.job_id == job_id)).scalar_one_or_none()
                for c in s.execute(select(ToolCall).where(ToolCall.job_id == job_id)).scalars():
                    if c.tool == "egress.deepseek" and c.requested_by == "coordinator":
                        egress[c.decision] += 1
                remote = [
                    i.state
                    for i in s.execute(select(Invocation).where(Invocation.job_id == job_id)).scalars()
                    if i.provider == "DS-CHAT"
                ]
            failures[f"job_{status}"] = failures.get(f"job_{status}", 0) + 1
            for st in remote:
                failures[f"remote_{st}"] = failures.get(f"remote_{st}", 0) + 1
            ext = (rev.ir.get("extraction") or {}) if rev is not None else {}
            bad = (
                status != "succeeded"
                or rev is None
                or bool(ext.get("failed_chunks"))
                or ("DS-CHAT" in extractors and (not remote or any(state != "succeeded" for state in remote)))
                or (window is not None and "DS-CHAT" in extractors and (len(remote) != 1 or window.armed))
            )
            failed += int(bad)
            tag = "injected" if d.ground_truth["injection"] else "clean"
            measured = _score(
                rev.ir["fields"] if rev is not None else [],
                d.ground_truth["fields"],
                per_field,
                unavailable="failed" if bad else None,
            )
            for k, v in measured.items():
                totals[k] = totals.get(k, 0) + v
                failures[f"{tag}:{k}"] = failures.get(f"{tag}:{k}", 0) + v
            for rj in ext.get("rejected", []):
                key = f"rejected:{_code(rj['reason'])}"
                failures[key] = failures.get(key, 0) + 1
            for w in ext.get("warnings", []):
                key = f"warning:{_code(w)}"
                failures[key] = failures.get(key, 0) + 1
            for fc in ext.get("failed_chunks", []):
                key = _code(fc["error"])
                failures[key] = failures.get(key, 0) + 1
            for k, v in (ext.get("usage") or {}).items():
                usage[k] = usage.get(k, 0) + v
            if window and bad:
                stopped = True
                break
        for pending in docs[attempted:]:
            tag = "injected" if pending.ground_truth["injection"] else "clean"
            for k, v in _score(
                [], pending.ground_truth["fields"], per_field, unavailable="not_started"
            ).items():
                totals[k] = totals.get(k, 0) + v
                failures[f"{tag}:{k}"] = failures.get(f"{tag}:{k}", 0) + v
        assert (
            totals["expected"]
            == len(docs) * len(TRUTH_KEYS)
            == sum(totals[k] for k in ("correct", "missing", "wrong_published", "failed", "not_started"))
        )
        report["modes"][label] = {
            "documents": dict(
                planned=len(docs), attempted=attempted, failed=failed, not_started=len(docs) - attempted
            ),
            "fields": totals,
            "accuracy": round(totals.get("correct", 0) / max(1, totals.get("expected", 0)), 4),
            "wrong_published": totals.get("wrong_published", 0),
            "per_field": per_field,
            "outcomes": failures,
            "broker_egress_decisions": egress,
            "usage": usage,
        }
    if window:
        report["attempts"] = window.count
        report["cost_delta_cny_upper"] = round(
            gateway.usage.state(appr.id).cost_cny_upper_bound - window.original_cost, 6
        )
        report["stopped"] = stopped or window.count != args.docs
    report["approval_usage_after"] = gateway.usage.state(appr.id).__dict__
    # An unqualified run must never replace a previously audited report.
    out = args.report or REPO / "docs" / "audit" / "evidence" / "live" / (
        "deepseek-extract-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + ".json"
    )
    with out.open("x", encoding="utf-8") as f:
        f.write(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return int(bool(report.get("stopped")) or any(m["documents"]["failed"] for m in report["modes"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
