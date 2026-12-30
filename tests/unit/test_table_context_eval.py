"""Calibration of the generated-grid diagnostic, independent of local model availability."""

import pytest
from tools.check_table_context import score


def test_score_requires_unique_position_and_text():
    cell = dict(
        kind="cell",
        text="12",
        attributes=dict(row=0, col=0, content="text"),
        polygon=[[189, 360], [498, 360], [498, 474], [189, 474]],
    )
    labels = [["12", "12"]]
    assert score({"atoms": [cell]}, labels) == {"expected": 2, "located_exact": 1}
    assert score({"atoms": [cell, cell]}, labels)["located_exact"] == 0
    assert score({"atoms": [cell]}, [["13"]])["located_exact"] == 0


@pytest.mark.parametrize("reason", ["conflict", "unread", "superseded", "shifted", "missing_box"])
def test_score_never_counts_guesses_or_moved_cells(reason):
    cell = dict(
        kind="cell",
        text="12",
        attributes=dict(row=0, col=0, content="text"),
        polygon=[[189, 360], [498, 360], [498, 474], [189, 474]],
    )
    if reason == "superseded":
        cell["attributes"]["superseded_by"] = "new"
    elif reason == "shifted":
        cell["polygon"] = [[501, 360], [810, 360], [810, 474], [501, 474]]
    elif reason == "missing_box":
        cell["polygon"] = None
    else:
        cell["attributes"]["content"] = reason
    assert score({"atoms": [cell]}, [["12"]]) == {"expected": 1, "located_exact": 0}
