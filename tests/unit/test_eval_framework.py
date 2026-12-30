"""FR-20.1/20.3/20.7/20.8, FR-36.5: field scoring, paired cluster bootstrap, Holm, registry."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omniocr.evaluation.experiments import Preregistration, RegistryError, record_run, register
from omniocr.evaluation.fields import Aggregate, FieldSpec, align_items, normalize, score_fields
from omniocr.evaluation.stats import Pair, holm, paired_bootstrap, percentiles, strata_report

SPECS = [
    FieldSpec("no", critical=True),
    FieldSpec("total", "money", critical=True),
    FieldSpec("tax", "money"),
    FieldSpec("date", "date"),
    FieldSpec("note"),
]


def test_normalization_is_typed() -> None:
    assert normalize("¥1,234.50", "money") == normalize("1234.5", "money")
    assert normalize("2024年3月5日", "date") == "2024-03-05"
    assert normalize("1,234.50", "string") != normalize("1234.5", "string")
    assert normalize("  ", "string") is None


@pytest.mark.parametrize(
    ("expected", "predicted", "status"),
    [
        ("$100.00", "¥100", "wrong"),
        ("−￥100.00", "-100", "correct"),
        ("￥−100.00", "100", "wrong"),
        ("USD100", "$100.00", "correct"),
        ("1234", "12,34", "wrong"),
        ("123456789012345678901234567899", "123456789012345678901234567898", "wrong"),
    ],
)
def test_money_scoring_preserves_units_grouping_and_precision(
    expected: str, predicted: str, status: str
) -> None:
    report = score_fields("d", {"total": expected}, {"total": predicted}, [FieldSpec("total", "money")])
    assert report.outcomes[0].status == status


def test_field_outcomes_keep_every_truth_in_the_denominator() -> None:
    truth = {"no": "A-1", "total": "113.00", "tax": "13.00", "date": "2024-03-05", "note": None}
    pred = {"no": "A-1", "total": "13.00", "tax": None, "date": "2024/3/5", "note": "x"}
    d = score_fields(
        "d1", truth, pred, SPECS, supported={"no": True, "total": True, "date": False, "note": True}
    )
    status = {o.path: o.status for o in d.outcomes}
    assert status == {
        "no": "correct",
        "total": "wrong",
        "tax": "missing",
        "date": "correct",
        "note": "inserted",
    }
    assert next(o for o in d.outcomes if o.path == "total").role_error_from == "tax"
    rep = Aggregate([d]).report()
    assert rep["truth_fields"] == 4 and rep["predicted_fields"] == 4 and rep["correct"] == 2
    assert rep["precision"] == rep["recall"] == 0.5
    assert rep["strict_correct"] == 1  # the date matched only after normalisation
    assert rep["unsupported_field_rate"] == 0.25 and rep["role_errors"] == 1
    assert rep["document_em"] == 0.0
    crit = Aggregate([d]).report(critical_only=True)
    assert crit["truth_fields"] == 2 and crit["correct"] == 1


def test_critical_document_match_uses_critical_paths_and_reports_its_denominator() -> None:
    truth = {"no": "A1", "total": "12.30", "note": "signed"}
    mixed = score_fields("mixed", truth, truth | {"note": "wrong"}, SPECS)
    no_critical = score_fields("free", {}, {}, [])
    aggregate = Aggregate([mixed, no_critical])
    assert aggregate.report()["document_em"] == 0.5
    critical = aggregate.report(critical_only=True)
    assert (
        critical["document_em"] == 1 and critical["documents_matched"] == critical["documents_evaluated"] == 1
    )
    assert Aggregate([no_critical]).report(critical_only=True)["document_em"] is None


def test_item_alignment_never_uses_best_matching() -> None:
    truth = [{"name": "A", "amount": "1"}, {"name": "B", "amount": "2"}]
    pred = [{"name": "B", "amount": "2"}, {"name": "A", "amount": "9"}]
    keyed = align_items(truth, pred, ("name",))
    assert keyed[0] == (truth[0], pred[1]) and keyed[1] == (truth[1], pred[0])
    positional = align_items(truth, pred, None)
    assert positional[0] == (truth[0], pred[0])
    extra = align_items(truth[:1], pred, ("name",))
    assert (None, pred[0]) in extra


def _pairs(groups: int, per_group: int, diff_of) -> list[Pair]:
    return [
        Pair(f"g{g}-{i}", f"g{g}", 0.5, 0.5 + diff_of(g)) for g in range(groups) for i in range(per_group)
    ]


def test_cluster_bootstrap_is_seeded_and_respects_groups() -> None:
    pairs = _pairs(8, 5, lambda g: 0.2 if g % 2 else -0.05)
    a = paired_bootstrap(pairs, seed=3)
    assert a == paired_bootstrap(pairs, seed=3)
    assert a["n_documents"] == 40 and a["n_clusters"] == 8
    flat = paired_bootstrap([Pair(p.doc_id, p.doc_id, p.a, p.b) for p in pairs], seed=3)
    width = a["ci95"][1] - a["ci95"][0]
    assert width > (flat["ci95"][1] - flat["ci95"][0]) * 1.5, "correlated variants are not independent"
    few = paired_bootstrap(_pairs(3, 10, lambda g: 0.3), seed=1)
    assert few["status"] == "insufficient_evidence"
    assert paired_bootstrap([], seed=1)["status"] == "insufficient_evidence"


def test_holm_step_down() -> None:
    def r(p: float, change: float) -> dict:
        return {
            "status": "pending_correction",
            "p_value": p,
            "absolute_change": change,
            "higher_is_better": True,
            "ci95": [change - 0.01, change + 0.01],
        }

    out = holm({"x": r(0.01, 0.1), "y": r(0.04, -0.1)})
    assert out["x"]["status"] == "improved" and out["y"]["status"] == "regressed"
    assert out["x"]["p_adjusted"] == pytest.approx(0.02)
    out = holm({"x": r(0.03, 0.1), "y": r(0.04, 0.1)})
    assert out["x"]["status"] == out["y"]["status"] == "inconclusive"
    lower = holm({"c": r(0.001, -0.1) | {"higher_is_better": False}})
    assert lower["c"]["status"] == "improved"


def test_strata_flag_small_buckets_and_percentiles() -> None:
    rows = [{"split": "test", "defect_tags": ["noise", "rotation"], "pages": 2, "m": 1.0}] * 3 + [
        {"split": "dev", "defect_tags": ["clean"], "pages": 20, "m": None}
    ] * 2
    rep = strata_report(rows, ["split", "defect_tags"], "m")
    assert rep["defect_tags"]["noise"]["documents"] == 3
    assert rep["defect_tags"]["noise"]["evidence"] == "insufficient_evidence"
    assert rep["split"]["dev"] == {
        "documents": 2,
        "pages": 40,
        "scored": 0,
        "mean": None,
        "evidence": "sufficient",
    }
    assert percentiles([1, 2, 3, 4]) == {"p50": 2.5, "p95": pytest.approx(3.85), "p99": pytest.approx(3.97)}
    assert percentiles([])["p95"] is None


def _plan(**kw) -> Preregistration:
    base = dict(
        experiment_id="e1",
        hypothesis="h",
        primary_metric="field_em",
        conditions=("a", "b"),
        strata=("split",),
        budget={"pages": 1},
        decision_rule="ci excludes 0",
        dataset="smoke@1",
        split="test",
    )
    return Preregistration(**(base | kw))


def test_registry_requires_preregistration_and_keeps_every_attempt(tmp_path: Path) -> None:
    reg = tmp_path / "experiments.jsonl"
    later = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    with pytest.raises(RegistryError) as exc:
        record_run(reg, "e1", {"started_at": later}, {})
    assert exc.value.code == "NOT_PREREGISTERED"
    register(reg, _plan())
    assert register(reg, _plan())["plan_digest"] == _plan().digest()
    with pytest.raises(RegistryError) as exc:
        register(reg, _plan(primary_metric="cer"))
    assert exc.value.code == "PLAN_IMMUTABLE"
    with pytest.raises(RegistryError) as exc:
        record_run(reg, "e1", {"started_at": "2000-01-01T00:00:00+00:00"}, {})
    assert exc.value.code == "RUN_BEFORE_REGISTRATION"
    later = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    assert record_run(reg, "e1", {"started_at": later}, {"x": 1})["attempt"] == 1
    assert record_run(reg, "e1", {"started_at": later}, {"x": 0})["attempt"] == 2
    with pytest.raises(RegistryError):
        register(reg, _plan(experiment_id="e2", decision_rule=""))
    lines = reg.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
