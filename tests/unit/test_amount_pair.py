"""A joint selection must follow geometry, exact spans, and actual independent observations."""

from types import SimpleNamespace

import pytest

from omniocr.agent_runtime.retrieve import EvidenceQuery, retrieve
from omniocr.review.amount_pair import amount_pair, band_agrees, selected_amount

IDS = ["a", "b"]
TOP = "2.7 合同价格为人民币（大写）肆万陆仟捌佰壹拾伍元整（￥46,8"
END = "15.00）（含税）"


def sample(first=TOP, last=END):
    lines = []
    candidates = []
    for i, text in enumerate((first, last)):
        y = 33 + 29 * i
        start = 0 if i == 0 else len(first) + 1
        line = dict(
            text=text,
            granularity="line",
            polygon=[[15, y], [620, y], [620, y + 18], [15, y + 18]],
            localization="native",
            page_index=0,
        )
        keys = []
        for engine in ("E09", "E10"):
            identity = engine + str(i)
            keys.append(identity)
            obs = {
                **line,
                "engine_id": engine,
                "attempt_id": engine,
                "candidate_id": identity,
                "raw_artifact_id": "raw-" + engine,
            }
            if engine == "E09":
                obs["text"] = text.replace("人民币", "人民 币").replace(",", "，").replace("￥", "¥")
            candidates.append(obs)
        lines.append(
            dict(
                **line,
                atom_id=IDS[i],
                parent_id="column",
                kind="line",
                candidate_ids=keys,
                reading_order=i,
                text_span=[start, start + len(text)],
            )
        )
    return dict(
        fields=[
            dict(name="amount", type="number", unit="CNY", critical=True, evidence=[], disposition="missing")
        ],
        page_artifacts={"0": "render"},
        document=dict(
            text=first + "\n" + last,
            text_stream_id="original",
            document_id="doc",
            revision=3,
            source_sha256="abc",
            pages=[dict(page_index=0, atoms=lines)],
            candidates=candidates,
        ),
    )


@pytest.mark.parametrize(
    "suffix",
    [
        "。",
        "。其中不含税价格人民币（大写）肆万",
        "，其中，不含税人民币肆万元",
        "，其中不含税价为44000元，税额为2815元。",
    ],
)
def test_two_origins_keep_printed_separator_and_check_amount(suffix):
    bundle = sample(last=END + suffix)
    proof = amount_pair(bundle, IDS, None)
    assert proof and proof.view == dict(
        atoms=IDS,
        engines=["E09", "E10"],
        head="￥46,8",
        tail="15.00",
        value="46815.00",
        words="肆万陆仟捌佰壹拾伍元整",
    )
    assert all(ref["granularity"] == "line" for ref in proof.figures)


@pytest.mark.parametrize(
    "suffix",
    ["，其中不含税价为44000元，税额为2816元。", "，其中不含税金额另付", "，另付履约保证金", "至到期日"],
)
def test_joint_selection_does_not_consume_a_contradictory_or_ambiguous_tax_tail(suffix):
    assert amount_pair(sample(last=END + suffix), IDS, None) is None


@pytest.mark.parametrize(
    "problem",
    [
        "first",
        "number",
        "page",
        "localization",
        "parent",
        "far",
        "other_column",
        "alternative",
        "coverage",
        "different_origins",
        "different_attempts",
        "moved_candidate",
        "imprecise_candidate",
        "duplicate_clause",
        "no_artifact",
        "unverified_band",
        "foreign_currency",
        "atom_span",
        "approval_not_required",
        "cross_record",
    ],
)
def test_requires_coherent_source_lines(problem):
    bundle = sample()
    doc = bundle["document"]
    lines = doc["pages"][0]["atoms"]
    first, second = lines
    cand = doc["candidates"][-1]
    field = bundle["fields"][0]
    if problem == "first":
        first["text"] = TOP.replace("8", "7")
    if problem == "number":
        cand["text"] = END.replace("15", "1 5")
    if problem == "page":
        second["page_index"] = 1
    if problem == "localization":
        second["localization"] = "derived"
    if problem == "parent":
        second["parent_id"] = "other"
    if problem == "far":
        second["polygon"] = [[x, y + 100] for x, y in second["polygon"]]
    if problem == "other_column":
        second["polygon"] = [[x + 700, y] for x, y in second["polygon"]]
    if problem == "alternative":
        field["alternatives"] = [{}]
    if problem == "coverage":
        first["candidate_ids"] = []
    if problem == "different_origins":
        first["candidate_ids"] = ["E090"]
        second["candidate_ids"] = ["E101"]
    if problem == "different_attempts":
        for c in doc["candidates"][-2:]:
            c["attempt_id"] = "new"
    if problem == "moved_candidate":
        cand["polygon"] = [[x + 650, y] for x, y in cand["polygon"]]
    if problem == "imprecise_candidate":
        cand["localization"] = "unavailable"
    if problem == "duplicate_clause":
        lines.append({**first, "atom_id": "other", "reading_order": 5})
    if problem == "no_artifact":
        bundle["page_artifacts"] = {}
    if problem == "unverified_band":
        bundle["repair"] = {"price_bands": [{"atom_id": "a"}]}
    if problem == "foreign_currency":
        bundle = sample(first=TOP.replace("￥", "$"))
    if problem == "atom_span":
        second["text_span"][1] -= 1
    if problem == "approval_not_required":
        field["critical"] = False
    if problem == "cross_record":
        bundle["split"] = {"ranges": [{}]}
    assert amount_pair(bundle, IDS, None) is None


@pytest.mark.parametrize(
    "problem",
    [
        "none",
        "stale_text",
        "page_removed",
        "changed_vertex",
        "removed_candidate",
        "new_raw",
        "purged",
        "partial",
        "reverse",
        "scope",
        "wrong_value",
    ],
)
def test_reconstruct_before_authorizing_or_exporting(problem):
    bundle = sample()
    proof = amount_pair(bundle, IDS, None)
    observed = retrieve(bundle, EvidenceQuery(required=IDS))
    receipt = SimpleNamespace(
        coverage={**observed.coverage, "selection_version": 2},
        handles=observed.handles(),
        digest=proof.digest,
        purged_at=None,
    )
    value = proof.view["value"]
    doc = bundle["document"]
    if problem == "stale_text":
        doc["text"] = doc["text"].replace("￥", "¥")
    if problem == "page_removed":
        bundle["page_artifacts"] = {}
    if problem == "changed_vertex":
        doc["pages"][0]["atoms"][0]["polygon"][0][1] += 1
    if problem == "removed_candidate":
        doc["candidates"].pop()
    if problem == "new_raw":
        doc["candidates"][0]["raw_artifact_id"] = "changed"
    if problem == "purged":
        receipt.purged_at = True
    if problem == "partial":
        receipt.coverage["complete"] = False
    if problem == "reverse":
        receipt.handles.reverse()
    if problem == "wrong_value":
        value = "15.00"
    checked = selected_amount(bundle, receipt, value, pages=set() if problem == "scope" else None)
    assert bool(checked) == (problem == "none")


def test_readings_do_not_outvote_conflicts():
    proof = amount_pair(sample(), IDS, None)
    band = {"role": "gross", "status": "match", "computed": "46815.00"}
    assert band_agrees(band, proof)
    for change in [
        {"computed": "46816.00"},
        {"status": "ambiguous"},
        {"tax_status": "mismatch"},
        {"first_read": {"status": "unclear"}},
        {"first_read": {"status": "match", "words_status": "mismatch"}},
    ]:
        assert not band_agrees({**band, **change}, proof)
