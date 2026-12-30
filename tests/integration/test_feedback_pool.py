"""FR-19.7 annotation feedback: authorized corrections export, two-person labels, and a hard-sample pool
that routes to the next dev split or a new holdout without ever touching frozen test/calibration data."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.cli.main import main as cli
from omniocr.data_factory import hard_pool
from omniocr.data_factory.dataset import DatasetError, Sample
from omniocr.data_factory.invoice import generate_invoice
from omniocr.domain.ids import TenantScope
from omniocr.identity.service import IdentityService
from omniocr.storage.models import Job, ReviewItem

pytestmark = pytest.mark.integration


def _h(key: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", **extra}


def _key(app: App, name: str, roles: set[str]) -> str:
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    ids = IdentityService(app.ctx.db)
    return ids.create_api_key(admin, ids.create_principal(admin, name, roles))


def _frozen(root: Path, groups: dict[str, tuple[str, str]]) -> Path:
    """A frozen dataset version listing ``sha -> (source_group, split)``; only the manifest matters here."""
    path = root / "ds" / "1.0.0"
    path.mkdir(parents=True)
    rows = []
    for i, (sha, (group, split)) in enumerate(groups.items()):
        smp = Sample(
            f"s{i}",
            group,
            "invoice",
            "vat_invoice",
            i,
            "clean",
            "x",
            "y",
            sha,
            1,
            [],
            "r",
            None,
            False,
            None,
            "1",
            split=split,
        )
        rows.append(json.dumps(smp.to_json(), sort_keys=True))
    manifest = "\n".join(rows) + "\n"
    (path / "manifest.jsonl").write_text(manifest, encoding="utf-8")
    header = {
        "name": "ds",
        "version": "1.0.0",
        "frozen": True,
        "manifest_sha256": hashlib.sha256(manifest.encode()).hexdigest(),
    }
    (path / "dataset.json").write_text(json.dumps(header), encoding="utf-8")
    return path


def _review_total(app: App, c: TestClient, seed: int, k1: str, k2: str, value: str, second: bool) -> str:
    doc = generate_invoice(seed, rows=3)
    res = app.submit(doc, f"fb-{seed}", options={"schema": {"template": "vat_invoice"}}, filename="i.pdf")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        item = s.execute(
            select(ReviewItem.id).where(ReviewItem.job_id == job.id, ReviewItem.target == "field:total")
        ).scalar_one()
    base = f"/api/v1/reviews/{item}"

    def decide(key: str) -> Any:
        etag = c.get(base, headers=_h(key)).headers["ETag"]
        rc = c.post(
            f"/api/v1/documents/{job.document_id}/evidence/query",
            json={"query": {"fields": ["total"]}, "review_item_id": item},
            headers=_h(key),
        ).json()["receipt_id"]
        body = {"decision": "correct", "value": value, "receipt_id": rc}
        return c.post(f"{base}/decisions", json=body, headers=_h(key, **{"If-Match": etag}))

    assert decide(k1).status_code == 201
    if second:
        r = decide(k2)
        assert r.status_code == 201 and r.json()["status"] == "resolved", r.text
    return hashlib.sha256(doc.pdf).hexdigest()


def test_corrections_export_and_hard_pool_never_touch_frozen_eval(app_any: App, tmp_path: Path) -> None:
    app = app_any
    k1, k2 = _key(app, "rv1", {"reviewer"}), _key(app, "rv2", {"reviewer"})
    admin = _key(app, "adm", {"admin"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        in_test = _review_total(app, c, 61, k1, k2, "11.00", True)
        in_dev = _review_total(app, c, 62, k1, k2, "12.00", True)
        fresh = _review_total(app, c, 63, k1, k2, "13.00", True)
        pending = _review_total(app, c, 64, k1, k2, "14.00", False)  # proposal only: not effective

        r = c.get("/api/v1/review-corrections", headers=_h(k1))
        assert (r.status_code, r.json()["code"]) == (403, "FORBIDDEN")
        assert c.get("/api/v1/review-corrections?cursor=bad", headers=_h(admin)).status_code == 422
        page1 = c.get("/api/v1/review-corrections?limit=2", headers=_h(admin)).json()
        assert len(page1["corrections"]) == 2 and page1["next_cursor"]
        page2 = c.get(
            "/api/v1/review-corrections", params={"cursor": page1["next_cursor"]}, headers=_h(admin)
        ).json()
        rows = page1["corrections"] + page2["corrections"]
        assert page2["next_cursor"] is None
        assert {x["document_sha256"] for x in rows} == {in_test, in_dev, fresh}
        assert pending not in {x["document_sha256"] for x in rows}
        assert all(x["two_person"] and x["stage"] == "approval" for x in rows)
        assert len({x["decision_id"] for x in rows}) == 3
        other = c.get("/api/v1/review-corrections", headers=_h(app.b.api_key))
        assert other.status_code == 403 or other.json()["corrections"] == []

    frozen = _frozen(tmp_path, {in_test: ("invoice:1", "test"), in_dev: ("invoice:2", "dev")})
    before = {p.name: p.read_bytes() for p in frozen.iterdir()}
    feed = tmp_path / "corrections.json"
    feed.write_text(json.dumps({"corrections": rows}), encoding="utf-8")
    common = ["--corrections", str(feed), "--frozen", str(frozen), "--root", str(tmp_path / "pools")]
    assert (
        cli(["dataset", "hard-pool", *common, "--target", "dev_next", "--name", "hard", "--version", "1"])
        == 0
    )
    dev = [json.loads(x) for x in (tmp_path / "pools/hard/1/manifest.jsonl").read_text().splitlines()]
    assert {d["document_sha256"] for d in dev} == {in_dev, fresh}
    assert dev[0]["labels"]["total"]["two_person"] is True
    head = json.loads((tmp_path / "pools/hard/1/pool.json").read_text())
    assert head["frozen"] and [x["code"] for x in head["refused"]] == ["FROZEN_EVAL_MEMBER"]
    assert (
        cli(["dataset", "hard-pool", *common, "--target", "dev_next", "--name", "hard", "--version", "1"])
        == 2
    )

    assert (
        cli(["dataset", "hard-pool", *common, "--target", "holdout_new", "--name", "hold", "--version", "1"])
        == 0
    )
    hold = (tmp_path / "pools/hold/1/manifest.jsonl").read_text().splitlines()
    assert [json.loads(x)["document_sha256"] for x in hold] == [fresh]
    codes = sorted(
        x["code"] for x in json.loads((tmp_path / "pools/hold/1/pool.json").read_text())["refused"]
    )
    assert codes == ["FROZEN_EVAL_MEMBER", "SEEN_IN_DEV"]
    assert {p.name: p.read_bytes() for p in frozen.iterdir()} == before


def test_holdout_labels_must_be_two_person(tmp_path: Path) -> None:
    sha = "a" * 64
    one = [{"decision_id": "rvd_1", "document_sha256": sha, "target": "field:x", "decision": "accept"}]
    pool = hard_pool.plan(one, [], "holdout_new")
    assert pool["accepted"] == [] and pool["refused"][0]["code"] == "LABEL_NOT_TWO_PERSON"
    assert hard_pool.plan(one, [], "dev_next")["accepted"][0]["labels"]["x"]["two_person"] is False
    with pytest.raises(DatasetError):
        hard_pool.plan([{"decision_id": "x", "document_sha256": "../etc"}], [], "dev_next")
