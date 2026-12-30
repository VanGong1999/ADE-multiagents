"""The invoice-specific exception cannot turn an arbitrary number into a field."""

import pytest

from omniocr.domain.states import QualityDisposition
from omniocr.extraction.synthetic import Builder
from omniocr.repair.accept import NewLine, accept_invoice_label
from omniocr.repair.actions import Capabilities, cascade
from omniocr.repair.diagnose import diagnose

pytestmark = pytest.mark.unit

MISSING = {"name": "invoice_no", "reasons": ["FIELD_NOT_FOUND"]}
GAP = {"coverage": {"0": {"status": "gaps", "gap_regions": [[0, 40, 10, 60]]}}}
HEADER = ["发票代码:123456789012", "要号码00123456", "开票日期:2024年02月29日"]


def header(pages):
    rev = Builder(pages).build()
    for i, a in enumerate(rev.pages[0].atoms):
        if a.kind == "line":
            rev.pages[0].atoms[i] = a.model_copy(
                update=dict(candidate_ids=["src-" + a.atom_id], disposition=QualityDisposition.PROVISIONAL)
            )
    return rev


def test_reuse_one_call_only_for_localized_left_edge_gap():
    rev = header([HEADER])
    [diag] = diagnose(rev, GAP, {}, [MISSING], invoice_template=True)
    assert diag.kind == "invoice_label" and diag.critical_field
    caps = Capabilities({"A": "a", "E09": "local"}, frozenset({"A", "E09"}))
    actions = cascade(diag, caps, {"a", "local"})
    assert [a.kind for a in actions] == ["roi_recognize", "human_review"]
    assert actions[0].params == {"engine": "E09", "layout": "line"}
    assert not diagnose(rev, {}, {}, [MISSING], invoice_template=True)
    for params in [{}, {"invoice_template": True, "pending_split": True}]:
        assert diagnose(rev, GAP, {}, [MISSING], **params)[0].kind == "missing_region"
    for f in [MISSING | {"raw": "00123456"}, MISSING | {"alternatives": ["x"]}, {"name": "invoice_no"}]:
        assert diagnose(rev, GAP, {}, [f], invoice_template=True)[0].kind == "missing_region"
    for pages in [
        [HEADER, HEADER],
        [HEADER + ["发票号码：11111111"]],
        [HEADER[:2] + ["开票日期:2025年02月29日"]],
    ]:
        assert diagnose(header(pages), GAP, {}, [MISSING], invoice_template=True)[0].kind == "missing_region"
    rev.pages[0].atoms[1].candidate_ids.append("another")
    assert diagnose(rev, GAP, {}, [MISSING], invoice_template=True)[0].kind == "missing_region"


@pytest.mark.parametrize(
    "text",
    [
        "电话号码:00123456",
        "客户号码00123456",
        "号码0012 3456",
        "号码1234567",
        "号码:00O23456",
        "发票号码:00123456",
        "账号00123456",
    ],
)
def test_no_alias_for_other_numbers(text):
    rev = header([[HEADER[0], text, HEADER[2]]])
    assert diagnose(rev, GAP, {}, [MISSING], invoice_template=True)[0].kind == "missing_region"


def test_reread_needs_exact_digits_and_both_regions():
    def verdict(*lines):
        return accept_invoice_label((20, 20, 150, 40), HEADER[1], (10, 20, 20, 40), (0, 0, 170, 60), lines)

    def line(text="发票号码：00123456", box=(10, 20, 150, 40)):
        return NewLine("re-read", text, box, "local")

    assert verdict(line()).accepted
    assert not verdict().accepted and not verdict(line(), line()).accepted
    for box in (None, (10, 40, 150, 60), (20, 20, 150, 40), (10, 20, 80, 40), (-10, 20, 150, 40)):
        assert not verdict(line(box=box)).accepted
    for text in [
        "发票号码:00123457",
        "发票号码:000123456",
        "发票号码:0012345",
        "号码:00123456",
        "发票号码:0012 3456",
        "发票号码:00123456 1",
        "原发票号码:00123456",
        "发票号码:⁰0123456",
    ]:
        assert not verdict(line(text)).accepted
