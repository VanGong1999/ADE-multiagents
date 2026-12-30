"""A secondary OCR transcript may not be linked to the primary hidden atom."""

import json

import pytest

from omniocr.exports.projection import redact


@pytest.mark.parametrize("hidden_box", [None, [[0, 0], [0, 0]], [[0, 0], [5, 5]]])
def test_unlinked_readings_do_not_reveal_hidden_regions(hidden_box):
    def reading(key, page, box):
        return dict(candidate_id=key, page_index=page, polygon=box, text=key)

    hidden = dict(kind="stamp", atom_id="seal", page_index=0, polygon=hidden_box)
    bundle = dict(
        document=dict(
            text="",
            pages=[dict(page_index=0, atoms=[hidden]), dict(page_index=1, atoms=[])],
            candidates=[
                reading("unlocated", 0, None),
                reading("wide", 0, [[1, 1], [200, 200]]),
                reading("empty", 0, [[0, 0], [0, 0]]),
                reading("outside", 0, [[12, 12], [18, 18]]),
                reading("other", 1, None),
            ],
        ),
        fields=[],
        page_artifacts={"0": "a", "1": "b"},
    )
    snapshot = json.dumps(bundle)
    visible, warnings = redact(bundle, frozenset({"stamp"}))
    expected = ["outside", "other"] if hidden_box and hidden_box[-1] == [5, 5] else ["other"]
    assert [c["text"] for c in visible["document"]["candidates"]] == expected
    assert "candidates_withheld_by_acl" in warnings
    assert visible["page_artifacts"] == {"1": "b"}
    assert json.dumps(bundle) == snapshot
