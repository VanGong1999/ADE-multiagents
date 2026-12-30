"""Assess the normalized primary field and advisory reread separately."""

import json
import re
from pathlib import Path

root = Path(__file__).parent
summary = {}
paired = []
for name in ("word-only", "with-prefix", "transfer"):
    rows = [json.loads(line) for line in (root / (name + ".jsonl")).read_text().splitlines()]
    assert len(rows) == (18 if name == "transfer" else 24)
    if name != "transfer":
        paired.append([{k: v for k, v in r.items() if k != "proposal"} for r in rows])
    stats = dict(
        samples=len(rows),
        correct_normalized=0,
        held=0,
        wrong_normalized=0,
        missing=0,
        proposals=0,
        correct_proposals=0,
        first_pass_digit_errors=0,
    )
    for row in rows:
        truth = row["truth"].removeprefix("¥").replace(",", "")
        value = row["normalized"]
        if re.sub(r"[^0-9.]", "", row["raw"] or "") != truth:
            stats["first_pass_digit_errors"] += 1
        if row["alert"]:
            assert value is None
            stats["held"] += 1
        elif value is None:
            stats["missing"] += 1
        else:
            stats["correct_normalized" if value == truth else "wrong_normalized"] += 1
        if row["proposal"] is not None:
            assert row["alert"]
            stats["proposals"] += 1
            stats["correct_proposals"] += row["proposal"].replace(",", "") == truth
    summary[name] = stats
assert paired[0] == paired[1]
print(json.dumps(summary, indent=2))
