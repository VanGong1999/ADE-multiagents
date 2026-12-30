"""An incomplete date remains a review target even if a form prints the same fragment twice."""

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider

HEADING = "签订日期：203-4-"
PAIR = ["签订日期：203-4-6", "签订日期：203-4-6"]
MARK = "DATE_ISOLATED_HEADING"


def extract(pages):
    rev = Builder(pages).build()
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    row = next(f for f in result.fields if f["name"] == "sign_date")
    for raw, ref in [
        (row["raw"], row["evidence"][0]),
        *[(a["raw"], a["citation"]) for a in row["alternatives"]],
    ]:
        assert rev.text[slice(*ref["text_span"])] == raw
    return row


@pytest.mark.parametrize("index", [0, 1, 2])
def test_unreadable_repetition_does_not_choose_the_reread_page(index):
    pages = [PAIR, ["服务说明"]]
    pages.insert(index, [HEADING])
    field = extract(pages)
    assert field["raw"] == "203-4-" and field["evidence"][0]["page_index"] == index
    assert field["normalized"] is None and field["disposition"] == "needs_review"
    assert {MARK, "FIELD_CONFLICT", "DATE_UNPARSEABLE"} <= set(field["reasons"])
    assert len(field["alternatives"]) == 2
    assert all(o["raw"] == "203-4-6" for o in field["alternatives"])


@pytest.mark.parametrize(
    "lines",
    [
        [["原合同" + HEADING], PAIR],
        [["甲方" + HEADING], PAIR],
        [[HEADING, "签订日期："], PAIR],
        [[HEADING], [HEADING], PAIR],
        [[HEADING], [PAIR[0]]],
        [[HEADING, *PAIR]],
        [["签订日期：损坏"], PAIR],
        [[HEADING], ["签订日期：2030-04-06", *PAIR]],
        [[HEADING], ["签订日期：2030年4月", *PAIR]],
    ],
)
def test_no_scope_change_for_qualified_ambiguous_or_parseable_dates(lines):
    field = extract(lines)
    assert MARK not in field["reasons"]
    if "2030" in str(lines):
        assert field["normalized"] in {"2030-04", "2030-04-06"}


@pytest.mark.parametrize(
    "locale,tip",
    [("zh-CN", "先核对单独列出的签署日期"), ("en", "Check the standalone signing date first")],
)
def test_batch_export_uses_the_specific_instruction(locale, tip):
    import io
    import zipfile

    from omniocr.exports.workbook import BatchWorkbook

    row = extract([PAIR, ["附件"], ["本协议签署时间：２０３．０９．"]])
    book = BatchWorkbook(locale)
    book.append(
        {
            "source_filename": "demo.pdf",
            "revision": 1,
            "job_id": "job",
            "document_id": "doc_test",
            "revision_sha256": "f" * 64,
            "export_id": "export",
            "sha256": "e" * 64,
        },
        {"fields": [row], "document": {"pages": [{}, {}, {}]}},
        [("field:sign_date", "open", row["reasons"], None, "item")],
        True,
    )
    with zipfile.ZipFile(io.BytesIO(book.render())) as archive:
        assert archive.testzip() is None
        assert any(tip.encode() in archive.read(name) for name in archive.namelist())
