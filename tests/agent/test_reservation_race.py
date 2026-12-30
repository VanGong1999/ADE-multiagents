from __future__ import annotations

import threading

import pytest
from sqlalchemy import select

from omniocr.pipeline.queue import BudgetExceeded, budget_outstanding, reserve
from omniocr.storage.models import Job

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("round_", range(5))
def test_last_budget_unit_has_single_winner(app_any, synth, round_) -> None:
    app = app_any
    res = app.submit(synth, f"race-{round_}")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        job.budget_units = budget_outstanding(s, res.job_id) + 1
    barrier = threading.Barrier(8)
    wins: list[str] = []
    losses: list[str] = []

    def contend(i: int) -> None:
        barrier.wait()
        try:
            with app.ctx.db.tenant_session(app.a.scope) as s:
                job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
                reserve(s, job, f"last-unit-{i}", 1)
            wins.append(f"w{i}")
        except BudgetExceeded:
            losses.append(f"l{i}")

    threads = [threading.Thread(target=contend, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1 and len(losses) == 7
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert budget_outstanding(s, res.job_id) == job.budget_units
