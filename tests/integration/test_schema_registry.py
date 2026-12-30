"""FR-16.2/16.5/16.6, FR-32.3: registry lifecycle, immutability, isolation, drafts and job pinning."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.domain.ids import TenantScope
from omniocr.identity.service import IdentityService
from omniocr.intake.service import OptionsRejected
from omniocr.schema.templates import TEMPLATES
from omniocr.storage.models import SchemaVersion, WorkItem
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def _admin_key(app: App) -> str:
    ids = IdentityService(app.ctx.db)
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    return ids.create_api_key(admin, ids.create_principal(admin, "schema-admin", {"admin"}))


def _h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _pdf_with_acroform() -> bytes:
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [4 0 R 5 0 R 6 0 R] >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Annots [4 0 R 5 0 R 6 0 R] >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (contract_no) /Rect [10 10 100 30] /P 3 0 R"
        b" /V (SECRET-1) >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Tx /T <FEFF91D1989D> /Rect [10 40 100 60] /P 3 0 R >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Btn /T (approved) /Rect [10 70 30 90] /P 3 0 R >>",
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def test_registry_lifecycle_over_api(app_any: App) -> None:
    app = app_any
    admin = _admin_key(app)
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        op = _h(app.a.api_key)
        r = c.post("/api/v1/schemas", json={"name": "contract", "template": "purchase_contract"}, headers=op)
        assert r.status_code == 201, r.text
        v1 = r.json()
        assert (
            v1["version"] == 1 and v1["status"] == "draft" and v1["origin"]["template"] == "purchase_contract"
        )

        # operators draft but cannot publish (FR-16.2 role separation)
        assert c.post(f"/api/v1/schemas/{v1['id']}/publish", headers=op).status_code == 403
        r = c.post(f"/api/v1/schemas/{v1['id']}/publish", headers=_h(admin))
        assert r.status_code == 200 and r.json()["status"] == "published"

        # published versions are immutable through the API
        r = c.put(
            f"/api/v1/schemas/{v1['id']}", json=v1["document"], headers={**op, "If-Match": v1["digest"]}
        )
        assert r.status_code == 409 and r.json()["code"] == "IMMUTABLE"

        # a breaking v2 (unit change) needs an explicit acknowledgement
        doc = copy.deepcopy(v1["document"])
        doc["properties"]["amount"]["x-omniocr"]["unit"] = "USD"
        v2 = c.post("/api/v1/schemas", json={"name": "contract", "document": doc}, headers=op).json()
        assert v2["version"] == 2
        pv = c.get(f"/api/v1/schemas/{v2['id']}/preview", headers=op).json()
        assert pv["breaking"] and pv["against"]["version"] == 1
        assert {ch["kind"] for ch in pv["changes"]} == {"unit_changed"}
        r = c.post(f"/api/v1/schemas/{v2['id']}/publish", headers=_h(admin))
        assert r.status_code == 409 and r.json()["code"] == "BREAKING_CHANGE"
        assert r.json()["details"]["changes"][0]["path"] == "amount"

        # stale If-Match is refused; the current digest is accepted
        doc["properties"]["memo"] = {"type": "string"}
        bad = c.put(f"/api/v1/schemas/{v2['id']}", json=doc, headers={**op, "If-Match": '"0" '})
        assert bad.status_code == 412
        ok = c.put(f"/api/v1/schemas/{v2['id']}", json=doc, headers={**op, "If-Match": f'"{v2["digest"]}"'})
        assert ok.status_code == 200 and ok.json()["digest"] != v2["digest"]
        r = c.post(f"/api/v1/schemas/{v2['id']}/publish", json={"allow_breaking": True}, headers=_h(admin))
        assert r.status_code == 200 and r.json()["diff"]["breaking"] and r.json()["diff"]["against"] == 1

        listed = c.get("/api/v1/schemas?name=contract", headers=op).json()["schemas"]
        assert [(x["version"], x["status"]) for x in listed] == [(1, "published"), (2, "published")]
        assert c.post(f"/api/v1/schemas/{v1['id']}/archive", headers=_h(admin)).json()["status"] == "archived"

        # tenant B cannot see tenant A's schema
        assert c.get(f"/api/v1/schemas/{v1['id']}", headers=_h(app.b.api_key)).status_code == 404
        assert c.get("/api/v1/schemas", headers=_h(app.b.api_key)).json()["schemas"] == []

        # unsafe documents are refused with a JSON path
        evil = {
            "type": "object",
            "additionalProperties": False,
            "properties": {"a": {"type": "string", "pattern": "(a+)+$"}},
        }
        r = c.post("/api/v1/schemas", json={"name": "evil", "document": evil}, headers=op)
        assert r.status_code == 422 and r.json()["details"]["path"] == "/properties/a/pattern"


def test_published_rows_are_frozen_in_the_database(app_any: App) -> None:
    app = app_any
    reg = app.ctx.intake.schemas
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    v = reg.publish(admin, reg.create_from_template(sc, "inv", "vat_invoice")["id"])
    with pytest.raises(DatabaseError, match="immutable"), app.ctx.db.tenant_session(sc) as s:
        s.execute(text("UPDATE schemas SET digest = 'x' WHERE id = :i"), {"i": v["id"]})
    with pytest.raises(DatabaseError, match="immutable"), app.ctx.db.tenant_session(sc) as s:
        s.execute(text("UPDATE schemas SET status = 'draft' WHERE id = :i"), {"i": v["id"]})
    with pytest.raises(DatabaseError, match="immutable"), app.ctx.db.tenant_session(sc) as s:
        s.execute(text("DELETE FROM schemas WHERE id = :i"), {"i": v["id"]})
    with app.ctx.db.tenant_session(sc) as s:
        row = Repo(s, sc).get(SchemaVersion, v["id"])
        assert row is not None and row.status == "published" and row.digest == v["digest"]


def _pinned(app: App, job_id: str) -> dict[str, Any]:
    sc = app.a.scope
    with app.ctx.db.tenant_session(sc) as s:
        items = Repo(s, sc).all(
            Repo(s, sc).select(WorkItem, workspace=False).where(WorkItem.job_id == job_id)
        )
        pins = {json.dumps(w.payload["options"]["schema"], sort_keys=True) for w in items}
    assert len(items) > 1 and len(pins) == 1  # every node of the plan sees the same snapshot
    out: dict[str, Any] = json.loads(pins.pop())
    return out


def test_jobs_pin_a_schema_snapshot(app_any: App, synth: Any) -> None:
    app = app_any
    reg = app.ctx.intake.schemas
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    v1 = reg.publish(admin, reg.create_from_template(sc, "contract", "purchase_contract")["id"])
    with pytest.raises(OptionsRejected) as exc:
        app.submit(synth, options={"schema": {"name": "missing"}})
    assert exc.value.code == "SCHEMA_NOT_PUBLISHED"
    draft = reg.create_from_template(sc, "contract", "purchase_contract")
    with pytest.raises(OptionsRejected):
        app.submit(synth, options={"schema": {"name": "contract", "version": draft["version"]}})

    res = app.submit(synth, key="pin-1", options={"schema": {"name": "contract"}})
    doc2 = copy.deepcopy(TEMPLATES["purchase_contract"])
    doc2["properties"]["memo"] = {"type": "string"}
    reg.update_draft(sc, draft["id"], doc2, draft["digest"])
    v2 = reg.publish(admin, draft["id"])
    assert v2["version"] == 2

    pinned = _pinned(app, res.job_id)
    assert (pinned["version"], pinned["digest"]) == (1, v1["digest"])
    assert pinned["document"] == TEMPLATES["purchase_contract"]

    # the same idempotent request replays the original pin after v2 is published
    again = app.submit(synth, key="pin-1", options={"schema": {"name": "contract"}})
    assert again.replayed and again.job_id == res.job_id
    fresh = app.submit(synth, key="pin-2", options={"schema": {"name": "contract"}})
    assert _pinned(app, fresh.job_id)["version"] == 2

    inline = app.submit(synth, options={"schema": {"template": "vat_invoice"}})
    assert inline.job_id
    with pytest.raises(OptionsRejected) as bad:
        app.submit(synth, options={"schema": {"inline": {"type": "object"}}})
    assert bad.value.code == "INVALID_SCHEMA"


def test_drafts_from_examples_and_acroform(app: App) -> None:
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        op = _h(app.a.api_key)
        ex = {
            "合同编号": "HT-1",
            "amount": 12.5,
            "sign_date": "2026-01-02",
            "lines": [{"name": "a", "qty": 1}],
        }
        r = c.post("/api/v1/schemas", json={"name": "from_example", "example": ex}, headers=op)
        assert r.status_code == 201, r.text
        props = r.json()["document"]["properties"]
        assert props["field_1"]["x-omniocr"]["aliases"] == ["合同编号"]
        assert props["amount"]["type"] == "number" and props["sign_date"]["format"] == "date"
        assert props["lines"]["items"]["properties"]["qty"]["type"] == "integer"
        assert r.json()["origin"]["kind"] == "example_json" and r.json()["document"]["required"] == []

        r = c.post(
            "/api/v1/schemas", json={"name": "names", "field_names": ["发票号码", "Total Amount"]}, headers=op
        )
        assert set(r.json()["document"]["properties"]) == {"field_1", "total_amount"}

        r = c.post(
            "/api/v1/schemas/drafts/acroform",
            data={"name": "form"},
            files={"file": ("form.pdf", _pdf_with_acroform(), "application/pdf")},
            headers=op,
        )
        assert r.status_code == 201, r.text
        props = r.json()["document"]["properties"]
        assert props["contract_no"]["type"] == "string"
        assert props["field_1"]["x-omniocr"]["aliases"] == ["金额"]
        assert props["approved"]["type"] == "boolean"
        assert "SECRET-1" not in r.text  # field values are never read
        r = c.post(
            "/api/v1/schemas/drafts/acroform",
            data={"name": "form"},
            files={"file": ("form.pdf", b"%PDF-1.7\n%%EOF", "application/pdf")},
            headers=op,
        )
        assert r.status_code == 422
