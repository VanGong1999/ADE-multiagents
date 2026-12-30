"""Health and circuit breaking per engine (FR-01.2).

Public states: configured / ready / degraded / open / disabled / unverified. Transient failures
(timeout, unavailable, 429/503) count towards opening; three in a row open the circuit. After an
exponential, jittered cool-down exactly one trial request is let through (half-open). Configuration
(4xx) and business errors never retry and do not open the circuit. Probes are only sent when the
provider offers a free probe; heavy inference is never used as a health check."""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field

from omniocr.engines.base import EngineError, EngineErrorCode, HealthState

Clock = Callable[[], float]


@dataclass
class BreakerPolicy:
    open_after: int = 3
    base_cooldown_s: float = 30.0
    max_cooldown_s: float = 600.0
    probe_interval_s: float = 60.0
    jitter_ratio: float = 0.1
    max_retries: int = 2


@dataclass
class Breaker:
    engine_id: str
    clock: Clock
    policy: BreakerPolicy = field(default_factory=BreakerPolicy)
    verified: bool = True
    rng: random.Random = field(default_factory=lambda: random.Random(0))
    state: HealthState = HealthState.CONFIGURED
    consecutive_transient: int = 0
    opened_count: int = 0
    reopen_at: float | None = None
    trial_in_flight: bool = False
    next_probe_at: float | None = None
    last_error: str | None = None

    def __post_init__(self) -> None:
        if not self.verified:
            self.state = HealthState.UNVERIFIED

    # -------------------------------------------------------------- dispatch decisions

    def routable_state(self) -> HealthState:
        """Side-effect-free view for routing: an open breaker whose cooldown elapsed (and has no trial
        in flight) is reported as degraded so the router may select it for the single half-open trial."""
        if self.state is HealthState.OPEN:
            assert self.reopen_at is not None
            if self.clock() >= self.reopen_at and not self.trial_in_flight:
                return HealthState.DEGRADED
        return self.state

    def allow(self) -> bool:
        """Whether one request may be sent now. In half-open, only a single trial is admitted."""
        if self.state in (HealthState.DISABLED, HealthState.UNVERIFIED):
            return False
        if self.state is HealthState.OPEN:
            assert self.reopen_at is not None
            if self.clock() < self.reopen_at or self.trial_in_flight:
                return False
            self.trial_in_flight = True
        return True

    def record_success(self) -> None:
        if self.state in (HealthState.DISABLED, HealthState.UNVERIFIED):
            return
        self.consecutive_transient = 0
        self.trial_in_flight = False
        self.reopen_at = None
        self.opened_count = 0
        self.state = HealthState.READY
        self.last_error = None

    def record_failure(self, err: EngineError) -> None:
        if self.state in (HealthState.DISABLED, HealthState.UNVERIFIED):
            return
        if not err.retryable:
            # configuration / business / malformed: the engine answered, so availability is fine;
            # the request itself is never retried (see retry_delay)
            self.record_success()
            self.last_error = err.code.value
            return
        self.last_error = err.code.value
        self.consecutive_transient += 1
        if self.state is HealthState.OPEN or self.consecutive_transient >= self.policy.open_after:
            self._open(err.retry_after_s)
        else:
            self.state = HealthState.DEGRADED

    def _open(self, retry_after_s: float | None = None) -> None:
        self.opened_count += 1
        cooldown = min(self.policy.max_cooldown_s, self.policy.base_cooldown_s * 2 ** (self.opened_count - 1))
        cooldown *= 1 + self.rng.uniform(0, self.policy.jitter_ratio)
        if retry_after_s is not None:
            cooldown = max(cooldown, retry_after_s)
        self.state = HealthState.OPEN
        self.trial_in_flight = False
        self.reopen_at = self.clock() + cooldown

    # -------------------------------------------------------------- admin

    def disable(self) -> None:
        self.state = HealthState.DISABLED

    def enable(self) -> None:
        if self.state is HealthState.DISABLED:
            self.state = HealthState.CONFIGURED if self.verified else HealthState.UNVERIFIED
            self.consecutive_transient = 0

    # -------------------------------------------------------------- retries and probes

    def retry_delay(self, err: EngineError, attempt: int, budget_left_s: float) -> float | None:
        """Delay before retry ``attempt`` (1-based) or None when no retry is allowed. Config/4xx and
        business errors never retry; Retry-After is honoured and must fit in the remaining budget."""
        if not err.retryable or attempt > self.policy.max_retries:
            return None
        delay = min(self.policy.max_cooldown_s, 1.0 * 2 ** (attempt - 1))
        delay *= 1 + self.rng.uniform(0, self.policy.jitter_ratio)
        if err.code is EngineErrorCode.RATE_LIMITED and err.retry_after_s is not None:
            delay = max(delay, err.retry_after_s)
        return delay if delay <= budget_left_s else None

    def probe_due(self, free_probe: bool) -> bool:
        if not free_probe or self.state in (HealthState.DISABLED, HealthState.UNVERIFIED):
            return False
        now = self.clock()
        if self.next_probe_at is None or now >= self.next_probe_at:
            jitter = self.rng.uniform(-self.policy.jitter_ratio, self.policy.jitter_ratio)
            self.next_probe_at = now + self.policy.probe_interval_s * (1 + jitter)
            return True
        return False


class BreakerBoard:
    """Per-process set of breakers; a missing engine is treated as unverified."""

    def __init__(self, clock: Clock, verified: set[str], policy: BreakerPolicy | None = None) -> None:
        self.clock = clock
        self.policy = policy or BreakerPolicy()
        self._b: dict[str, Breaker] = {}
        self._verified = verified

    def get(self, engine_id: str) -> Breaker:
        if engine_id not in self._b:
            self._b[engine_id] = Breaker(
                engine_id, self.clock, self.policy, verified=engine_id in self._verified
            )
        return self._b[engine_id]

    def states(self) -> dict[str, str]:
        return {k: v.state.value for k, v in sorted(self._b.items())}
