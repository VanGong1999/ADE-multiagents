"""Review overlays and visibility changes must not reuse stale calculations."""

import copy
import json

import pytest
from tests.unit.test_receipts import extract, purchase

from omniocr.exports.projection import redact
from omniocr.review.handoff import apply_decisions
from omniocr.storage.models import ReviewDecisionRow


def decision(name, action="correct", stage="approval"):
    return ReviewDecisionRow(
        id="rvw_" + name,
        stage=stage,
        decision=action,
        target="field:" + name,
        value="7.00" if action == "correct" else None,
    )


@pytest.mark.parametrize("action", ["correct", "reject"])
def test_receipt_tax_edit_removes_old_total_check_without_changing_printed_total(action):
    source = extract(purchase())
    bundle = {"fields": list(source.values())}
    reviewed = apply_decisions(bundle, [decision("tax_amount", action)])
    by = {f["name"]: f for f in reviewed["fields"]}
    assert by["total"]["raw"] == "106.00" and "derivation" not in by["total"]
    assert "DERIVATION_INVALIDATED" in by["total"]["reasons"]
    assert by["subtotal"]["derivation"]["computed"] == "100.00"
    assert source["total"]["derivation"]["computed"] == "106.00"


def test_review_proposal_and_acceptance_keep_current_math():
    bundle = {"fields": list(extract(purchase()).values())}
    for d in [decision("tax_amount", stage="proposal"), decision("tax_amount", "accept")]:
        fields = apply_decisions(bundle, [d])["fields"]
        assert next(f for f in fields if f["name"] == "total")["derivation"]["computed"] == "106.00"


def chain():
    def field(path, value, dep=None, observed=False):
        f = dict(
            name=path, path=path, normalized=value, raw=value if observed else None, reasons=[], evidence=[]
        )
        if dep:
            f["derivation"] = dict(kind="sum", inputs=[dep], computed="919.92")
            if not observed:
                f["provenance"] = dict(kind="derived", inputs=[dep])
                f["reasons"] = ["DERIVED_NOT_OBSERVED"]
        return f

    source = field("a", "919.92", observed=True)
    source["evidence"] = [{"atom_id": "stamp", "page_index": 0}]
    fields = [field("d", "10.00", "c", True), field("c", "919.92", "b"), field("b", "919.92", "a"), source]
    atom = {"page_index": 0, "kind": "stamp", "atom_id": "stamp"}
    return {"document": {"text": "", "pages": [{"page_index": 0, "atoms": [atom]}]}, "fields": fields}


def test_hidden_value_does_not_escape_via_downstream_math_or_original_review():
    bundle = chain()
    overlay = apply_decisions(bundle, [decision("c"), decision("d")])
    for view in [bundle, overlay]:
        hidden, _ = redact(view, frozenset({"stamp"}))
        assert "919.92" not in json.dumps(hidden)
    assert "919.92" in json.dumps(bundle)


def test_derived_cascade_is_scoped_and_keeps_independent_observations():
    bundle = chain()
    other = copy.deepcopy(bundle["fields"])
    for field in other:
        field["name"] = field["path"] = "records[1]." + field["path"]
        for key in ["derivation", "provenance"]:
            if key in field:
                field[key]["inputs"] = ["records[1]." + v for v in field[key]["inputs"]]
    bundle["fields"].extend(other)
    fields = apply_decisions(bundle, [decision("a")])["fields"]
    assert fields[4:] == other
    assert fields[0]["normalized"] == "10.00" and "derivation" not in fields[0]
    for f in fields[1:3]:
        assert f["normalized"] is None and f["provenance"] is None
        assert "derivation" not in f and "DERIVATION_INVALIDATED" in f["reasons"]
