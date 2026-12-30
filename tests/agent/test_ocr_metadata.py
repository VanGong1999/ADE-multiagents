"""Metadata crossing the recognition, reconciliation and repair boundaries."""

import pytest
from sqlalchemy import select
from tests.agent.test_ocr_receipts import sample
from tests.conftest import App
from tests.integration.test_fr02_inputs import _result

from omniocr.agent_runtime.handoffs import InvalidHandoff, check_port
from omniocr.agent_runtime.ocr_receipts import check_observations, seal_observations
from omniocr.data_factory.invoice import generate_invoice
from omniocr.storage.models import RevisionRow, WorkItem


@pytest.mark.parametrize(
    "change",
    [
        "amount_digit_alerts",
        "table_cells",
        "dpi",
        "width_px",
        "scope",
        "invocation_id",
        "reused_invocation",
        "receipt_version",
        "empty",
    ],
)
def test_port_roundtrip_preserves_controls(change):
    render, engines, rows = sample()
    entry = engines["0"]["E02"]
    entry.update(table_cells=[("a", "b", 0, 1, 0, 1)], amount_digit_alerts=["b"], scope="mock")
    seal_observations(render, engines, rows)
    payload = check_port("recognize", dict(engines=engines, routes={}))
    parsed = payload["engines"]
    assert check_observations(render, parsed, rows[::-1]) == rows
    entry = parsed["0"]["E02"]
    if change == "empty":
        rows.clear()
        entry.pop("evidence_sha256")
        with pytest.raises(InvalidHandoff):
            check_port("recognize", payload)
    elif change in ("dpi", "width_px"):
        render["pages"][0][change] = 360
    else:
        entry[change] = [] if change in ("amount_digit_alerts", "table_cells") else "changed"
    with pytest.raises(InvalidHandoff):
        check_observations(render, parsed, rows)


@pytest.mark.integration
@pytest.mark.parametrize("corrupt", [False, True])
def test_modified_control_cannot_cross_worker_boundary(app: App, corrupt):
    job = app.submit(
        generate_invoice(7921 + int(corrupt), rows=3),
        "metadata-79",
        options={"schema": {"template": "vat_invoice"}},
        filename="invoice.pdf",
    )
    runner = app.ctx.runner()
    for _ in range(12):
        assert runner.run_once()
        with app.ctx.db.tenant_session(app.a.scope) as session:
            record = session.scalar(
                select(WorkItem).filter_by(job_id=job.job_id, stage="recognize", status="succeeded")
            )
            if record is None:
                continue
            assert record.result
            payload = record.result
            entries = payload["engines"]["0"]
            selected = next(k for k, v in entries.items() if v["status"] == "ok")
            entry = entries[selected]
            assert entry["receipt_version"] == 2
            if corrupt:
                changed = {**entry, "amount_digit_alerts": ["unobserved"]}
                record.result = {
                    **payload,
                    "engines": {**payload["engines"], "0": {**entries, selected: changed}},
                }
            break
    else:
        pytest.fail("no completed recognition")
    app.ctx.runner().run_until_idle()
    if not corrupt:
        assert _result(app, job.job_id, "reconcile")
    with app.ctx.db.tenant_session(app.a.scope) as session:
        node = session.scalar(select(WorkItem).filter_by(job_id=job.job_id, stage="reconcile"))
        assert node
        rev = session.scalar(select(RevisionRow).filter_by(job_id=job.job_id))
        if corrupt:
            assert node.status == "failed" and node.error_code == "INVALID_HANDOFF" and rev is None
        else:
            assert node.status == "succeeded" and rev is not None


def test_mineru_visual_regions_are_bound_to_ocr_receipt():
    from omniocr.engines.base import VisualRegion

    render = {"pages": [{"index": 0, "sha256": "a" * 64}]}
    stamp = VisualRegion(kind="stamp", box=(1, 2, 10, 20), seal_ocr="示例印章")
    attempt = {
        "engine": "E01",
        "status": "ok",
        "observations": 0,
        "visual_regions": [stamp.model_dump(mode="json")],
    }
    engines = {"0": {"E01": attempt}}
    seal_observations(render, engines, [])
    checked = check_port("recognize", {"engines": engines, "routes": {}})["engines"]
    assert check_observations(render, checked, []) == []
    checked["0"]["E01"]["visual_regions"][0]["seal_ocr"] = "another reading"
    with pytest.raises(InvalidHandoff, match="OCR receipt mismatch"):
        check_observations(render, checked, [])
