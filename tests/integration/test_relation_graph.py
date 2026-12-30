"""FR-18 relation graph through the normal pipeline and API, on a synthetic two-page invoice."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice
from omniocr.domain.ids import TenantScope
from omniocr.extraction.long_tables import row_metrics
from omniocr.identity.service import IdentityService
from omniocr.storage.models import GraphRevisionRow, Job

pytestmark = pytest.mark.integration

INVOICE = {"schema": {"template": "vat_invoice"}}


def _h(key: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", **extra}


def _viewer_key(app: App) -> str:
    ids = IdentityService(app.ctx.db)
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    return ids.create_api_key(admin, ids.create_principal(admin, "graph-viewer", {"viewer"}))


def _run(app: App, rows: int = 40, seed: int = 5) -> tuple[str, Any]:
    doc = generate_invoice(seed, rows=rows)
    res = app.submit(doc, f"inv-{seed}-{rows}", options=INVOICE, filename="invoice.pdf")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status in ("succeeded", "partial"), job.error_code
        return job.document_id, doc


def _edges(graph: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [e for e in graph["edges"] if e["kind"] == kind]


def test_invoice_graph_has_headers_continuation_kv_and_fields(app_any: App) -> None:
    app = app_any
    doc_id, doc = _run(app)
    truth = doc.ground_truth
    assert len(truth["tables"]) == 2 and truth["tables"][1]["continuation_of"] == 0
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        r = c.get(f"/api/v1/documents/{doc_id}/graph", headers=_h(app.a.api_key))
        assert r.status_code == 200, r.text
        body = r.json()
    assert body["graph_revision"] == 1 and body["parent_graph_revision"] is None
    assert r.headers["ETag"] == f'"{body["digest"]}"'
    g, rep = body["graph"], body["report"]
    nodes = {n["node_id"]: n for n in g["nodes"]}

    (cont,) = _edges(g, "continues")
    assert (cont["src"], cont["dst"]) == ("atom:p0-tbl0", "atom:p1-tbl0") and cont["status"] == "proposed"
    assert [d["linked"] for d in rep["continuations"]] == [True]

    t0 = next(t for t in rep["tables"] if t["table_id"] == "p0-tbl0")
    assert t0["header_rows"] == 2 and t0["problems"] == []
    assert t0["columns"]["3"] == ["金额", "不含税"] and t0["columns"]["4"] == ["金额", "税额"]
    assert t0["units"] == {"3": "元", "4": "元"}
    amount_hdr = [e for e in _edges(g, "header_of") if e["src"] == "atom:p0-tbl0-r0c3"]
    item_rows = {ir["row"] for ir in truth["tables"][0]["item_rows"]}
    assert {e["dst"] for e in amount_hdr} == {f"atom:p0-tbl0-r{r}c{c}" for r in item_rows for c in (3, 4)}
    assert all(e["features"]["unit"] == "元" for e in amount_hdr)

    kv = {nodes[e["src"]]["label"]: nodes[e["dst"]]["label"] for e in _edges(g, "key_value")}
    assert kv["发票号码"] == truth["fields"]["invoice_no"]
    assert kv["发票代码"] == truth["fields"]["invoice_code"]
    assert kv["销售方名称"] == truth["fields"]["seller_name"]

    fields = {e["dst"] for e in _edges(g, "evidence_of")}
    assert {"field:invoice_no", "field:seller_name", "field:buyer_name"} <= fields
    mentions = {e["src"]: e["dst"] for e in _edges(g, "mention_of")}
    assert {"field:buyer_name", "field:seller_name"} <= set(mentions)
    assert _edges(g, "same_as") == []  # different companies, no identifier: never merged
    assert [f for f in rep["findings"] if f["severity"] == "error"] == []
    assert all(e["status"] == "proposed" for e in g["edges"])


def test_long_invoice_rows_keep_identity_across_pages(app: App) -> None:
    """FR-32.2 through the normal pipeline: every ground-truth row is extracted once, in order, with a
    source row on the right page; the repeated header on page 2 yields no item."""
    doc_id, doc = _run(app, rows=40, seed=11)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        from omniocr.storage.models import RevisionRow

        bundle = s.execute(select(RevisionRow).where(RevisionRow.document_id == doc_id)).scalar_one().ir
    items: dict[int, dict[str, Any]] = {}
    for f in bundle["fields"]:
        if f["schema_path"] in ("line_items[].name", "line_items[].amount") and f["normalized"] is not None:
            it = items.setdefault(f["item"]["index"], {"rows": f["item"]["rows"]})
            it[f["schema_path"].rsplit(".", 1)[1]] = f["normalized"]
    predicted = [(it.get("name"), it.get("amount")) for _, it in sorted(items.items())]
    truth = [(t["name"], t["amount"]) for t in doc.ground_truth["line_items"]]
    m = row_metrics(predicted, truth)
    assert m["matched"] == 40 and m["missing"] == m["duplicates"] == m["inserted"] == m["order_errors"] == 0
    arr = bundle["extraction"]["arrays"]["line_items"]
    assert arr["items"] == 40 and arr["source_rows"] == 40 and arr["row_flags"] == {}
    pages = {r.split(":")[0].split("-")[0] for it in items.values() for r in it["rows"]}
    assert pages == {"p0", "p1"}


def test_reviewed_edits_append_revisions_under_if_match(app_any: App) -> None:
    app = app_any
    doc_id, _ = _run(app, rows=40, seed=6)
    base = f"/api/v1/documents/{doc_id}/graph"
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        h = _h(app.a.api_key)
        g1 = c.get(base, headers=h).json()
        summary = base + "?revision=1&projection=tables"
        initial = c.get(summary, headers=h).json()
        assert "graph" not in initial and "report" not in initial
        assert initial["tables"] == g1["report"]["tables"]
        assert initial["continuations"][0]["status"] == "proposed"
        assert c.get(summary, headers=_h(app.b.api_key)).status_code == 404
        assert c.get(base + "?revision=99&projection=tables", headers=h).status_code == 404
        (cont,) = _edges(g1["graph"], "continues")
        ops = {"ops": [{"op": "confirm", "edge_id": cont["edge_id"]}]}
        assert c.post(f"{base}/edits", json=ops, headers=h).status_code == 412
        stale = c.post(f"{base}/edits", json=ops, headers=_h(app.a.api_key, **{"If-Match": '"0"'}))
        assert stale.status_code == 412
        ok = c.post(f"{base}/edits", json=ops, headers=_h(app.a.api_key, **{"If-Match": f'"{g1["digest"]}"'}))
        assert ok.status_code == 201, ok.text
        assert ok.json()["graph_revision"] == 2 and ok.json()["parent_graph_revision"] == 1
        again = c.post(
            f"{base}/edits", json=ops, headers=_h(app.a.api_key, **{"If-Match": f'"{g1["digest"]}"'})
        )
        assert again.status_code == 412  # lost update refused
        g2 = c.get(base, headers=h).json()
        assert c.get(summary, headers=h).json()["continuations"][0]["status"] == "confirmed"
        assert g2["graph_revision"] == 2 and g2["digest"] == ok.json()["digest"]
        assert (
            next(e for e in g2["graph"]["edges"] if e["edge_id"] == cont["edge_id"])["status"] == "confirmed"
        )
        old = c.get(f"{base}/export?format=json", headers=h)
        assert old.status_code == 200 and old.headers["ETag"] == f'"{g2["digest"]}"'

        kv = _edges(g2["graph"], "key_value")
        taken = kv[0]["dst"]
        other_key = next(e["src"] for e in kv if e["dst"] != taken)
        bad = {"ops": [{"op": "connect", "kind": "key_value", "src": other_key, "dst": taken}]}
        r = c.post(f"{base}/edits", json=bad, headers=_h(app.a.api_key, **{"If-Match": f'"{g2["digest"]}"'}))
        assert r.status_code == 422 and r.json()["code"] == "GRAPH_INCONSISTENT"
        cyc = {
            "ops": [{"op": "connect", "kind": "contains", "src": "atom:p0-tbl0-r2c0", "dst": "atom:p0-tbl0"}]
        }
        r = c.post(f"{base}/edits", json=cyc, headers=_h(app.a.api_key, **{"If-Match": f'"{g2["digest"]}"'}))
        assert r.status_code == 422 and r.json()["code"] == "MULTIPLE_CONTAINERS"
        ghost = {"ops": [{"op": "connect", "kind": "refers_to", "src": other_key, "dst": "external:nowhere"}]}
        r = c.post(
            f"{base}/edits", json=ghost, headers=_h(app.a.api_key, **{"If-Match": f'"{g2["digest"]}"'})
        )
        assert r.status_code == 404
        assert c.get(base, headers=h).json()["graph_revision"] == 2  # failed edits wrote nothing

        gml = c.get(f"{base}/export?format=graphml", headers=h)
        assert gml.status_code == 200 and gml.headers["content-type"].startswith("application/graphml+xml")
        assert gml.text.startswith("<?xml") and "<graphml" in gml.text
        nb = c.get(
            f"{base}/neighbourhood",
            params={"node": "atom:p0-tbl0", "depth": 1, "kinds": "continues"},
            headers=h,
        )
        assert nb.status_code == 200 and {n["node_id"] for n in nb.json()["graph"]["nodes"]} == {
            "atom:p0-tbl0",
            "atom:p1-tbl0",
        }
        big = c.get(f"{base}/neighbourhood", params={"node": "page:0", "depth": 2, "limit": 5}, headers=h)
        assert big.status_code == 422 and big.json()["code"] == "SUBGRAPH_TOO_LARGE"
        unk = c.get(f"{base}/neighbourhood", params={"node": "page:0", "kinds": "teleports"}, headers=h)
        assert unk.status_code == 422


def test_graph_permissions_isolation_and_append_only(app_any: App) -> None:
    app = app_any
    doc_id, _ = _run(app, rows=6, seed=7)
    base = f"/api/v1/documents/{doc_id}/graph"
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        viewer = _viewer_key(app)
        g = c.get(base, headers=_h(viewer))
        assert g.status_code == 200
        ops = {"ops": [{"op": "reject", "edge_id": g.json()["graph"]["edges"][0]["edge_id"]}]}
        denied = c.post(
            f"{base}/edits", json=ops, headers=_h(viewer, **{"If-Match": f'"{g.json()["digest"]}"'})
        )
        assert denied.status_code == 403
        assert c.get(base, headers=_h(app.b.api_key)).status_code == 404
        assert c.get(f"{base}/export", headers=_h(app.b.api_key)).status_code == 404
    with pytest.raises(DatabaseError), app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(text("UPDATE graph_revisions SET digest = 'x'"))
    with pytest.raises(DatabaseError), app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(text("DELETE FROM graph_revisions"))
    if app.ctx.db.engine.dialect.name == "postgresql":  # row-level security hides tenant A's graphs
        with app.ctx.db.tenant_session(app.b.scope) as s:
            assert s.execute(select(GraphRevisionRow)).scalars().all() == []
