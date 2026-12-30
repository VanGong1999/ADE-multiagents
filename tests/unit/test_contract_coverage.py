"""Pre-review counts must not depend on display caps or expose source material."""

import json

import pytest
from tests.unit.test_contract_names import ENV, SCHEMA

from omniocr.agent_runtime.handoffs import InvalidHandoff, check_port
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import Reply, RulesProvider
from omniocr.extraction.synthetic import Builder, page_artifacts
from omniocr.observability.trace import _quality_summary
from omniocr.storage.models import WorkItem

EMPTY = dict(proposed=0, grounded=0, normalized=0, selected=False, conflict=False)


def extract(*lines):
    doc = Builder([list(lines)]).build()
    return ExtractionEngine(SCHEMA, [RulesProvider()]).run(doc, page_artifacts(doc), ENV)


def test_all_supported_occurrences_before_truncation():
    run = extract(*(f"合同编号：ABC-{i:05}" for i in range(15)))
    code = next(f for f in run.fields if f["path"] == "contract_no")
    assert len(code["alternatives"]) == 10
    assert run.log.contract_coverage == {
        "contract_no": dict(proposed=15, grounded=15, normalized=15, selected=True, conflict=True),
        "sign_date": EMPTY,
        "amount": EMPTY,
    }
    assert code["p_correct"] is None and code["disposition"] == "needs_review"


def test_literal_amount_rejected_and_date_repeated():
    run = extract("合同总价：3,O00.00元", "签订日期：2026年5月1日", "签订日期：2026-05-01")
    assert run.log.contract_coverage["amount"] == dict(EMPTY, proposed=1, grounded=1)
    assert run.log.contract_coverage["sign_date"] == dict(
        proposed=2, grounded=2, normalized=2, selected=True, conflict=False
    )


def test_extractor_proposal_without_visible_source():
    doc = Builder([["条款与附件"]]).build()

    def propose(p, ch, focus):
        item = dict(path="amount", value="4242.00", atoms=[ch.entries()[0][0]])
        return Reply(json.dumps({"fields": [item]}).encode())

    run = ExtractionEngine(SCHEMA, [RulesProvider()]).run(doc, page_artifacts(doc), ENV, propose)
    assert run.log.contract_coverage["amount"] == dict(EMPTY, proposed=1)


def payload():
    summary = dict(
        schema_pin=dict(source="template", name="purchase_contract", digest=SCHEMA.digest),
        providers=["rules"],
        arrays={},
        chunks=1,
        calls=[],
        failed_chunks=[],
        rejected=[],
        warnings=[],
        reasks=0,
        usage={},
    )
    return dict(extraction=summary, fields=[], instruction_like_atoms=[], denied_document_tools=[])


def render(data, status="succeeded"):
    return _quality_summary(WorkItem(stage="extract", status=status, result=data))


def test_read_historical_receipt_preserves_absence():
    old = check_port("extract", payload())
    assert "contract_coverage" not in old["extraction"]
    assert render(old) is None
    assert check_port("extract", old) == old


@pytest.mark.parametrize("status", ["succeeded", "partial", "failed", "pending", "running"])
def test_projection_is_counts_only(status):
    receipt = payload()
    report = extract("签署日期：2026年11月10日", "合同编号：LOCAL-111").log.contract_coverage
    receipt["extraction"]["contract_coverage"] = report
    receipt["fields"] = [{"raw": "never disclose", "normalized": "never disclose"}]
    data = check_port("extract", receipt)
    result = render(data, status)
    if status in {"partial", "succeeded"}:
        assert result == {"contract_coverage": report}
        assert "disclose" not in json.dumps(result)
    else:
        assert result is None


@pytest.mark.parametrize(
    "bad",
    [
        {"extra": "secret"},
        {"proposed": True},
        {"proposed": -1},
        {"proposed": 2_400_001},
        {"grounded": 1},
        {"normalized": 1},
        {"conflict": True},
        {"selected": True},
        {"selected": 1},
        {"conflict": "true"},
        {"proposed": 1, "grounded": 1, "conflict": True},
    ],
)
def test_invalid_counts_block_handoff_and_trace(bad):
    data = payload()
    data["extraction"]["contract_coverage"] = {"amount": EMPTY | bad}
    with pytest.raises(InvalidHandoff):
        check_port("extract", data)
    assert render(data) is None


def test_no_untrusted_field_labels_in_trace():
    data = payload()
    data["extraction"]["contract_coverage"] = {"secret": EMPTY}
    assert render(data) is None
    with pytest.raises(InvalidHandoff):
        check_port("extract", data)
