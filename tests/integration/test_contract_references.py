"""First-revision scoring isolated from production review. All actors and originals are fixtures."""

import io
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import DBAPIError
from tests.integration.test_review_handoff import _h, _principal

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.evaluation.references import TYPES, Submission, evaluate
from omniocr.intake.lifecycle import purge_document
from omniocr.intake.retention import delete_document
from omniocr.storage.models import ContractBallot, ReviewDecisionRow

pytestmark = pytest.mark.integration


def _submit(app, seed=186, copy=1):
    doc = generate(seed, pages=2)
    app.register(doc)
    return app.ctx.intake.submit(
        app.a.scope,
        "sample.pdf",
        io.BytesIO(doc.pdf),
        f"reference-{seed}-{copy}",
        {"schema": {"template": "purchase_contract"}},
        batch_key="reference-pool-001",
    )


def _body(digest):
    return {
        "action": "label",
        "revision_sha256": digest,
        "inspected": [1, 2],
        "answers": {
            **{name: {"state": "absent"} for name in TYPES},
            "signer": {"state": "unclear"},
            "party_a": {"state": "value", "value": "independent label", "page": 1},
            "amount": {"state": "value", "value": "1400.00", "page": 1},
        },
    }


def test_blind_rounds_and_third_person_adjudication(app_any):
    app = app_any
    job = _submit(app)
    app.ctx.runner().run_until_idle()
    path = f"/api/v1/documents/{job.document_id}/reference"
    queue = f"/api/v1/batches/{job.batch_id}/references"
    first = app.a.api_key
    _, second = _principal(app, "second", {"reviewer"})
    _, third = _principal(app, "third", {"operator"})
    _, viewer = _principal(app, "viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:
        assert c.get(path, headers=_h(viewer)).status_code == 403
        assert c.get(queue, headers=_h(viewer)).status_code == 403
        assert c.get(path, headers=_h(app.b.api_key)).status_code == 404
        assert not c.get(queue, headers=_h(app.b.api_key)).json()["items"]
        shown = c.get(path, headers=_h(first))
        assert shown.status_code == 200, shown.text
        assert len(shown.json()["pages"]) == 2
        assert "no-store" in shown.headers["Cache-Control"]
        assert c.get("/api/v1/artifacts/" + shown.json()["pages"][0], headers=_h(first)).status_code == 200
        one = _body(shown.json()["revision_sha256"])

        def vote(key, doc):
            return c.post(path, headers=_h(key), json=doc)

        assert vote(first, one | {"inspected": [1]}).status_code == 422
        assert vote(first, one | {"revision_sha256": "f" * 64}).status_code == 409
        assert vote(third, one).status_code == 403
        assert vote(first, one).json()["state"] == "second"
        assert vote(first, one).json()["replayed"]
        two = deepcopy(one)
        two["answers"]["amount"]["page"] = 2
        assert vote(first, two).status_code == 409
        blind = c.get(path, headers=_h(second))
        assert blind.json()["conflicts"] == {} and "independent label" not in blind.text
        assert "answers" not in blind.json() and "fields" not in blind.json()
        assert vote(second, two).json()["state"] == "disputed"
        assert c.post(queue + "/export", headers=_h(third)).status_code == 409
        assert c.get(path, headers=_h(first)).json()["conflicts"] == {}
        assert c.get(path, headers=_h(second)).json()["conflicts"] == {}
        task = c.get(path, headers=_h(third)).json()
        assert set(task["conflicts"]) == {"amount"} and task["action"] == "resolve"
        resolve = one | {"action": "resolve", "answers": {"amount": one["answers"]["amount"]}}
        assert vote(first, resolve).status_code == 409
        assert vote(third, one | {"action": "resolve"}).status_code == 422
        done = vote(third, resolve)
        assert done.json()["state"] == "resolved" and done.json()["score"]["unscored"] == 1
        assert done.json()["score"]["document_match"] is None
        assert vote(third, resolve).json()["replayed"]
        assert c.post(queue + "/export", headers=_h(second)).status_code == 403
        labels = c.post(queue + "/export", headers=_h(third)).json()
        assert list(labels.values()) == [
            {
                "party_a": "independent label",
                "amount": "1400.00",
                "contract_no": None,
                "party_b": None,
                "sign_date": None,
            }
        ]
        assert "independent label" not in c.get(queue, headers=_h(third)).text
        with app.ctx.db.tenant_session(app.a.scope) as s:
            assert len(s.scalars(select(ContractBallot)).all()) == 3
            assert not s.scalars(select(ReviewDecisionRow)).all()
        with pytest.raises(DBAPIError), app.ctx.db.tenant_session(app.a.scope) as s:
            s.execute(update(ContractBallot).values(answers={}))
        delete_document(app.ctx.db, app.a.scope, job.document_id)
        assert c.get(path, headers=_h(first)).status_code == 404
        assert c.post(queue + "/export", headers=_h(third)).status_code == 404
        result = purge_document(app.ctx.db, app.ctx.store, app.a.scope.tenant_id, job.document_id)
        assert result.counts["contract_ballots"] == 3
        with app.ctx.db.tenant_session(app.a.scope) as s:
            assert all(
                r.purged_at and not r.answers and not r.score for r in s.scalars(select(ContractBallot))
            )


def test_group_before_pagination_and_hide_predictions_in_review(app):
    a, b, _ = _submit(app, 188), _submit(app, 191), _submit(app, 188, 2)
    _, other = _principal(app, "other", {"reviewer"})
    route = f"/api/v1/batches/{a.batch_id}/references"
    with TestClient(create_app(app.ctx)) as c:

        def query(after=""):
            return c.get(route, params={"limit": 1, "after": after}, headers=_h(other)).json()

        page = query()
        assert page["items"][0]["state"] == "unavailable"
        app.ctx.runner().run_until_idle()
        page = query()
        second = query(page["next"])
        assert second["next"] is None
        group = page["items"] + second["items"]
        assert sorted(r["copies"] for r in group) == [1, 2] and b.document_id in {r["id"] for r in group}
        path = "/api/v1/documents/" + page["items"][0]["id"] + "/reference"
        data = c.get(path, headers=_h(other)).json()
        for user in (other, app.a.api_key):
            res = c.post(path, headers=_h(user), json=_body(data["revision_sha256"]))
        assert res.json()["state"] == "agreed"
        assert query()["items"][0]["score"]["counts"]["truth"] == 2
        assert query()["items"][0]["action"] is None
        assert inspect(app.ctx.db.engine).get_table_names().count("contract_ballots") == 1


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("amount", {"state": "value", "value": "-139", "page": 1}),
        ("amount", {"state": "value", "value": "1e30", "page": 1}),
        ("sign_date", {"state": "value", "value": "2027-02-29", "page": 1}),
        ("party_b", {"state": "value", "value": "  ", "page": 2}),
        ("signer", {"state": "value", "value": "name"}),
        ("signer", {"state": "unclear", "value": "name"}),
        ("contract_no", {"state": "absent", "page": 1}),
        ("role", {"state": "unclear"}),
    ],
)
def test_invalid_contract_label_rejected(name, answer):
    body = _body("d" * 64)
    body["answers"][name] = answer
    with pytest.raises(ValueError):
        Submission.model_validate(body)


