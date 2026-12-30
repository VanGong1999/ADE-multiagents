import io

import openpyxl
import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields
from tests.unit.test_stacked_contract_totals import DIGITS, TITLE, WORDS

from omniocr.exports.projection import redact
from omniocr.exports.workbook import BatchWorkbook
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider


def bundle():
    rev = Builder([[TITLE, WORDS, DIGITS, "公开样例 / 金额核对"]]).build()
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    return {
        "document": rev.model_dump(mode="json"),
        "fields": [f for f in result.fields if f["name"] == "amount"],
    }


@pytest.mark.parametrize(
    "heading", ["公开样例 / 金额核对", "合同总价核验", "金额 复核记录", "合同金额校验表", "价税合计检查"]
)
def test_ignore_navigation_headings(heading):
    amount = fields(TITLE, WORDS, DIGITS, heading)["amount"]
    assert amount["normalized"] == "31000.00" and not amount["alternatives"]
    assert "FIELD_CONFLICT" not in amount["reasons"]


@pytest.mark.parametrize("extra", ["合同金额：见附件", "合同总价：核对后确认", "合同金额：￥910.00"])
def test_retain_uncertain_and_disputed_prices(extra):
    amount = fields(TITLE, WORDS, DIGITS, extra)["amount"]
    assert "FIELD_CONFLICT" in amount["reasons"] and amount["alternatives"]


def test_hide_stacked_value_when_only_caption_is_restricted():
    data = bundle()
    atom = next(a for a in data["document"]["pages"][0]["atoms"] if a["atom_id"] == "p0-l0")
    atom["kind"] = "stamp"
    masked, _ = redact(data, frozenset({"stamp"}))
    f = masked["fields"][0]
    assert f["normalized"] is None and f["raw"] is None and not f["evidence"]
    assert "REDACTED_BY_ACL" in f["reasons"] and "cny_check" not in f
    assert data["fields"][0]["cny_check"]["header"]["raw"] == TITLE


@pytest.mark.parametrize(
    "locale,sheet,role", [("en", "Evidence", "Price clause"), ("zh-CN", "证据定位", "金额条款")]
)
def test_workbook_indexes_all_three_physical_anchors(locale, sheet, role):
    data = bundle()
    book = BatchWorkbook(locale)
    meta = dict.fromkeys(
        ["source_filename", "job_id", "document_id", "revision_sha256", "export_id", "sha256"], "doc"
    )
    meta["revision"] = 1
    book.append(meta, data, [], True)
    loaded = openpyxl.load_workbook(io.BytesIO(book.render()))
    rows = list(loaded[sheet].values)[1:]
    assert len(rows) == 3 and len({r[5] for r in rows}) == 3
    assert [r[5] for r in rows if r[3] == role] == [
        data["fields"][0]["cny_check"]["header"]["citation"]["atom_id"]
    ]
