from tests.unit.test_contract_holdout import result, sample

from omniocr.domain.evidence import CitationIndex
from omniocr.domain.ir import DocumentRevision
from omniocr.operations.field_review import review_pair


def reading(engine, *, page=1, render="c", text="500"):
    bundle = result(sample())
    doc = bundle["document"]
    field = bundle["fields"][0]
    ev = field["evidence"][0]
    ev.update(page_index=page, candidate_id="c", artifact_id=f"page{page + 1}")
    atom = doc["pages"][1].pop("atoms")[0]
    atom.update(page_index=page, candidate_ids=["c"])
    doc["pages"][page].update(atoms=[atom], render_sha256=render * 64)
    doc.update(
        candidates=[
            dict(
                candidate_id="c",
                engine_id=engine,
                engine_version=None,
                attempt_id="a",
                page_index=page,
                granularity="block",
                text=text,
                polygon=ev["polygon"],
                localization="native",
            )
        ]
    )
    field.update(type="money", unit="CNY")
    return CitationIndex(DocumentRevision.model_validate(doc)), field


def test_matching_fields_need_disjoint_engines_and_exact_citations():
    a, x = reading("E04")
    b, y = reading("E01")
    assert review_pair(a, b, x, y) == "dual"
    assert review_pair(a, a, x, x) == "engine"
    for index, field, expected in [
        (*reading("E01", page=0), "page"),
        (*reading("E01", render="d"), "render"),
        (*reading("E01", text="600"), "unknown"),
        (*reading("PDF_TEXT"), "unknown"),
        (b, dict(y, unit="USD"), "unit"),
        (b, dict(y, raw="USD500"), "unit"),
        (b, dict(y, role="seller"), "role"),
        (b, dict(y, evidence=[]), "unknown"),
        (b, dict(y, evidence=y["evidence"] * 2), "unknown"),
    ]:
        assert review_pair(a, index, x, field) == expected


def test_unknown_custom_engine_does_not_supply_independent_confirmation():
    a, x = reading("X_first_123456789abc")
    b, y = reading("E04")
    assert review_pair(a, b, x, y) == "unknown"


def test_shared_custom_presets_use_first_pass_receipts_and_reject_stale_candidates():
    from omniocr.operations.ocr_sources import custom_families

    left, right = "X_original_123456789abc", "X_copy_cba987654321"
    a, x = reading(left)
    b, y = reading(right)
    left_map = {(1, left): "glm-ocr"}
    assert review_pair(a, b, x, y, (left_map, {(1, right): "glm-ocr"})) == "engine"
    assert review_pair(a, b, x, y, (left_map, {(1, right): "hunyuan-ocr"})) == "dual"
    assert review_pair(a, b, x, y, (left_map, {(0, right): "hunyuan-ocr"})) == "unknown"
    c = dict(engine_id=left, page_index=1, engine_version="123456789abc", raw_artifact_id="raw")
    receipt = dict(
        status="ok",
        scope="offline_real",
        engine=left,
        engine_version=c["engine_version"],
        lineage="glm-ocr",
        raw_artifact_id="raw",
    )
    records = {"1": {left: receipt}}
    assert custom_families({"candidates": [c]}, records) == left_map
    for patch in [dict(raw_artifact_id="other"), dict(engine_version="other")]:
        assert not custom_families({"candidates": [c, dict(c, **patch)]}, records)
    for patch in [dict(status="failed"), dict(scope="mock"), dict(lineage=None), dict(engine=right)]:
        assert not custom_families({"candidates": [c]}, {"1": {left: dict(receipt, **patch)}})


def test_numeric_cny_fields_check_the_full_source_context_on_old_revisions():
    a, x = reading("E01")
    x["type"] = "number"
    for text in ("500万元", "500美元", "500%", "500元/件", "−￥500", "500元"):
        b, y = reading("E04", text=text)
        doc = b.doc.model_dump(mode="json")
        doc["text"] = text
        atom = doc["pages"][1]["atoms"][0]
        atom.update(text=text, text_span=[0, len(text)])
        start = text.index("500")
        y["type"] = "number"
        y["evidence"][0]["text_span"] = [start, start + 3]
        index = CitationIndex(DocumentRevision.model_validate(doc))
        assert index.quote(y["evidence"][0], "500")
        assert review_pair(a, index, x, y) == ("dual" if text == "500元" else "unknown")
