"""Product/evaluator loops and controlled rollout (FR-31.4).

One approved experience case can lead to two independently versioned changes: a product change (skill,
schema, policy) judged by a fixed evaluator, and an evaluator change (rubric) re-scoring the same frozen
product outputs. A rollout changes exactly one side, is preregistered before any result, runs offline
first, and promotes only on a preregistered gate plus an approver who neither proposed nor ran it.
Shadow and canary stages need an approved data/budget window reference; without one they are BLOCKED.

Promotion replaces the active ref of that side; calibration records bound to the replaced ref become
stale (``acceptance_gate`` refuses them), and an authorized rollback restores the previous ref. The
ledger is append-only JSON lines; nothing here edits a skill, rubric or model."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

STAGES = ("offline", "shadow", "canary")
Side = Literal["product", "evaluator"]


class RolloutError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class RolloutPlan:
    rollout_id: str
    case_id: str
    side: Side
    baseline_ref: str  # e.g. product:skill.table@1
    candidate_ref: str
    fixed_ref: str  # the other side, held constant for both arms
    primary_metric: str
    min_delta: float  # candidate - baseline must be >= this (higher is better)
    protected_slices: tuple[str, ...]
    max_slice_regression: float
    proposer: str

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class ArmResult:
    product_ref: str
    evaluator_ref: str
    dataset_digest: str
    denominator: int
    primary: float
    slices: dict[str, float]


def _side_ref(ref: str) -> str:
    return ref.split(":", 1)[0]


class RolloutLedger:
    def __init__(self, path: Path, active: dict[str, str]) -> None:
        """``active`` is the initial ref per side, e.g. {"product": ..., "evaluator": ...}."""
        self.path = path
        self._initial = dict(active)

    def _entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def _append(self, entry: dict[str, Any]) -> dict[str, Any]:
        entry = {"at": datetime.now(UTC).isoformat(), **entry}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry

    def _of(self, rollout_id: str) -> list[dict[str, Any]]:
        return [e for e in self._entries() if e.get("rollout_id") == rollout_id]

    def plan(self, rollout_id: str) -> RolloutPlan:
        for e in self._of(rollout_id):
            if e["kind"] == "plan":
                body = {k: v for k, v in e["plan"].items()}
                body["protected_slices"] = tuple(body["protected_slices"])
                return RolloutPlan(**body)
        raise RolloutError("UNKNOWN_ROLLOUT", rollout_id)

    def active(self) -> dict[str, str]:
        refs = dict(self._initial)
        for e in self._entries():
            if e["kind"] in ("promote", "rollback"):
                refs[e["side"]] = e["ref"]
        return refs

    def register(self, plan: RolloutPlan) -> dict[str, Any]:
        if plan.side not in ("product", "evaluator"):
            raise RolloutError("SIDE_INVALID", plan.side)
        other = "evaluator" if plan.side == "product" else "product"
        if {_side_ref(plan.baseline_ref), _side_ref(plan.candidate_ref)} != {plan.side} or _side_ref(
            plan.fixed_ref
        ) != other:
            raise RolloutError("ONE_SIDE_ONLY", "a rollout changes exactly one of product or evaluator")
        if plan.baseline_ref == plan.candidate_ref:
            raise RolloutError("NO_CHANGE", plan.candidate_ref)
        if self.active().get(plan.side) != plan.baseline_ref:
            raise RolloutError("BASELINE_NOT_ACTIVE", plan.baseline_ref)
        for e in self._of(plan.rollout_id):
            if e["kind"] == "plan":
                if e["digest"] != plan.digest():
                    raise RolloutError("PLAN_IMMUTABLE", plan.rollout_id)
                return e
        return self._append(
            {"kind": "plan", "rollout_id": plan.rollout_id, "digest": plan.digest(), "plan": asdict(plan)}
        )

    def evaluate(
        self,
        rollout_id: str,
        stage: str,
        baseline: ArmResult,
        candidate: ArmResult,
        runner: str,
        window_ref: str | None = None,
    ) -> dict[str, Any]:
        plan = self.plan(rollout_id)
        if stage not in STAGES:
            raise RolloutError("STAGE_INVALID", stage)
        done = {e["stage"] for e in self._of(rollout_id) if e["kind"] == "result" and e["verdict"] == "pass"}
        if stage != "offline" and "offline" not in done:
            raise RolloutError("OFFLINE_FIRST", stage)
        if stage != "offline" and not window_ref:
            return self._append(
                {
                    "kind": "result",
                    "rollout_id": rollout_id,
                    "stage": stage,
                    "verdict": "blocked",
                    "runner": runner,
                    "reasons": ["no_approved_window"],
                }
            )
        reasons = _arm_reasons(plan, baseline, candidate)
        return self._append(
            {
                "kind": "result",
                "rollout_id": rollout_id,
                "stage": stage,
                "verdict": "fail" if reasons else "pass",
                "reasons": reasons,
                "runner": runner,
                "window_ref": window_ref,
                "baseline": asdict(baseline),
                "candidate": asdict(candidate),
            }
        )

    def approve(self, rollout_id: str, approver: str) -> dict[str, Any]:
        plan = self.plan(rollout_id)
        results = [e for e in self._of(rollout_id) if e["kind"] == "result"]
        if approver == plan.proposer or approver in {e["runner"] for e in results}:
            raise RolloutError("SELF_APPROVAL", approver)
        if not any(e["stage"] == "offline" and e["verdict"] == "pass" for e in results):
            raise RolloutError("GATE_NOT_PASSED", rollout_id)
        if any(e["verdict"] == "fail" for e in results):
            raise RolloutError("GATE_FAILED", rollout_id)
        return self._append({"kind": "approval", "rollout_id": rollout_id, "by": approver})

    def promote(self, rollout_id: str, actor: str) -> dict[str, Any]:
        plan = self.plan(rollout_id)
        if not any(e["kind"] == "approval" for e in self._of(rollout_id)):
            raise RolloutError("NOT_APPROVED", rollout_id)
        if self.active().get(plan.side) != plan.baseline_ref:
            raise RolloutError("BASELINE_NOT_ACTIVE", "another change was promoted meanwhile")
        return self._append(
            {
                "kind": "promote",
                "rollout_id": rollout_id,
                "side": plan.side,
                "ref": plan.candidate_ref,
                "replaced": plan.baseline_ref,
                "by": actor,
            }
        )

    def rollback(self, rollout_id: str, actor: str, approver: str, reason: str) -> dict[str, Any]:
        plan = self.plan(rollout_id)
        if not reason:
            raise RolloutError("REASON_REQUIRED", rollout_id)
        if approver == actor:
            raise RolloutError("SELF_APPROVAL", approver)
        if self.active().get(plan.side) != plan.candidate_ref:
            raise RolloutError("NOT_ACTIVE", plan.candidate_ref)
        return self._append(
            {
                "kind": "rollback",
                "rollout_id": rollout_id,
                "side": plan.side,
                "ref": plan.baseline_ref,
                "replaced": plan.candidate_ref,
                "by": actor,
                "approved_by": approver,
                "reason": reason,
            }
        )


def _arm_reasons(plan: RolloutPlan, base: ArmResult, cand: ArmResult) -> list[str]:
    reasons = []
    expect_base = (
        (plan.baseline_ref, plan.fixed_ref) if plan.side == "product" else (plan.fixed_ref, plan.baseline_ref)
    )
    expect_cand = (
        (plan.candidate_ref, plan.fixed_ref)
        if plan.side == "product"
        else (plan.fixed_ref, plan.candidate_ref)
    )
    if (base.product_ref, base.evaluator_ref) != expect_base or (
        cand.product_ref,
        cand.evaluator_ref,
    ) != expect_cand:
        reasons.append("arm_refs_do_not_match_plan")
    if base.dataset_digest != cand.dataset_digest:
        reasons.append("dataset_differs")
    if base.denominator != cand.denominator or base.denominator <= 0:
        reasons.append("denominator_mismatch")
    if cand.primary - base.primary < plan.min_delta:
        reasons.append(f"primary_below_target:{cand.primary - base.primary:.4f}<{plan.min_delta}")
    for sl in plan.protected_slices:
        if sl not in base.slices or sl not in cand.slices:
            reasons.append(f"slice_missing:{sl}")
        elif base.slices[sl] - cand.slices[sl] > plan.max_slice_regression:
            reasons.append(f"slice_regressed:{sl}")
    return reasons