def test_unreadable_and_absent_are_separate_and_page_is_independent():
    answers = Submission.model_validate(_body("d" * 64)).model_dump()["answers"]
    result = evaluate(
        answers,
        {
            "fields": [
                {"name": "amount", "normalized": "1400", "evidence": [{"page_index": 1, "polygon": [1]}]},
                {"name": "signer", "normalized": "not counted"},
                {"name": "party_b", "normalized": "unexpected"},
            ]
        },
    )
    assert result["fields"]["amount"] == {
        "status": "correct",
        "strict": False,
        "page_match": False,
        "conflict": False,
    }
    assert result["counts"]["inserted"] == 1 and result["counts"]["missing"] == 1
    assert result["counts"]["truth"] == 2 and "signer" not in result["fields"]


def test_export_binds_visible_selection_and_preserves_scoring_contract(app):
    from tools.internal_eval import annotated_counts

    job, copy = _submit(app, 207), _submit(app, 207, 2)
    app.ctx.runner().run_until_idle()
    _, second = _principal(app, "independent", {"reviewer"})
    export = f"/api/v1/batches/{job.batch_id}/references/export"
    key = _h(app.a.api_key)
    with TestClient(create_app(app.ctx)) as c:
        duplicate = f"/api/v1/documents/{copy.document_id}/reference"
        assert c.get(duplicate, headers=key).status_code == 409
        uri = f"/api/v1/documents/{job.document_id}/reference"
        body = _body(c.get(uri, headers=key).json()["revision_sha256"])
        for actor in (key, _h(second)):
            result = c.post(uri, headers=actor, json=body)
            assert result.status_code == 200
        assert c.post(export, headers=key, json=[copy.document_id]).status_code == 409
        download = c.post(export, headers=key, json=[job.document_id])
        assert download.status_code == 200
        truth = next(iter(download.json().values()))
        assert annotated_counts(truth, None)["missing"] == 2
        assert result.json()["score"]["counts"]["truth"] == 2


def test_value_and_polygon_do_not_imply_supported_transcription():
    answers = Submission.model_validate(_body("a" * 64)).model_dump()["answers"]
    field = {
        "name": "amount",
        "normalized": "1400.00",
        "raw": "1400",
        "evidence": [{"page_index": 0, "polygon": [1], "text_span": [0, 4]}],
    }
    for text, expected in [("1500", 1), ("1400", 0)]:
        report = evaluate(answers, {"document": {"text": text}, "fields": [field]})
        assert report["counts"]["unsupported"] == expected
        assert report["fields"]["amount"]["page_match"]
