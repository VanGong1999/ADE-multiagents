"""FR-20.9 Benchmark Arena through the public API: admin-only import of evaluation reports, tenant
isolation, Pareto front on the chosen axes, paired CIs, rerun command, and no accuracy without truth."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.domain.ids import TenantScope
from omniocr.evaluation.arena import pareto
from omniocr.identity.service import IdentityService

pytestmark = pytest.mark.integration


def H(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _cond(em: float | None, p50: float, truth: int = 40) -> dict[str, Any]:
    return {
        "documents": 4,
        "pages": 5,
        "fields": {"truth_fields": truth, "exact_match": em},
        "critical_fields": {"truth_fields": truth, "exact_match": em},
        "cer": {"micro": 0.1},
        "latency_seconds": {"p50": p50, "p95": p50 * 2},
        "process": {"invocations": 3, "critical_auto_accepted_wrong": 0},
    }


def report(**conds: dict[str, Any]) -> dict[str, Any]:
    return {
        "generated_at": "2026-12-11T00:00:00+00:00",
        "scope": "offline_real",
        "dataset": {"ref": "smoke@1.0.0#abc"},
        "conditions": conds,
        "comparisons": {
            "test": {
                "p5-x:field_em": {
                    "a": "slow",
                    "b": "fast",
                    "metric": "field_em",
                    "absolute_change": -0.05,
                    "ci95": [-0.1, 0.0],
                    "n_clusters": 6,
                    "status": "no_difference",
                }
            }
        },
        "run_manifest": {"command": ["python", "tools/phase5_eval.py"], "git": {"commit": "abc1234"}},
    }


def _admin(app: App, tenant: Any) -> str:
    sc = tenant.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    ids = IdentityService(app.ctx.db)
    return ids.create_api_key(admin, ids.create_principal(admin, "bm-admin", {"admin"}))


def test_pareto_excludes_unknowns_and_dominated_points() -> None:
    pts = {"a": (0.9, 2.0), "b": (0.8, 1.0), "c": (0.7, 1.5), "d": (None, 0.1), "e": (0.9, 2.0)}
    assert pareto(pts) == ["a", "b", "e"]


def test_arena_import_view_and_isolation(app: App) -> None:
    admin_a, admin_b = _admin(app, app.a), _admin(app, app.b)
    body = json.dumps(
        report(
            slow=_cond(0.9, 2.0), fast=_cond(0.85, 1.0), worse=_cond(0.8, 3.0), unlabeled=_cond(None, 0.5, 0)
        )
    )
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        r = c.post("/api/v1/benchmarks", content=body, headers=H(app.a.api_key))
        assert r.status_code == 403, r.text
        r = c.post("/api/v1/benchmarks", content=body, headers=H(admin_a))
        assert r.status_code == 201, r.text
        bid = r.json()["benchmark_id"]
        again = c.post("/api/v1/benchmarks", content=body, headers=H(admin_a)).json()
        assert again["benchmark_id"] == bid and again["created"] is False
        bad = c.post("/api/v1/benchmarks", content=b'{"conditions": {}}', headers=H(admin_a))
        assert bad.status_code == 422 and bad.json()["code"] == "REPORT_INVALID"
        big = c.post("/api/v1/benchmarks", content=b" " * 5_000_001, headers=H(admin_a))
        assert big.status_code == 413

        listed = c.get("/api/v1/benchmarks", headers=H(app.a.api_key)).json()["benchmarks"]
        assert [b["benchmark_id"] for b in listed] == [bid]
        assert c.get("/api/v1/benchmarks", headers=H(admin_b)).json()["benchmarks"] == []
        assert c.get(f"/api/v1/benchmarks/{bid}", headers=H(admin_b)).status_code == 404

        v = c.get(f"/api/v1/benchmarks/{bid}", headers=H(app.a.api_key)).json()
        rows = {r["condition"]: r for r in v["conditions"]}
        assert v["pareto"] == ["fast", "slow"] and rows["worse"]["pareto"] is False
        un = rows["unlabeled"]
        assert un["has_ground_truth"] is False and un["quality"]["field_em"] is None
        assert un["accuracy_note"] and un["pareto"] is False
        assert v["comparisons"][0]["ci95"] == [-0.1, 0.0] and v["rerun"]["commit"] == "abc1234"
        assert v["rerun"]["command"] == "python tools/phase5_eval.py"

        v2 = c.get(f"/api/v1/benchmarks/{bid}?cost=invocations", headers=H(app.a.api_key)).json()
        assert v2["pareto"] == ["slow"]
        assert (
            c.get(f"/api/v1/benchmarks/{bid}?quality=accuracy", headers=H(app.a.api_key)).status_code == 422
        )
        assert c.get("/api/v1/benchmarks/../x", headers=H(app.a.api_key)).status_code == 404
        assert c.get("/api/v1/benchmarks/bm_zzzz", headers=H(app.a.api_key)).status_code == 404


def test_batch_import_rejects_inconsistent_receipts(app: App) -> None:
    from pathlib import Path

    payload = json.loads(
        (Path(__file__).resolve().parents[2] / "docs/audit/evidence/phase-12/batch-eval.json").read_text()
    )
    admin = H(_admin(app, app.a))
    with TestClient(create_app(app.ctx)) as client:
        assert client.post("/api/v1/benchmarks", json=payload, headers=admin).status_code == 201
        receipt = {"from_revision": 2, "to_revision": 2, "same_field_values": True}
        payload["files"][0]["rerun"] = receipt
        assert client.post("/api/v1/benchmarks", json=payload, headers=admin).status_code == 422
        del payload["files"][0]["rerun"]
        payload["critical"]["correct"] += 1
        assert client.post("/api/v1/benchmarks", json=payload, headers=admin).status_code == 422
        payload["critical"]["correct"] -= 1
        payload["files"][0]["critical_fields"][0]["evidence_pages"] = [999]
        assert client.post("/api/v1/benchmarks", json=payload, headers=admin).status_code == 422


def test_ocr_totals_are_bound_to_all_scored_pages(app: App) -> None:
    from copy import deepcopy
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / "docs/audit/evidence/phase-29/after-42.json"
    data = json.loads(source.read_text())
    headers = H(_admin(app, app.a))
    with TestClient(create_app(app.ctx)) as client:

        def send(body: dict[str, Any]) -> Any:
            return client.post("/api/v1/benchmarks", json=body, headers=headers)

        meta = send(data).json()
        assert meta["ocr_metric"] == data["ocr"]["metric"]
        detail = client.get("/api/v1/benchmarks/" + meta["benchmark_id"], headers=headers).json()
        assert detail["batch"]["ocr"] == data["ocr"]
        for key, value in [
            ("errors", 0),
            ("reference_chars", 99),
            ("metric", "approximate"),
            ("micro_cer", 0.0),
        ]:
            bad = deepcopy(data)
            bad["ocr"][key] = value
            assert send(bad).status_code == 422
        bad = deepcopy(data)
        bad["files"][0]["ocr_pages"].clear()
        assert send(bad).status_code == 422
        zero = deepcopy(data)
        doc = zero["files"][0]
        doc["pages"] += 1
        doc["ocr_pages"].append(
            dict(page=doc["pages"], reference_chars=0, substitutions=0, deletions=0, insertions=5)
        )
        assert send(zero).status_code == 201
