import pytest
from tests.unit.extraction_helpers import Builder, box, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider


def amount(value="￥12000.00 大写（人民币）: 壹万贰仟元整", label="合计", gap=35, shift=0, headers=True):
    items = ["数量", "单价（元）", "金额（元）"] if headers else []
    rev = Builder([[*items, label, value]]).build()
    a, b = [x for x in rev.pages[0].atoms if x.kind == "line"][-2:]
    y = a.polygon[0][1] + shift
    x = a.polygon[1][0] + gap
    atoms = rev.pages[0].atoms
    atoms[atoms.index(b)] = b.model_copy(update={"polygon": box(x, y, x + 300, y + 20)})
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(rev, page_artifacts(rev), ENV)
    field = next(f for f in result.fields if f["path"] == "amount")
    if field.get("cny_check"):
        for ref, raw in (
            (field["evidence"][0], field["raw"]),
            (field["cny_check"]["citation"], field["cny_check"]["raw"]),
        ):
            assert rev.text[slice(*ref["text_span"])] == raw
    return field


def test_same_row_printed_total():
    f = amount()
    assert f["normalized"] == "12000.00" and f["disposition"] == "needs_review"
    assert f["cny_check"]["status"] == "match"
    wrong = amount("￥13000.00 大写（人民币）: 壹万贰仟元整")
    assert wrong["normalized"] is None and wrong["cny_check"]["status"] == "mismatch"


@pytest.mark.parametrize(
    "opts",
    [
        {"label": "本页合计"},
        {"label": "小计"},
        {"gap": 500},
        {"shift": 25},
        {"headers": False},
        {"value": "￥12000.00 大写（人民币）: 壹万贰仟元整/年"},
    ],
)
def test_unrelated_amount(opts):
    assert amount(**opts)["normalized"] is None
