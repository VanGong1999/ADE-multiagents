"""FR-01.2: health states and circuit breaking, including a stateful property test."""

from __future__ import annotations

import hypothesis.strategies as st
from hypothesis import settings
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from omniocr.engines.base import EngineError, EngineErrorCode, HealthState
from omniocr.engines.health import Breaker, BreakerPolicy


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _b(**kw: object) -> tuple[Breaker, Clock]:
    c = Clock()
    return Breaker("E", c, BreakerPolicy(**kw)), c  # type: ignore[arg-type]


T = EngineError(EngineErrorCode.TIMEOUT)


def test_three_transient_failures_open_and_half_open_admits_one_trial() -> None:
    b, c = _b()
    assert b.state is HealthState.CONFIGURED
    for _ in range(2):
        assert b.allow()
        b.record_failure(T)
    assert b.state is HealthState.DEGRADED
    b.record_failure(T)
    assert b.state is HealthState.OPEN and not b.allow()
    assert b.reopen_at is not None
    c.t = b.reopen_at
    assert b.allow() and not b.allow()  # exactly one trial
    b.record_failure(T)
    first = b.reopen_at
    assert b.state is HealthState.OPEN and first is not None and first - c.t >= 60  # backoff doubled
    c.t = first
    assert b.allow()
    b.record_success()
    assert b.state is HealthState.READY and b.allow() and b.allow()


def test_config_and_business_errors_never_retry_and_do_not_open() -> None:
    b, _ = _b()
    for code in (EngineErrorCode.CONFIG, EngineErrorCode.BUSINESS, EngineErrorCode.MALFORMED):
        for _ in range(5):
            b.record_failure(EngineError(code))
        assert b.state is HealthState.READY
        assert b.retry_delay(EngineError(code), 1, 1e9) is None


def test_retry_after_is_honoured_within_budget_only() -> None:
    b, _ = _b()
    e = EngineError(EngineErrorCode.RATE_LIMITED, retry_after_s=20)
    assert (d := b.retry_delay(e, 1, 30)) is not None and d >= 20
    assert b.retry_delay(e, 1, 10) is None
    assert b.retry_delay(T, 3, 1e9) is None  # max retries


def test_open_respects_retry_after_from_server() -> None:
    b, c = _b(open_after=1)
    b.record_failure(EngineError(EngineErrorCode.RATE_LIMITED, retry_after_s=500))
    assert b.reopen_at is not None and b.reopen_at - c.t >= 500


def test_unverified_and_disabled_never_dispatch() -> None:
    c = Clock()
    u = Breaker("E01", c, verified=False)
    assert u.state is HealthState.UNVERIFIED and not u.allow()
    u.record_success()
    assert u.state is HealthState.UNVERIFIED
    b, _ = _b()
    b.disable()
    assert not b.allow()
    b.enable()
    assert b.allow()


def test_probes_only_when_free_and_jittered_interval() -> None:
    b, c = _b()
    assert not b.probe_due(free_probe=False)
    assert b.probe_due(free_probe=True)
    assert not b.probe_due(free_probe=True)
    assert b.next_probe_at is not None and 54 <= b.next_probe_at <= 66
    c.t = b.next_probe_at
    assert b.probe_due(free_probe=True)


class BreakerMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.clock = Clock()
        self.b = Breaker("E", self.clock)
        self.trials_this_window = 0
        self.window: float | None = None

    @rule(code=st.sampled_from(list(EngineErrorCode)))
    def fail(self, code: EngineErrorCode) -> None:
        if self.b.allow():
            self._count_trial()
            self.b.record_failure(EngineError(code))

    @rule()
    def succeed(self) -> None:
        if self.b.allow():
            self._count_trial()
            self.b.record_success()

    @rule(dt=st.floats(min_value=0, max_value=1000))
    def tick(self, dt: float) -> None:
        self.clock.t += dt

    @precondition(lambda self: self.b.state is HealthState.OPEN)
    @rule()
    def poll(self) -> None:
        if self.b.allow():
            self._count_trial()

    def _count_trial(self) -> None:
        if self.b.state is HealthState.OPEN:
            if self.window != self.b.reopen_at:
                self.window, self.trials_this_window = self.b.reopen_at, 0
            self.trials_this_window += 1

    @invariant()
    def at_most_one_trial_per_open_window(self) -> None:
        assert self.trials_this_window <= 1

    @invariant()
    def open_has_a_future_or_due_reopen_time(self) -> None:
        if self.b.state is HealthState.OPEN:
            assert self.b.reopen_at is not None
        assert self.b.consecutive_transient >= 0

    @invariant()
    def cooldown_is_bounded(self) -> None:
        if self.b.state is HealthState.OPEN and self.b.reopen_at is not None:
            assert self.b.reopen_at - self.clock.t <= 600 * 1.1 + 1e-6


TestBreakerMachine = BreakerMachine.TestCase
TestBreakerMachine.settings = settings(max_examples=60, stateful_step_count=40, deadline=None)
