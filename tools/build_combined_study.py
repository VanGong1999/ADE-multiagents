"""Reconcile source-matched experiments. Publish no observed OCR text to the browser."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "docs/audit/evidence/phase-56"
OUTPUT = ROOT / "web/src/assets/eval/combined-study.json"
FIELDS = ("contract_no", "amount", "sign_date", "party_a", "party_b", "signer")
CHAINS = (
    "clean",
    "tilt_stamp",
    "tilt_motion",
    "motion_tilt",
    "motion_stamp",
    "stamp_motion",
    "tilt_motion_stamp",
    "stamp_tilt_motion",
)
Record = dict[str, Any]


def index(
    data: Record,
    group: str,
    version: str,
    expected: set[str] | None = None,
    *,
    blank: frozenset[tuple[str, str]] = frozenset(),
) -> dict[tuple[str, str], Record]:
    expected = expected or {f"{i}-{chain}" for i in range(2) for chain in CHAINS}
    if data["group"] != group or data["method"] != version or set(data["probes"]) != expected:
        raise ValueError("population or policy mismatch")
    if (
        data["options"].get("scan_recovery_version", version) != version
        or not data["options"]["scan_recovery"]
    ):
        raise ValueError("unpinned inputs")
    samples = {}
    hashes: dict[str, str] = {}
    for row in data["rows"]:
        key = row["case"], row["field"]
        if (
            key in samples
            or key[0] not in expected
            or key[1] not in FIELDS
            or ((not row["expected"]) != (key in blank))
            or row["expected"] == ""
        ):
            raise ValueError("invalid key")
        if hashes.setdefault(key[0], row["sha256"]) != row["sha256"]:
            raise ValueError("inconsistent image digest")
        probe = data["probes"][key[0]]
        if probe["recovery"]["method"] != version:
            raise ValueError("method drift")
        ok = (
            row["expected"] == row["observed"]
            and row["verified_pages"] == [1]
            and row["located"]
            and "FIELD_CONFLICT" not in row["reasons"]
        )
        score = "exact" if ok else "miss" if row["observed"] is None else "wrong_or_conflict"
        if key in blank:
            if row["expected"] is not None:
                raise ValueError("invalid blank label")
            score = (
                "abstain"
                if row["observed"] is None
                and not row["located"]
                and not row["verified_pages"]
                and row["disposition"] == "missing"
                else "wrong_or_conflict"
            )
        if score != row["verdict"]:
            raise ValueError("invalid field grade")
        samples[key] = row
    if len(samples) != len(expected) * len(FIELDS) or len(set(hashes.values())) != len(expected):
        raise ValueError("missing or duplicated scan")
    if Counter(r["verdict"] for r in samples.values()) != data["counts"]:
        raise ValueError("invalid counts")
    return samples


def pair(left: Record, right: Record, group: str, *, contrast: bool = False) -> list[Record]:
    if contrast:
        labels = {"clear": "clean", "seal": "stamp_motion", "tilted": "stamp_tilt_motion"}
        expected = (
            {f"{i}-{key}" for i in range(4) for key in labels}
            if group != "regression"
            else {
                f"{batch}-{i}-{chain}"
                for batch in ("development", "confirmation")
                for i in range(2)
                for chain in ("stamp_motion", "stamp_tilt_motion")
            }
        )
        a = index(left, group, "scan-recovery-v2", expected)
        b = index(right, group, "scan-recovery-v3", expected)
        for name in expected:
            old = left["probes"][name]
            new = right["probes"][name]
            if not new["recovery"].get("contrast"):
                if old["ocr"] != new["ocr"] or old["angle"] != new["angle"]:
                    raise ValueError("unexplained change to OCR input")
            elif not new["ocr"] or new["ocr"] == old["ocr"] or name.endswith("-clear"):
                raise ValueError("invalid contrast record")
    else:
        a = index(left, group, "scan-recovery-v1")
        b = index(right, group, "scan-recovery-v2")
    for tag in ("engine", "rules"):
        if left[tag] != right[tag]:
            raise ValueError("incompatible pipeline")
    options = [{k: v for k, v in d["options"].items() if k != "scan_recovery_version"} for d in (left, right)]
    if options[0] != options[1]:
        raise ValueError("option drift")
    entries = []
    for key, r in b.items():
        old = a[key]
        if old["sha256"] != r["sha256"] or old["expected"] != r["expected"]:
            raise ValueError("unmatched controls")
        if r["name_review"] and (
            r["disposition"] != "needs_review" or "COMPOUND_SCAN_NAME" not in r["reasons"]
        ):
            raise ValueError("missing review hold")
        chain = key[0].split("-", 1)[1]
        if contrast:
            chain = labels[chain] if group != "regression" else chain.split("-", 1)[1]
        entries.append(
            dict(
                chain=chain,
                field=key[1],
                before=old["verdict"],
                after=r["verdict"],
                review=r["name_review"],
            )
        )
    return entries


def line_pair(left: Record, right: Record, group: str) -> list[Record]:
    """Require the same extraction policy and count empty party roles independently."""
    if group not in ("confirmation", "holdout"):
        raise ValueError("unknown line cohort")
    expected = {f"{i}-{variant}" for i in range(6) for variant in ("clear", "compound")}
    absent = ("party_b", "party_a") if group == "confirmation" else ("party_a", "party_b")
    blank = frozenset(
        (f"{i}-{variant}", field) for i, field in enumerate(absent, 4) for variant in ("clear", "compound")
    )
    a = index(left, group, "scan-recovery-v3", expected, blank=blank)
    b = index(right, group, "scan-recovery-v4", expected, blank=blank)
    options = [{k: v for k, v in d["options"].items() if k != "scan_recovery_version"} for d in (left, right)]
    if (
        options[0] != options[1]
        or options[0].get("repair") != "auto"
        or any(left[k] != right[k] for k in ("engine", "rules"))
    ):
        raise ValueError("unpaired line pipeline")
    result = []
    for key, r in b.items():
        name, field = key
        old = a[key]
        if old["sha256"] != r["sha256"] or old["expected"] != r["expected"]:
            raise ValueError("unmatched controls")
        if name.endswith("-clear") and (right["probes"][name]["ocr"] or left["probes"][name]["ocr"]):
            raise ValueError("modified control")
        if r["name_review"] and (
            r["disposition"] != "needs_review" or "COMPOUND_SCAN_NAME" not in r["reasons"]
        ):
            raise ValueError("missing review hold")
        result.append(
            dict(
                chain="clean" if name.endswith("-clear") else "stamp_tilt_motion",
                field=field,
                before=old["verdict"],
                after=r["verdict"],
                review=r["name_review"],
                blank=key in blank,
            )
        )
    return result


def aligned_pair(left: Record, right: Record, seen: set[str]) -> list[Record]:
    expected = {f"{i}-{'vertical' if i % 2 else 'horizontal'}" for i in range(8)}
    blank = frozenset({("4-horizontal", "party_a"), ("5-vertical", "party_b")})
    a = index(left, "holdout", "scan-recovery-v4", expected, blank=blank)
    b = index(right, "holdout", "scan-recovery-v5", expected, blank=blank)
    if (
        (left["options"] | {"scan_recovery_version": right["method"]}) != right["options"]
        or left["options"].get("repair") != "auto"
        or any(left[k] != right[k] for k in ("engine", "rules"))
    ):
        raise ValueError("unpaired pipeline")
    result = []
    for key, r in b.items():
        case, field = key
        old = a[key]
        direction = case.split("-")[1]
        if r["sha256"] in seen or old["sha256"] != r["sha256"] or old["expected"] != r["expected"]:
            raise ValueError("invalid aligned sample pair")
        p = right["probes"][case]
        stats = p["recovery"]
        if not (
            p["angle"]
            and p["ocr"]
            and stats.get("red_pixels")
            and stats.get("contrast")
            and stats["reason"] == "aligned_" + direction
        ):
            raise ValueError("missing combined evidence")
        if r["name_review"] and (
            r["disposition"] != "needs_review" or "COMPOUND_SCAN_NAME" not in r["reasons"]
        ):
            raise ValueError("missing review hold")
        result.append(
            dict(
                chain=f"stamp_{direction}_tilt",
                field=field,
                before=old["verdict"],
                after=r["verdict"],
                review=r["name_review"],
                blank=key in blank,
            )
        )
    return result


def word_checks(prior: Record, rerun: Record, fresh: Record, seen: set[str]) -> list[Record]:
    """Measure the review signal separately from image recovery and keep the prior holdout frozen."""
    old = {(r["case"], r["field"]): r for r in prior["rows"]}
    absent = frozenset(
        (f"{i}-{variant}", path)
        for i, path in [(4, "party_a"), (5, "party_b")]
        for variant in ("clear", "compound")
    )
    replay = index(rerun, "holdout", "scan-recovery-v4", set(prior["probes"]), blank=absent)
    clean = index(fresh, "clean", "scan-recovery-v4", {f"{i}-clean" for i in range(8)})
    if any(d[k] != prior[k] for d in (rerun, fresh) for k in ("options", "rules", "engine", "method")):
        raise ValueError("word check policy mismatch")
    if any(r["sha256"] in seen for r in clean.values()) or any(p["ocr"] for p in fresh["probes"].values()):
        raise ValueError("reused or modified clean control")
    for key, r in replay.items():
        if any(r[k] != old[key][k] for k in ("sha256", "expected", "observed", "verdict", "located")):
            raise ValueError("not a matched alert-only comparison")
    results = []
    for cohort, records in (("replay", replay), ("fresh", clean)):
        for (case, path), r in records.items():
            if (
                case.endswith("-compound")
                or path not in ("party_a", "party_b", "signer")
                or not r["expected"]
            ):
                continue
            if (
                r["name_review"] != ("LOW_SCORE_NAME" in r["reasons"])
                or r["name_review"]
                and r["disposition"] != "needs_review"
            ):
                raise ValueError("word alert without corresponding review")
            results.append(
                dict(cohort=cohort, field=path, correct=r["verdict"] == "exact", flag=r["name_review"])
            )
    return results


def generate() -> str:
    summary = {}
    seen: set[str] = set()
    for group, older, newer in [
        ("development", "before", "after"),
        ("confirmation", "confirmation-legacy", "confirmation-current"),
    ]:
        left, right = [json.loads((INPUT / f"{k}.json").read_bytes()) for k in (older, newer)]
        hashes = {r["sha256"] for r in left["rows"]}
        if hashes & seen:
            raise ValueError("image reused across groups")
        seen.update(hashes)
        summary[group] = pair(left, right, group)
    for group in ("regression", "confirmation", "holdout"):
        left, right = [
            json.loads((INPUT.parent / "phase-57" / f"{group}-{k}.json").read_bytes()) for k in ("v2", "v3")
        ]
        hashes = {r["sha256"] for r in left["rows"]}
        if (group == "regression" and not hashes <= seen) or (group != "regression" and hashes & seen):
            raise ValueError("unexpected source overlap")
        seen.update(hashes)
        summary["seal_" + group] = pair(left, right, group, contrast=True)
    for group, prior in (("confirmation", "confirmation-auto"), ("holdout", "holdout-prior")):
        left, right = [
            json.loads((INPUT.parent / "phase-58" / f"{k}.json").read_bytes()) for k in (prior, group)
        ]
        hashes = {r["sha256"] for r in left["rows"]}
        if hashes & seen:
            raise ValueError("reused line controls")
        seen.update(hashes)
        summary["line_" + group] = line_pair(left, right, group)
    root = INPUT.parent
    summary["word_checks"] = word_checks(
        json.loads((root / "phase-58/holdout.json").read_bytes()),
        json.loads((root / "phase-59/regression.json").read_bytes()),
        json.loads((root / "phase-59/clean.json").read_bytes()),
        seen,
    )
    summary["aligned_holdout"] = aligned_pair(
        json.loads((root / "phase-61/v4.json").read_bytes()),
        json.loads((root / "phase-61/v5.json").read_bytes()),
        seen,
    )
    return json.dumps(summary, ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    text = generate()
    if args.check:
        if OUTPUT.read_text() != text:
            raise SystemExit("combined-study.json is out of date")
    else:
        OUTPUT.write_text(text)
