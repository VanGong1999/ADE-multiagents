"""Recompute paired synthetic scores without requiring the OCR engine."""

import json
from collections import Counter
from pathlib import Path

root = Path(__file__).parent
summary = Counter()
totals = {stage: Counter() for stage in ("before", "after")}
edits = ("substitutions", "deletions", "insertions")
for seed in (42, 77, 651, 913):
    prior = root / "before-913.json" if seed == 913 else root.parent / f"phase-29/after-{seed}.json"
    a, b = [json.loads(path.read_text()) for path in (prior, root / f"after-{seed}.json")]
    for key in ("scope", "dataset", "seed", "critical"):
        assert a[key] == b[key]
    assert a["ocr"]["metric"] == b["ocr"]["metric"]
    summary.update(datasets=1, files=len(a["files"]))
    for key in ("truth_fields", "correct", "strict_correct", "wrong", "missing"):
        summary[key] += b["critical"][key]
    for report, stage in zip((a, b), totals, strict=True):
        export = report["batch_export"]
        assert export["files_verified"] == len(report["files"])
        totals[stage]["fields_verified"] += export["fields_verified"]
        pages = [p for f in report["files"] for p in f["ocr_pages"]]
        assert sum(p["reference_chars"] for p in pages) == report["ocr"]["reference_chars"]
        assert sum(p[k] for p in pages for k in edits if p["reference_chars"]) == report["ocr"]["errors"]
    for left, right in zip(a["files"], b["files"], strict=True):
        original, revised = left.pop("ocr_pages"), right.pop("ocr_pages")
        assert left == right and left["source_digest_matched"]
        assert len(original) == left["pages"]
        for old, new in zip(original, revised, strict=True):
            assert (old["page"], old["reference_chars"]) == (new["page"], new["reference_chars"])
            summary["pages"] += 1
            if not old["reference_chars"]:
                summary["unscored"] += 1
                continue
            summary["reference_chars"] += old["reference_chars"]
            for stage, page in zip(totals, (old, new), strict=True):
                totals[stage].update({key: page[key] for key in edits})
            diff = sum(new[k] - old[k] for k in edits)
            summary["worse" if diff > 0 else "improved" if diff < 0 else "equal"] += 1
result = dict(summary)
for stage, counts in totals.items():
    errors = sum(counts[k] for k in edits)
    result[stage] = dict(counts, errors=errors, cer=errors / summary["reference_chars"])
print(json.dumps(result, indent=2))
