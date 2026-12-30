"""Reject handoffs that cross physical boundaries, even if referenced paths exist."""

import pytest

from omniocr.operations.splits import SplitPin, SplitRequest, SplitResult

pytestmark = pytest.mark.unit


def test_split_verifies_derived_inputs_and_citations():
    request = SplitRequest(
        revision=1,
        revision_sha256="a" * 64,
        ranges=[dict(start=i, end=i + 1, template="purchase_receipt") for i in range(2)],
    )
    pin = SplitPin(request=request, digests=request.schemas(), input_id="private", input_sha256="b" * 64)
    result = SplitResult(
        source_revision=1,
        source_revision_sha256=request.revision_sha256,
        ranges=[
            dict(
                **seg.model_dump(), index=i, digest=pin.digests[seg.template], fields=2, chunks=1, failures=0
            )
            for i, seg in enumerate(request.ranges)
        ],
    )
    fields = [
        dict(
            name=f"records[{i}].{key}",
            path=f"records[{i}].{key}",
            schema_path=f"records[{i}].{key}",
            evidence=[{"page_index": i}],
        )
        for i in range(2)
        for key in ("subtotal", "total")
    ]
    fields[1]["derivation"] = {"inputs": ["records[0].subtotal"]}
    result.validate_against(pin, fields)
    fields[1]["alternatives"] = [{"citation": {"page_index": 1}}]
    with pytest.raises(ValueError, match="cross-record evidence"):
        result.validate_against(pin, fields)
    fields[1].pop("alternatives")
    for key in ("derivation", "provenance"):
        for bad in ("records[1].subtotal", "records[0].absent", "records[0].total"):
            fields[1][key] = {"inputs": [bad]}
            with pytest.raises(ValueError, match="invalid record dependency"):
                result.validate_against(pin, fields)
        fields[1].pop(key)


def test_failed_page_must_be_retained_unassigned():
    pages = [dict(page_index=0, outcome="ok"), dict(page_index=1, outcome="failed")]
    args = dict(revision=1, revision_sha256="a" * 64)
    segment = dict(start=0, end=2, template="purchase_receipt")
    with pytest.raises(ValueError, match="FAILED_PAGE_IN_SPLIT"):
        SplitRequest(**args, ranges=[segment]).check_pages(pages)
    SplitRequest(**args, ranges=[dict(segment, end=1), dict(start=1, end=2, template=None)]).check_pages(
        pages
    )
