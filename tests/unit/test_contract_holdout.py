import pytest
from tools.contract_holdout import KINDS, Label, Reference, evaluate, read_local


def sample():
    fields = {key: Label(status="absent") for key in KINDS}
    fields["amount"] = Label(status="value", page=2, value="500.00")
    fields["signer"] = Label(status="unreadable")
    fields["party_a"] = Label(status="conflict")
    return Reference(sha="a" * 64, pages=2, fields=fields)


def test_blind_scoring_counts_omissions_wrong_pages_and_unsafe_accepts():
    ref = sample()
    excluded = {"b" * 64}
    empty = evaluate([ref], excluded, [])
    assert empty["missing_results"] == 1 and empty["fields"]["amount"]["covered"] == 0
    bundle = result(ref)
    f = bundle["fields"][0]
    evidence = f["evidence"][0]
    report = evaluate([ref], excluded, [bundle])["fields"]
    assert report["amount"] == {
        "value": 1,
        "normalized_match": 1,
        "strict_match": 0,
        "covered": 1,
        "matched_on_page": 0,
        "unsafe_accept": 1,
    }
    assert report["signer"]["unsafe_accept"] == report["signer"]["unsupported_prediction"] == 1
    evidence["page_index"] = 1
    assert evaluate([ref], excluded, [bundle])["fields"]["amount"]["matched_on_page"] == 1

    for change in [
        dict(artifact_id="page1"),
        dict(document_id="other"),
        dict(revision=2),
        dict(candidate_id="other"),
        dict(atom_id="other"),
        dict(text_stream_id="other"),
        dict(source_sha256="d" * 64),
        dict(text_span=[-3, 3]),
        dict(polygon=[[0, 0], [1, 0], [1, 1]]),
    ]:
        f["evidence"] = [dict(evidence, **change)]
        score = evaluate([ref], excluded, [bundle])["fields"]["amount"]
        assert score["matched_on_page"] == 0 and score["unsafe_accept"] == 1
    ref.pages = 3
    with pytest.raises(ValueError, match="result pages"):
        evaluate([ref], excluded, [bundle])


def test_disjoint_complete_references_only(tmp_path):
    ref = sample()
    for docs, excluded in [([ref], {ref.sha}), ([ref, ref], {"b" * 64}), ([ref], set())]:
        with pytest.raises(ValueError):
            evaluate(docs, excluded, [])
    del ref.fields["amount"]
    with pytest.raises(ValueError):
        evaluate([ref], {"b" * 64}, [])
    data = tmp_path / "annotations.json"
    data.write_text('{"page":1,"page":2}')
    with pytest.raises(ValueError):
        read_local(data)


def result(ref):
    evidence = {"page_index": 0, "polygon": [[1, 1], [2, 1], [2, 2], [1, 2]], "text_span": [0, 3]}
    evidence.update(
        document_id="doc",
        revision=1,
        atom_id="amount",
        source_sha256=ref.sha,
        artifact_id="page2",
        candidate_id=None,
        transform_chain_id=None,
        text_stream_id="stream",
        granularity="block",
        localization="native",
        error_bound_px=None,
    )
    f = {
        "name": "amount",
        "raw": "500",
        "normalized": "500",
        "evidence": [evidence],
        "disposition": "accepted",
    }
    bundle = {"document": {"text": "500", "source_sha256": ref.sha}, "fields": [f, dict(f, name="signer")]}
    page = dict(
        page_index=0,
        width_px=10,
        height_px=10,
        render_dpi=200,
        render_artifact_id="page1",
        render_sha256="c" * 64,
        outcome="ok",
        failure_reason=None,
    )
    atom = dict(
        atom_id="amount",
        page_index=1,
        parent_id=None,
        kind="block",
        reading_order=0,
        granularity="block",
        localization="native",
        polygon=evidence["polygon"],
        text="500",
        text_span=[0, 3],
    )
    bundle["document"].update(
        document_id="doc",
        revision=1,
        text_stream_id="stream",
        pages=[page, dict(page, page_index=1, render_artifact_id="page2", atoms=[atom])],
    )
    return bundle


def test_rates_include_missing_documents_and_leave_empty_buckets_undefined():
    ref = sample()
    other = ref.model_copy(update={"sha": "c" * 64})
    stats = evaluate([ref, other], {"b" * 64}, iter([result(ref)]))
    assert stats["missing_results"] == 1
    assert stats["rates"]["amount"] == dict(
        covered=0.5, strict_match=0, normalized_match=0.5, matched_on_page=0
    )
    assert stats["rates"]["signer"]["covered"] is None


def test_blind_scoring_rejects_human_decisions_and_later_versions():
    ref = sample()
    for patch in [{"review": {}}, {"reasons": ["REVIEW_CORRECTED"]}]:
        bundle = result(ref)
        bundle["fields"][0].update(patch)
        with pytest.raises(ValueError, match="unreviewed"):
            evaluate([ref], {"b" * 64}, [bundle])
    bundle = result(ref)
    bundle["document"]["revision"] = 2
    with pytest.raises(ValueError, match="unreviewed"):
        evaluate([ref], {"b" * 64}, [bundle])


def test_form_prevents_overlap_duplicate_and_replacement(tmp_path):
    import hashlib
    import json

    from tools.contract_form import build_form

    from omniocr.data_factory.synth import generate

    pdf = tmp_path / "contract #1.pdf"
    pdf.write_bytes(generate(39, pages=2).pdf)
    output = tmp_path / "form.html"
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="excluded"):
        build_form([pdf], {digest}, output)
    with pytest.raises(ValueError, match="duplicate"):
        build_form([pdf, pdf], {"b" * 64}, output)
    assert not output.exists()
    build_form([pdf], {"b" * 64}, output)
    data = json.loads(output.read_text().split("const docs=")[1].split(";\n")[0])
    assert data == [dict(sha=digest, pages=2, url=pdf.resolve().as_uri())]
    with pytest.raises(FileExistsError):
        build_form([pdf], {"b" * 64}, output)


def test_annotation_disputes_and_aggregate_html_do_not_leak_labels():
    from tools.contract_holdout import disagreements, summary_html

    ref = sample()
    ref.fields["party_b"] = Label(status="value", value="sensitive-private-string", page=1)
    second = ref.model_copy(deep=True)
    second.fields["party_b"].page = 2
    other = ref.model_copy(update={"sha": "c" * 64})
    assert disagreements([ref, other], [other, second]) == {1: ["party_b"]}
    assert not disagreements([ref, other], [other, ref])
    with pytest.raises(ValueError):
        disagreements([ref], [other])
    html = summary_html(evaluate([ref], {"b" * 64}, [result(ref)]))
    assert "100.0%" in html and "<td>—</td>" in html and "0.0%" in html
    assert "sensitive-private-string" not in html and ref.sha not in html
