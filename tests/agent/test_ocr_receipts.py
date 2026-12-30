from copy import deepcopy

import pytest

from omniocr.agent_runtime.handoffs import InvalidHandoff
from omniocr.agent_runtime.ocr_receipts import check_observations


def sample():
    render = {"pages": [{"index": 0, "sha256": "f" * 64}]}
    attempts = {"0": {"E02": {"engine": "E02", "lineage": "glm", "status": "ok", "observations": 2}}}
    rows = [
        dict(page_index=0, engine_id="E02", text=text, attempt_id="first", polygon=None)
        for text in ("总价", "￥123.00")
    ]
    check_observations(render, attempts, rows, producing=True)
    return render, attempts, rows


@pytest.mark.parametrize(
    "change",
    [
        "input",
        "lineage",
        "attempt",
        "text",
        "polygon",
        "order",
        "engine",
        "page",
        "missing",
        "extra",
        "missing_digest",
        "unknown_attempt",
    ],
)
def test_reject_unbound_candidates(change):
    render, attempts, rows = sample()
    if change == "input":
        render["pages"][0]["sha256"] = "d" * 64
    elif change == "lineage":
        attempts["0"]["E02"]["lineage"] = "other"
    elif change == "missing":
        rows.pop()
    elif change == "extra":
        rows.append(deepcopy(rows[-1]))
    elif change == "missing_digest":
        del attempts["0"]["E02"]["evidence_sha256"]
    elif change == "unknown_attempt":
        attempts["0"]["E02"]["status"] = "failed"
    else:
        rows[0].update(
            {
                "attempt": {"attempt_id": "old"},
                "text": {"text": "税额"},
                "polygon": {"polygon": [[2, 1]]},
                "order": {"observation_index": 3},
                "engine": {"engine_id": "E09"},
                "page": {"page_index": 1},
            }[change]
        )
    with pytest.raises(InvalidHandoff):
        check_observations(render, attempts, rows)


def test_restores_order_without_rewriting_candidates():
    render, attempts, rows = sample()
    original = deepcopy(rows)
    assert check_observations(render, attempts, rows[::-1]) == original == rows


def test_projection_redacts_unknown_provider_and_rejection_details():
    from omniocr.observability.trace import _skipped_engines

    rows = [
        {"engine": "E02", "reason": "outside_input_scope"},
        {"engine": "E09", "reason": "health:private-provider-error"},
        {"engine": "E01", "reason": "budget"},
        {"engine": "E03", "reason": "internal details"},
        {"engine": "untrusted private engine", "reason": "native_text_layer"},
    ]
    assert _skipped_engines({"rejected": rows, "notes": ["E02:regional_only"]}) == [
        {"engine": "E02", "reason": "regional"},
        {"engine": "E09", "reason": "health"},
        {"engine": "E01", "reason": "budget"},
    ]


def test_original_pre_receipt_handoff_remains_readable():
    render, attempts, rows = sample()
    del attempts["0"]["E02"]["evidence_sha256"]
    for row in rows:
        del row["observation_index"]
    assert check_observations(render, attempts, rows) == rows
