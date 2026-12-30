"""Two local label sheets and correlated automatic exports. No OCR needed."""

import json
import sys
from types import SimpleNamespace

import pytest
from tools import internal_eval as scoring

from omniocr.evaluation.stats import holm


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring, "active_approval", lambda _: SimpleNamespace(budget={"max_documents": 10}))
    before, after = tmp_path / "a", tmp_path / "b"
    before.mkdir()
    after.mkdir()
    labels = {}
    for i in range(6):
        sha = str(i) * 64
        truth = dict.fromkeys(scoring.CONTRACT_FIELDS)
        truth["amount"] = "9102"
        labels[sha] = truth
        doc = {"document": {"source_sha256": sha, "revision": 1}, "fields": []}
        (before / f"{sha}.json").write_text(json.dumps(doc))
        doc["fields"].append({"name": "amount", "normalized": "9102.00"})
        (after / f"{sha}.json").write_text(json.dumps(doc))
    return labels, before, after


def test_bootstrap_uses_explicit_groups_not_variant_count(saved):
    labels, before, after = saved
    groups = {k: "private-site-" + str(int(k[0]) % 4) for k in labels}
    report = scoring.score_saved(labels, after, before, source_groups=groups, second_labels=labels.copy())
    assert report["reference"]["status"] == "exact_agreement"
    assert not report["reference"]["independence_verified"]
    metrics = report["paired_statistics"]["metrics"]
    for name in ("amount", "document_em"):
        assert metrics[name]["n_documents"] == 6 and metrics[name]["n_clusters"] == 4
        assert metrics[name]["status"] == "insufficient_evidence"
        assert metrics[name]["absolute_change"] == 1
    assert metrics["sign_date"]["n_documents"] == 0
    assert not any(key in json.dumps(report) for key in (*labels, "9102", "private-site"))


def test_no_scoring_disputed_or_partial_double_labels(saved, monkeypatch):
    labels, before, after = saved
    second = {k: v.copy() for k, v in labels.items()}
    row = next(iter(second.values()))
    row.pop("sign_date")
    row.update(amount="9102.00", party_a="sensitive")
    monkeypatch.setattr(scoring, "_read_saved", lambda *_: pytest.fail("must not read exports"))
    out = scoring.score_saved(labels, after, before, second_labels=second)
    assert out["status"] == "pending_adjudication" and out["arms"] == {}
    ref = out["reference"]
    assert ref["disputed_documents"] == 1
    assert ref["fields"]["sign_date"] == {"agree": 5, "single": 1}
    assert ref["fields"]["amount"] == ref["fields"]["party_a"] == {"agree": 5, "disagree": 1}
    assert "sensitive" not in json.dumps(out)


def test_complete_documents_only_and_missing_export(saved):
    labels, before, after = saved
    k = next(iter(labels))
    labels[k].pop("party_b")
    (after / f"{k}.json").unlink()
    out = scoring.score_saved(labels, after, before, source_groups={k: k[0] for k in labels})
    metrics = out["paired_statistics"]["metrics"]
    assert metrics["document_em"]["n_documents"] == 5
    assert metrics["amount"]["mean_b"] == pytest.approx(5 / 6)
    assert out["arms"]["current"]["all"]["missing_exports"] == 1


@pytest.mark.parametrize("bad", ["", " ", " group", "group\nname", "n" * 129, False, 4, None])
def test_bad_group(saved, bad):
    labels, before, after = saved
    with pytest.raises(ValueError):
        scoring.score_saved(labels, after, before, source_groups=dict.fromkeys(labels, bad))


def test_holm_monotone_after_first_failed_step():
    cases = {
        k: dict(
            status="pending_correction", p_value=v, absolute_change=1, ci95=[0.1, 1], higher_is_better=True
        )
        for k, v in enumerate((0.017, 0.018, 0.020))
    }
    for row in holm(cases).values():
        assert row["p_adjusted"] == pytest.approx(0.051)
        assert row["status"] == "inconclusive"


@pytest.mark.parametrize("case,exit_code", [("shared", 2), ("disputed", 3), ("approved", 0), ("missing", 2)])
def test_cli_references(tmp_path, monkeypatch, saved, case, exit_code):
    labels, before, after = saved
    root = tmp_path / "var/internal"
    root.mkdir(parents=True)
    (root / "manifest.jsonl").write_text(
        "".join(json.dumps(dict(kind="contract", sha256=k, lineage="internal")) + "\n" for k in labels)
    )
    monkeypatch.setattr(scoring, "REPO", tmp_path)
    a, b, out, g = [tmp_path / (k + ".json") for k in "1234"]
    a.write_text(json.dumps(labels))
    if case == "shared":
        b.hardlink_to(a)
    else:
        if case == "disputed":
            next(iter(labels.values()))["amount"] = None
        b.write_text(json.dumps(labels))
    g.write_text(json.dumps({} if case == "missing" else dict.fromkeys(labels, "batch1")))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "internal_eval",
            "--contract-labels",
            str(a),
            "--second-contract-labels",
            str(b),
            "--source-groups",
            str(g),
            "--baseline-dir",
            str(before),
            "--saved-dir",
            str(after),
            "--out",
            str(out),
        ],
    )
    assert scoring.main() == exit_code
    assert out.exists() == (exit_code != 2)
    if out.exists():
        assert json.loads(out.read_text())["ocr_calls"] == 0
