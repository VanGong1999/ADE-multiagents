"""Independent printed representations on repeated contract pages must remain visible."""

import json

import pytest
from tests.unit.extraction_helpers import Builder, page_artifacts
from tests.unit.test_contract_names import ENV, SCHEMA, fields

from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import RulesProvider, ScriptedTextLLM


def extract(pages, *providers):
    revision = Builder(pages).build()
    result = ExtractionEngine(SCHEMA, list(providers) or [RulesProvider()]).run(
        revision, page_artifacts(revision), ENV
    )
    amount = next(f for f in result.fields if f["name"] == "amount")
    sources = ([amount] if amount["evidence"] else []) + amount["alternatives"]
    if "cny_check" in amount:
        sources.append(amount["cny_check"])
    for obj in sources:
        ref = obj["citation"] if "citation" in obj else obj["evidence"][0]
        assert obj["raw"] == revision.text[slice(*ref["text_span"])]
    return amount


@pytest.mark.parametrize(
    ("form", "raw"),
    [
        ("本合同价款为{}元（人民币大写壹仟陆佰元整）", "1600"),
        ("1.3 本合同含税总金额为人民币{}元(大写:壹仟陆佰元整)。", "1,600.00"),
        ("合同价税合计：{}元〈大写 壹仟陆佰元整〉（含税）", "１６００．００"),
        ("5.3 技术服务费总额为人民币{}元（大写壹仟陆佰元整）（含税）", "1600"),
    ],
)
def test_currency_before_capitals(form, raw):
    f = extract([[form.format(raw)]])
    assert f["cny_check"]["status"] == "match"
    assert f["normalized"] in {"1600", "1600.00"} and raw in f["raw"]
    assert f["disposition"] == "needs_review"


@pytest.mark.parametrize("damage", ["违约金", "暂定", "上年度", "保证金", "分期", "预付", "原", "不含税"])
def test_not_a_total(damage):
    assert fields(damage + "合同价款为1600元（人民币大写壹仟陆佰元整）")["amount"]["normalized"] is None


@pytest.mark.parametrize(
    ("tail", "code"),
    [
        ("（大写：贰仟元整）", "CNY_WORDS_MISMATCH"),
        ("（人民币大写 柒仟?元整）", "CNY_WORDS_UNREADABLE"),
        ("（大写壹仟陆佰元整）（含税），其中不含税价为1500元，税额为90元。", "CNY_TAX_MISMATCH"),
        ("，其中不含税价为1500元，税额为90元。", "CNY_TAX_MISMATCH"),
    ],
)
@pytest.mark.parametrize("reverse", [True, False])
def test_bare_price_cannot_hide_a_later_contradiction(tail, code, reverse):
    pages = [["合同总价：1600.00元"], ["合同总金额为1600元" + tail]]
    if reverse:
        pages.reverse()
    f = extract(pages)
    assert f["normalized"] is None and code in f["reasons"]
    assert f["evidence"][0]["page_index"] == int(not reverse)
    assert f["alternatives"][0]["citation"]["page_index"] == int(reverse)
    assert f["disposition"] == "needs_review"


def test_late_conflict_even_beyond_display_cap():
    f = extract([["合同总金额：1600元"]] * 15 + [["合同总金额：1600元（大写：贰仟元整）"]])
    assert f["normalized"] is None and "CNY_WORDS_MISMATCH" in f["reasons"]
    assert f["evidence"][0]["page_index"] == 15
    assert len(f["alternatives"]) == 10


def test_model_citations_in_one_response_and_clipped_amount():
    def reply(prompt, ch, focus):
        return json.dumps(
            {"fields": [{"path": "amount", "value": "1600元", "atoms": ["p0-l0", "p0-l1"]}]}
        ).encode()

    f = extract([["合同总金额：1600元", "合同总金额：1600元（大写：贰仟元整）"]], ScriptedTextLLM(reply))
    assert f["normalized"] is None and f["cny_check"]["status"] == "mismatch"
    assert {e["atom_id"] for e in f["evidence"]} == {"p0-l0", "p0-l1"}
    assert not f["alternatives"]


def test_wrong_currency_or_modifiers_do_not_qualify():
    for tail in [
        "（大写壹仟陆佰元整）/月",
        "（大写壹仟陆佰元整），另加费用",
        "（大写壹仟陆佰元整）（不含税）",
    ]:
        assert fields("合同价款为1600元" + tail)["amount"]["normalized"] is None


def test_one_model_proposal_can_reference_more_than_one_real_page():
    def reply(prompt, ch, focus):
        if ch.index:
            return b'{"fields":[]}'
        return json.dumps(
            {
                "fields": [
                    {"path": "contract_no", "value": "WX-501", "atoms": ["p0-l0", "p0-l0"]},
                    {"path": "contract_no", "value": "WX-509", "atoms": ["p0-l1", "p1-l0"]},
                ]
            }
        ).encode()

    rev = Builder([["合同编号：WX-501", "合同编号：WX-509"], ["合同编号：WX-509"]]).build()
    result = ExtractionEngine(SCHEMA, [ScriptedTextLLM(reply)]).run(rev, page_artifacts(rev), ENV)
    f = next(f for f in result.fields if f["name"] == "contract_no")
    assert f["normalized"] == "WX-509" and "FIELD_CONFLICT" in f["reasons"]
    assert len(f["alternatives"]) == 1


@pytest.mark.parametrize("index", [0, 12])
@pytest.mark.parametrize("kind", ["digit", "prefix"])
def test_cue_selection_preserves_digit_holds_outside_preview(index, kind):
    revision = Builder(
        [["合同总价：1600.00元"] for _ in range(13)] + [["本合同价款为1600元（人民币大写壹仟陆佰元整）"]]
    ).build()
    atom = next(a for a in revision.pages[index].atoms if a.kind == "line")
    atom.attributes["amount_" + kind + "_alert"] = True
    result = ExtractionEngine(SCHEMA, [RulesProvider()]).run(revision, page_artifacts(revision), ENV)
    amount = next(f for f in result.fields if f["name"] == "amount")
    assert len(amount["alternatives"]) == 10
    assert amount["normalized"] is None and amount["disposition"] == "needs_review"
    assert ("AMOUNT_DIGIT_COUNT_MISMATCH" if kind == "digit" else "AMOUNT_PREFIX_AMBIGUOUS") in amount[
        "reasons"
    ]
