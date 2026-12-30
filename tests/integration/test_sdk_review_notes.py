"""A decision, its internal note, authorization, and the correction's effective scope."""

import json

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from tests.integration.test_lifecycle import LATER, _ledger
from tests.integration.test_review_handoff import _admin, _item, _principal, _run

from omniocr.api.app import create_app
from omniocr.intake import lifecycle as lc
from omniocr.intake.retention import delete_document
from omniocr.pipeline.queue import now
from omniocr.sdk import ApiError, Client
from omniocr.storage.db import _config, make_engine, migrate
from omniocr.storage.models import ReviewDecisionRow

pytestmark = pytest.mark.integration


def test_migrate_previous_review_database(app_any):
    app = app_any
    # Preserve the actual tenant, workspace and revision foreign keys in
    # the disposable test database before inserting a pre-note decision.
    job, doc = _run(app, seed=82)
    item = _item(app, job, "field:total")
    dsn = app.ctx.db.dsn
    app.ctx.db.dispose()
    command.downgrade(_config(dsn), "0019")
    engine = make_engine(dsn)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("""INSERT INTO review_decisions
             (id,tenant_id,workspace_id,review_item_id,document_id,revision,item_version,decision,value,
              decided_by,receipt_id,invalidated,created_at)
             VALUES ('historic',:tenant,:workspace,:item,:doc,1,1,'accept','null','r','p','{}',
               CURRENT_TIMESTAMP)"""),
                dict(tenant=app.a.scope.tenant_id, workspace=app.a.scope.workspace_id, item=item, doc=doc),
            )
        migrate(dsn)
        with engine.connect() as conn:
            assert "note" in {c["name"] for c in inspect(conn).get_columns("review_decisions")}
            assert conn.execute(text("SELECT decision,note FROM review_decisions")).one() == ("accept", None)
    finally:
        engine.dispose()


def test_sdk_retention_and_independent_decisions(app_any):
    app = app_any
    job, doc = _run(app, seed=81)
    item = _item(app, job, "field:total")
    name1, key1 = _principal(app, "review-one", {"reviewer"})
    _, key2 = _principal(app, "review-two", {"reviewer"})
    _, observer = _principal(app, "see", {"viewer"})
    _, op = _principal(app, "upload-only", {"operator"})
    _, manager = _principal(app, "lead", {"admin"})
    note = "private-remark-81"
    with TestClient(create_app(app.ctx)) as http:

        def sdk(k):
            return Client(str(http.base_url), k, http=http, backoff=0)

        a, b = sdk(key1), sdk(key2)
        view = a.review(item)
        assigned = sdk(manager).assign_review(item, name1, etag=view["etag"])
        claimed = a.claim_review(item, etag=assigned["etag"])
        assert claimed["assigned_to"] == name1
        released = a.release_review(item, etag=claimed["etag"])
        assert released["assigned_to"] is None

        def receipt(c):
            return c.review_evidence(
                doc, item, revision=1, query={"fields": ["total"], "required": [view["atom_id"]]}
            )["receipt_id"]

        def total(c, view):
            return next(f for f in c.result(job, view=view)["fields"] if f["name"] == "total")

        old = total(a, "extracted")
        args = dict(
            etag=released["etag"], receipt_id=receipt(a), value="12345.67", idempotency_key="decision81"
        )
        proposed = a.decide_review(item, "correct", **args, note=note)
        assert proposed["status"] == "awaiting_second_review"
        assert total(b, "reviewed") == old
        assert a.decide_review(item, "correct", **args, note=note)["replayed"]
        with pytest.raises(ApiError) as conflict:
            a.decide_review(item, "correct", **args, note="different")
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
        assert b.review(item)["decisions"][0]["note"] == note
        for restricted in (observer, op):
            assert "note" not in sdk(restricted).review(item)["decisions"][0]
        confirmed = b.decide_review(
            item, "correct", etag=proposed["etag"], receipt_id=receipt(b), value="12345.67", note="checked"
        )
        assert confirmed["status"] == "resolved"
        assert [r["note"] for r in a.review(item)["decisions"]] == [note, "checked"]
        assert total(b, "reviewed")["normalized"] == "12345.67" and total(b, "extracted") == old
        assert note not in json.dumps(b.result(job, view="reviewed"))
        assert note.encode() not in sdk(op).export(doc, "json")
    ctx = app.ctx
    delete_document(ctx.db, _admin(app), doc)
    assert lc.purge_due(ctx.db, ctx.store, _ledger(ctx), at=now() + LATER)[0].outcome == "purged"
    with ctx.db.tenant_session(app.a.scope) as s:
        rows = s.scalars(select(ReviewDecisionRow).filter_by(review_item_id=item)).all()
        assert len(rows) == 2 and all(r.purged_at and r.note is None and r.value is None for r in rows)
