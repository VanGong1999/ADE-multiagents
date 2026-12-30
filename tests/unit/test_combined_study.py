import json

import pytest
from tools.build_combined_study import INPUT, OUTPUT, generate, pair


def test_frozen_pair_accounts_for_every_field_and_review():
    assert generate() == OUTPUT.read_text()
    for group, old, new, wrong in [("development", 21, 91, 0), ("confirmation", 15, 88, 2)]:
        rows = json.loads(generate())[group]
        assert len(rows) == 96
        assert sum(r["before"] == "exact" for r in rows) == old
        assert sum(r["after"] == "exact" for r in rows) == new
        assert all(r["after"] == "exact" for r in rows if r["before"] == "exact")
        errors = [r for r in rows if r["after"] == "wrong_or_conflict"]
        assert len(errors) == wrong and all(r["review"] for r in errors)
        if group == "confirmation":
            assert sum(r["review"] for r in rows) == 38


@pytest.mark.parametrize("alter", ["image", "duplicate", "role", "truth", "grade", "review", "policy"])
def test_invalid_comparisons_are_not_published(alter):
    old, new = (
        json.loads((INPUT / f"confirmation-{mode}.json").read_bytes()) for mode in ("legacy", "current")
    )
    row = next(r for r in new["rows"] if r["name_review"])
    if alter == "image":
        row["sha256"] = "0" * 64
    if alter == "duplicate":
        new["rows"].append(row)
    if alter == "role":
        row["field"] = "other"
    if alter == "truth":
        row["expected"] = "different"
    if alter == "grade":
        row["verdict"] = "miss"
    if alter == "review":
        row["disposition"] = "accepted"
    if alter == "policy":
        new["method"] = "unverified"
    with pytest.raises(ValueError):
        pair(old, new, "confirmation")


def test_contrast_pair_exposes_regressions_and_rejects_unexplained_input_changes():
    base = INPUT.parent / "phase-57"
    for group, size in [("regression", 48), ("confirmation", 72), ("holdout", 72)]:
        a, b = (json.loads((base / f"{group}-v{n}.json").read_bytes()) for n in (2, 3))
        pairs = pair(a, b, group, contrast=True)
        assert len(pairs) == size
        assert pairs == json.loads(generate())["seal_" + group]
        assert all(set(r) == {"field", "chain", "before", "after", "review"} for r in pairs)
        assert all(r["before"] == r["after"] for r in pairs if r["chain"] == "clean")
        assert sum(r["after"] == "exact" for r in pairs) > sum(r["before"] == "exact" for r in pairs)
        probe = next(p for p in b["probes"].values() if p["recovery"].get("contrast"))
        probe["recovery"].pop("contrast")
        with pytest.raises(ValueError, match="unexplained"):
            pair(a, b, group, contrast=True)


@pytest.mark.parametrize(
    "group,baseline", [("confirmation", "confirmation-auto"), ("holdout", "holdout-prior")]
)
def test_line_study_keeps_absent_names_and_draft_amounts_out_of_exact_count(group, baseline):
    from tools.build_combined_study import line_pair

    root = INPUT.parent / "phase-58"
    left, right = [json.loads((root / f"{k}.json").read_bytes()) for k in (baseline, group)]
    rows = line_pair(left, right, group)
    assert len(rows) == 72 and rows == json.loads(generate())["line_" + group]
    assert sum(r["blank"] for r in rows) == 4
    assert all(r["after"] == "abstain" for r in rows if r["blank"])
    assert all(r["after"] == r["before"] for r in rows if r["chain"] == "clean")
    assert all("raw" not in r and "observed" not in r for r in rows)
    blank = next(r for r in right["rows"] if r["expected"] is None)
    blank["observed"] = "wrong"
    with pytest.raises(ValueError):
        line_pair(left, right, group)


@pytest.mark.parametrize("alter", ["grade", "review", "overlap", "source", "policy"])
def test_name_alert_summary_rejects_unpaired_sources_and_phantom_reviews(alter):
    from tools.build_combined_study import word_checks

    base = INPUT.parent
    old, replay, clean = [
        json.loads((base / file).read_bytes())
        for file in ("phase-58/holdout.json", "phase-59/regression.json", "phase-59/clean.json")
    ]
    seen = {r["sha256"] for r in old["rows"]}
    rows = word_checks(old, replay, clean, seen)
    assert len(rows) == 40
    assert all(set(row) == {"cohort", "field", "correct", "flag"} for row in rows)
    assert sum(row["cohort"] == "fresh" and not row["correct"] and not row["flag"] for row in rows) == 1
    if alter == "grade":
        clean["rows"][0]["verdict"] = "miss"
    if alter == "review":
        next(r for r in clean["rows"] if r["name_review"])["name_review"] = False
    if alter == "overlap":
        seen.add(clean["rows"][0]["sha256"])
    if alter == "source":
        old["rows"][0]["sha256"] = "0" * 64
    if alter == "policy":
        clean["options"]["repair"] = "off"
    with pytest.raises(ValueError):
        word_checks(old, replay, clean, seen)


def test_aligned_pairs_are_distinct_located_and_protected():
    from tools.build_combined_study import aligned_pair

    base = INPUT.parent / "phase-61"
    old, new = [json.loads((base / file).read_bytes()) for file in ("v4.json", "v5.json")]
    pairs = aligned_pair(old, new, set())
    assert pairs == json.loads(generate())["aligned_holdout"]
    assert len(pairs) == 48 and sum(p["blank"] for p in pairs) == 2
    assert sum(p["after"] == "exact" for p in pairs) == 38
    assert all(p["review"] for p in pairs if p["after"] == "wrong_or_conflict")
    with pytest.raises(ValueError):
        aligned_pair(old, new, {new["rows"][0]["sha256"]})
    new["probes"]["1-vertical"]["recovery"]["contrast"] = None
    with pytest.raises(ValueError):
        aligned_pair(old, new, set())
