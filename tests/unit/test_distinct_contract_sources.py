import json

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider, ScriptedTextLLM


def extract(pages, *providers):
    rev = Builder(pages).build()
    output = ExtractionEngine(SCHEMA, [RulesProvider(), *providers]).run(rev, page_artifacts(rev), ENV)
    return {f["name"]: f for f in output.fields}, output.log


def test_reasking_cannot_create_a_majority_or_touch_other_fields():
    main = "GF-1203"
    other = "GF-1208"
    pages = [[f"合同编号：{main}", f"合同编号：{other}", "2027-01-11"], [f"合同编号：{main}"]]

    def reply(prompt, ch, focus):
        rows = [{"path": "contract_no", "value": other, "atoms": ["p0-l1"]}] * 16
        if focus:
            rows.append({"path": "sign_date", "value": "2027-01-11", "atoms": ["p0-l2"]})
        return json.dumps({"fields": rows}).encode()

    out, log = extract(pages, ScriptedTextLLM(reply))
    f = out["contract_no"]
    assert f["normalized"] == main and "FIELD_CONFLICT" in f["reasons"]
    assert f["disposition"] == "needs_review"
    assert [a["atom_id"] for a in f["alternatives"]] == ["p0-l1", "p1-l0"]
    assert log.reasks == 1 and log.rejected[-1]["reason"] == "OUTSIDE_REASK_FOCUS"
    assert not out["sign_date"]["evidence"] and not out["sign_date"]["normalized"]


def test_repeated_content_on_one_page_does_not_beat_distinct_page_locations():
    out, log = extract([["合同编号：AB-079"] * 9, ["合同编号：AB-070"], ["合同编号：AB-070"]])
    field = out["contract_no"]
    assert field["normalized"] == "AB-070"
    assert field["disposition"] == "needs_review" and "FIELD_CONFLICT" in field["reasons"]
    assert len(field["alternatives"]) == 10 and log.reasks == 0


@pytest.mark.parametrize(
    "label", ["原合同编号", "旧合同号码", "关联合同编码", "上期合同编号", "Previous Contract No"]
)
def test_references_do_not_replace_current_identifier(label):
    f = fields(f"{label}：AX-004", "本合同编号：BX-008")["contract_no"]
    assert f["normalized"] == "BX-008" and not f["alternatives"]
    assert f["raw"] == "BX-008" and f["evidence"][0]["atom_id"] == "p0-l1"


@pytest.mark.parametrize("bad", ["合同价款：结算方式如下", "合同金额：双方另议", "合同总价：见明细"])
def test_amount_heading_does_not_hide_explicit_supported_price(bad):
    out, _ = extract([[bad], [bad], ["本合同含税总价：53000.00元"]])
    f = out["amount"]
    assert f["raw"] == "53000.00元" and f["normalized"] == "53000.00"
    assert f["evidence"][0]["page_index"] == 2
    assert "FIELD_CONFLICT" in f["reasons"] and f["disposition"] == "needs_review"
    assert len(f["alternatives"]) == 2


def test_bad_tax_or_written_amount_still_vetoed():
    f = fields("合同价款：另有约定", "合同总价：129.00元（大写：壹佰元整）")["amount"]
    assert f["normalized"] is None
    assert set(f["reasons"]) >= {"CNY_WORDS_MISMATCH", "FIELD_CONFLICT"}


def test_payment_heading_is_excluded_before_comparison():
    out, _ = extract([["合同价款：支付方式如下"], ["本合同总价：81000元"]])
    field = out["amount"]
    assert field["normalized"] == "81000" and "FIELD_CONFLICT" not in field["reasons"]
    assert not field["alternatives"] and field["disposition"] == "needs_review"
