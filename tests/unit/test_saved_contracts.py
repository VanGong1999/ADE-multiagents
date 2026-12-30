import json
from types import SimpleNamespace

import pytest
from tools import internal_eval as scoring

A, B = "a" * 64, "b" * 64


@pytest.fixture
def arms(tmp_path, monkeypatch):
    grant = SimpleNamespace(budget={"max_documents": 2})
    monkeypatch.setattr(scoring, "active_approval", lambda name: grant if name == "A2" else None)
    before = tmp_path / "before"
    after = tmp_path / "after"
    before.mkdir()
    after.mkdir()
    return before, after


def fixture_data():
    return {
        "document": {"source_sha256": A, "revision": 1, "text": "3600"},
        "fields": [
            {
                "name": "amount",
                "normalized": "3600.00",
                "raw": "3600",
                "evidence": [{"text_span": [0, 4], "polygon": [[0, 0], [0, 1], [1, 1], [1, 0]]}],
            },
            {"name": "party_a", "normalized": "private-name"},
        ],
    }


def test_no_inference_reports_losses_gains_and_failed_documents(arms):
    before, after = arms
    data = fixture_data()
    (after / f"{A}.json").write_text(json.dumps(data))
    data["fields"] = [{"name": "sign_date", "normalized": "2010-07-01"}]
    (before / f"{A}.json").write_text(json.dumps(data))
    truth = dict.fromkeys(scoring.CONTRACT_FIELDS)
    truth.update(amount="3600", sign_date="2010-07-01", party_b="private-name")
    report = scoring.score_saved({A: truth, B: dict.fromkeys(truth)}, after, before)
    assert report["ocr_calls"] == 0 and report["documents"] == 2
    assert report["paired"]["sign_date"]["lost"] == report["paired"]["amount"]["gained"] == 1
    current = report["arms"]["current"]
    assert current["document_em"] == 0 and current["all"]["missing_exports"] == 1
    assert current["all"]["role_errors"] == 1
    assert current["fields"]["amount"]["normalized_em"] == 1
    assert current["fields"]["amount"]["strict_em"] == 0
    assert current["fields"]["signer"]["coverage"] is None
    assert current["fields"]["party_b"]["missing"] == 1
    assert all(literal not in json.dumps(report) for literal in (A, B, "private-name", "2010-07-01", "3600"))


def test_no_document_em_from_partial_annotation(arms):
    _, after = arms
    (after / f"{A}.json").write_text(json.dumps(fixture_data()))
    report = scoring.score_saved({A: {"amount": "3600.00"}}, after)
    assert report["arms"]["current"]["document_em"] is None and report["paired"] == {}


@pytest.mark.parametrize(
    "problem", ["duplicate", "review", "human", "source", "revision", "missing_root", "link", "same"]
)
def test_refuse_invalid_comparisons(arms, problem):
    before, after = arms
    data = fixture_data()
    if problem == "duplicate":
        data["fields"] *= 2
    elif problem == "review":
        data["fields"][0]["review"] = {"decision": "correct"}
    elif problem == "human":
        data["fields"][0]["provenance"] = {"kind": "human_review"}
    elif problem == "source":
        data["document"]["source_sha256"] = B
    elif problem == "revision":
        data["document"]["revision"] = 2
    elif problem == "missing_root":
        before = before / "missing"
    elif problem == "same":
        before = after
    path = after / f"{A}.json"
    path.write_text(json.dumps(data))
    if problem == "link":
        (before / path.name).symlink_to(path)
    with pytest.raises(ValueError):
        scoring.score_saved({A: {"amount": "3600"}}, after, before)


def test_stop_before_second_arm(arms, monkeypatch):
    before, after = arms
    grant = SimpleNamespace(budget={"max_documents": 1})
    stream = iter([grant, grant, None])
    monkeypatch.setattr(scoring, "active_approval", lambda _: next(stream))
    with pytest.raises(PermissionError):
        scoring.score_saved({A: {"amount": "1"}}, after, before)
