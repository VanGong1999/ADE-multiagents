"""FR-21.2#A: seeded reservation races.

Each seed draws a headroom, a set of contending workers, their unit sizes and duplicated refs; the workers
reserve simultaneously on real database transactions. Safety: the job never exceeds its budget and a ref
is reserved at most once. Liveness without releases: a rejected request really did not fit, so atomicity
is not bought by refusing work that could have run.
"""

from __future__ import annotations

import os
import random
import threading

import pytest
from sqlalchemy import select

from omniocr.data_factory.synth import generate
from omniocr.pipeline.queue import BudgetExceeded, _ledger, budget_outstanding, release, reserve
from omniocr.storage.models import Job

pytestmark = pytest.mark.integration

SEEDS = int(os.environ.get("OMNIOCR_RACE_SEEDS", "1000"))


def _round(app, job_id: str, rng: random.Random, seed: int, with_release: bool) -> None:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        headroom = rng.randint(0, 4)
        job.budget_units = budget_outstanding(s, job_id) + headroom
        budget = job.budget_units
    n = rng.randint(2, 6)
    reqs = []
    for i in range(n):
        ref = f"s{seed}-r{rng.randint(0, n - 1)}"  # duplicates on purpose
        reqs.append((i, ref, 1 + (sum(map(ord, ref)) % 3)))
    barrier = threading.Barrier(n)
    won: list[tuple[str, int]] = []
    lost: list[tuple[str, int]] = []
    errors: list[BaseException] = []

    def go(i: int, ref: str, units: int) -> None:
        try:
            barrier.wait()
            with app.ctx.db.tenant_session(app.a.scope) as s:
                job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
                reserve(s, job, ref, units)
                if with_release and i % 2:
                    release(s, job, ref)
            won.append((ref, units))
        except BudgetExceeded:
            lost.append((ref, units))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=go, args=r) for r in reqs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, (seed, errors)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        outstanding = budget_outstanding(s, job_id)
        led = _ledger(s, job_id)
    assert outstanding <= budget, seed
    for ref, _ in won:
        assert "reserve" in led[ref], seed
    if not with_release:
        for _, units in lost:
            assert outstanding + units > budget, (seed, "rejected a request that fit")


@pytest.mark.parametrize("with_release", [False, True], ids=["reserve_only", "with_release"])
def test_seeded_reservation_races(app_any, with_release) -> None:  # type: ignore[no-untyped-def]
    app = app_any
    job_id = ""
    for seed in range(SEEDS):
        if seed % 50 == 0:  # bounded ledger per job keeps each round O(1)
            job_id = app.submit(generate(3), f"seeds-{with_release}-{seed}").job_id
        _round(app, job_id, random.Random(seed * 2 + int(with_release)), seed, with_release)
