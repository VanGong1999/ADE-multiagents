"""Word-level inspection must never cross a source, page or access boundary."""

import pytest
from tests.unit.test_ir import _rev

from omniocr.domain.ir import DocumentRevision
from omniocr.exports.projection import redact

pytestmark = pytest.mark.unit


def linked():
    doc = _rev().model_dump(mode="json")
    line = doc["candidates"][0]
    assert "parent_candidate_id" not in line
    line["raw_artifact_id"] = "a"
    doc["candidates"].append(
        {
            **line,
            "candidate_id": "w",
            "parent_candidate_id": "c1",
            "granularity": "word",
            "text": "A1",
            "polygon": [[12, 0], [15, 0], [15, 5], [12, 5]],
        }
    )
    return doc


@pytest.mark.parametrize(
    "change",
    [
        {"engine_id": "OTHER"},
        {"attempt_id": "bad"},
        {"page_index": 1},
        {"raw_artifact_id": "b"},
        {"granularity": "line"},
        {"parent_candidate_id": "missing"},
        {"parent_candidate_id": "w"},
    ],
)
def test_refuse_cross_bound_words(change):
    doc = linked()
    doc["candidates"][1].update(change)
    with pytest.raises(ValueError, match="invalid word source"):
        DocumentRevision.model_validate(doc)


def test_hidden_parent_also_withholds_word_beyond_its_box():
    doc = linked()
    assert DocumentRevision.model_validate(doc).model_dump(mode="json") == doc
    view, warnings = redact({"document": doc}, frozenset({"line"}))
    assert "candidates_withheld_by_acl" in warnings
    assert not view["document"]["candidates"]
    assert len(doc["candidates"]) == 2
    DocumentRevision.model_validate(view["document"])


def test_reject_link_to_ambiguous_candidate():
    doc = linked()
    doc["candidates"].append(dict(doc["candidates"][0]))
    with pytest.raises(ValueError, match="duplicate candidate id"):
        DocumentRevision.model_validate(doc)


def test_null_artifacts_cannot_establish_provenance():
    doc = linked()
    for candidate in doc["candidates"]:
        candidate["raw_artifact_id"] = None
    with pytest.raises(ValueError, match="invalid word source"):
        DocumentRevision.model_validate(doc)
