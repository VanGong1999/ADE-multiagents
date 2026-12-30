"""Hard-sample pool from reviewed corrections (FR-19.7).

Input is the corrections feed exported by the Review Desk (authorized, effective decisions only). Each
corrected document is matched by file digest against every frozen dataset version given. A document whose
source group sits in a frozen *test* or *calibration* split is refused - reviewing a test document in the
product must never move it, or any variant of its source group, into development data. Accepted documents
go to exactly one destination: the next version's development split, or a new holdout. A holdout also
refuses groups already seen in any development split, and every label in it must be two-person verified
(approval or third-person arbitration). The pool is written once as a new frozen directory; no existing
dataset version is read for writing, let alone changed."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

from omniocr.data_factory.dataset import DatasetError, load

FORMAT = "omniocr-hard-pool-1"
Target = Literal["dev_next", "holdout_new"]
TARGETS: tuple[Target, ...] = ("dev_next", "holdout_new")
EVAL_SPLITS = frozenset({"test", "calibration"})
_SHA = re.compile(r"^[0-9a-f]{64}$")


def plan(corrections: list[dict[str, Any]], frozen: list[Path], target: Target) -> dict[str, Any]:
    if target not in TARGETS:
        raise DatasetError("UNKNOWN_TARGET", str(target))
    by_sha: dict[str, tuple[str, str | None]] = {}
    group_splits: dict[str, set[str]] = defaultdict(set)
    refs = []
    for path in frozen:
        header, samples = load(path)
        if not header.get("frozen"):
            raise DatasetError("NOT_FROZEN", str(path))
        ref = f"{header['name']}@{header['version']}#{header['manifest_sha256'][:16]}"
        refs.append(ref)
        for smp in samples:
            by_sha[smp.sha256] = (smp.source_group, ref)
            group_splits[smp.source_group].add(smp.split)
    docs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in corrections:
        sha = str(c.get("document_sha256") or "")
        if not _SHA.match(sha) or not c.get("decision_id"):
            raise DatasetError("INVALID_CORRECTION", str(c.get("decision_id")))
        docs[sha].append(c)
    accepted, refused = [], []
    for sha, rows in sorted(docs.items()):
        group, known = by_sha.get(sha, (f"doc:{sha[:16]}", None))
        splits = group_splits.get(group, set())
        code: str | None = None
        if splits & EVAL_SPLITS:
            code = "FROZEN_EVAL_MEMBER"
        elif target == "holdout_new" and "dev" in splits:
            code = "SEEN_IN_DEV"
        elif target == "holdout_new" and not all(r.get("two_person") for r in rows):
            code = "LABEL_NOT_TWO_PERSON"
        if code:
            refused.append({"document_sha256": sha, "source_group": group, "code": code, "dataset": known})
            continue
        labels = {}
        for r in sorted(rows, key=lambda r: (str(r.get("decided_at")), str(r["decision_id"]))):
            target_name = str(r.get("target") or "")
            if target_name.startswith("field:"):
                labels[target_name[6:]] = {
                    "decision": r.get("decision"),
                    "value": r.get("value") if r.get("decision") == "correct" else None,
                    "two_person": bool(r.get("two_person")),
                    "decision_id": r["decision_id"],
                }
        accepted.append(
            {"document_sha256": sha, "source_group": group, "known_dataset": known, "labels": labels}
        )
    return {
        "format": FORMAT,
        "target": target,
        "frozen_inputs": refs,
        "accepted": accepted,
        "refused": refused,
    }


def write(root: Path, name: str, version: str, pool: dict[str, Any]) -> Path:
    if not name.replace("-", "").replace("_", "").isalnum() or not version.replace(".", "").isalnum():
        raise DatasetError("INVALID_NAME", f"{name}@{version}")
    final = root / name / version
    if final.exists():
        raise DatasetError("DATASET_VERSION_EXISTS", f"{name}@{version} is frozen; write a new version")
    staging = root / name / f".{version}.staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    manifest = "".join(json.dumps(a, ensure_ascii=False, sort_keys=True) + "\n" for a in pool["accepted"])
    (staging / "manifest.jsonl").write_text(manifest, encoding="utf-8")
    header = {
        "format": FORMAT,
        "name": name,
        "version": version,
        "frozen": True,
        "kind": "hard_pool",
        "target": pool["target"],
        "frozen_inputs": pool["frozen_inputs"],
        "manifest_sha256": hashlib.sha256(manifest.encode()).hexdigest(),
        "counts": {"accepted": len(pool["accepted"]), "refused": len(pool["refused"])},
        "refused": pool["refused"],
    }
    (staging / "pool.json").write_text(json.dumps(header, ensure_ascii=False, indent=1, sort_keys=True))
    for p in staging.iterdir():
        p.chmod(0o444)
    os.rename(staging, final)
    return final
