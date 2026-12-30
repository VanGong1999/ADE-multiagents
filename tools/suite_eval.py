"""FR-32.6 extended local benchmark: long arrays and crop comparison on synthetic invoices (G17 slice).

Two pinned local suites, offline, synthetic data only:

* ``omniocr-longtable-1`` - invoices with 4, 40 and 120 line items (1 to several pages) through the normal
  pipeline, once with the fixture oracle (isolates extraction) and once with E09 Tesseract (real OCR).
  Per bucket: row recall, missing, duplicated, inserted and out-of-order rows, and the table score as a
  pair (conditional on detection, coverage, end-to-end). Buckets: array rows, continued vs single-page
  table, seals (absent in this generator), domain and language.
* ``omniocr-crop-1`` - pure localisation of header values: the same E09 engine reads the whole page, a
  trusted ROI (the truth box padded by one line height) and a tight crop (the box itself, single-line
  mode). Reported: CER of the truth line and exact-value hit rate per input.

External suites (PulseBench-Tab, RealDocBench, ExtractBench) are registered as reference-only with the
reason; their numbers are never mixed with these. Reports hold counts and metrics only, no document text.

    python tools/suite_eval.py [--per-bucket 2] [--out PATH]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tools"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from omniocr.data_factory import invoice as invoice_gen  # noqa: E402
from omniocr.data_factory.dataset import _render_page  # noqa: E402
from omniocr.engines.base import PageInput  # noqa: E402
from omniocr.engines.tesseract import TesseractCliProvider  # noqa: E402
from omniocr.evaluation.cer import edit_ops  # noqa: E402
from omniocr.evaluation.experiments import git_state, run_manifest  # noqa: E402
from omniocr.evaluation.suites import (  # noqa: E402
    EXTERNAL,
    SuiteSpec,
    bucket,
    paired_table,
    validate_suite,
)
from phase4_eval import run_scope  # noqa: E402

ROWS = (4, 40, 120)
SEED = 52000
DPI = 300
CROP_FIELDS = ("invoice_no", "invoice_code", "issue_date", "buyer_name", "seller_name")
EVALUATOR_VERSION = "suite-eval-1"
NOT_RUN = {
    "seal/signature bucket": "the synthetic generator draws no seals or signatures; reported as absent",
    "projection consistency / async recovery / fresh-client discovery (G17)": (
        "verified by the export-projection, recovery and SDK discovery tests, not by this measurement"
    ),
    "external suites": "reference-only entries; see suites[].reason",
}


def _printed(v: Any) -> set[str]:
    s = str(v)
    out = {s}
    if re.fullmatch(r"-?\d+\.\d{2}", s):
        out.add(f"{Decimal(s):,.2f}")
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        out |= {f"{m[1]}年{m[2]}月{m[3]}日", f"{m[1]}年{int(m[2])}月{int(m[3])}日"}
    return out


def _cer(ref: str, hyp: str) -> float:
    s, d, i = edit_ops(ref, hyp)
    return (s + d + i) / max(1, len(ref))


def _read(img: np.ndarray[Any, Any], path: Path, layout: str) -> list[str]:
    cv2.imwrite(str(path), img[:, :, ::-1])
    h, w = img.shape[:2]
    page = PageInput(path, w, h, DPI, 0, "suite", "chi_sim+eng", layout=layout)  # type: ignore[arg-type]
    res = TesseractCliProvider().recognize(page, 60.0)
    return [o.text for o in res.observations if o.granularity == "line" and o.text.strip()]


def crop_study(doc: Any, tmp: Path) -> Counter[str]:
    out: Counter[str] = Counter()
    img = _render_page(doc.pdf, DPI)
    scale = DPI / 72.0
    page0 = doc.ground_truth["pages"][0]
    full = _read(img, tmp / "full.png", "page")
    for name in CROP_FIELDS:
        forms = _printed(doc.ground_truth["fields"][name])
        line = next((ln for ln in page0["lines"] if any(f in ln["text"] for f in forms)), None)
        if line is None:
            out["targets_not_on_page0"] += 1
            continue
        x0, y0, x1, y1 = (v * scale for v in line["bbox_pt"])
        h = y1 - y0
        H, W = img.shape[:2]
        inputs = {"full_page": full}
        for kind, (px, py, layout) in {
            "trusted_roi": (2 * h, h, "page"),
            "tight_crop": (0.0, 0.0, "line"),
        }.items():
            a, b = max(0, int(x0 - px)), max(0, int(y0 - py))
            c, d = min(W, int(x1 + px + 0.999)), min(H, int(y1 + py + 0.999))
            inputs[kind] = _read(np.ascontiguousarray(img[b:d, a:c]), tmp / f"{kind}.png", layout)
        out["targets"] += 1
        for kind, lines in inputs.items():
            best = min((_cer(line["text"], t) for t in lines), default=1.0)
            out[f"{kind}:cer_sum_x1000"] += round(1000 * min(best, 1.0))
            out[f"{kind}:value_hit"] += int(any(f in t.replace(" ", "") for t in lines for f in forms))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-bucket", type=int, default=2)
    ap.add_argument("--scopes", default="fixture,tesseract")
    ap.add_argument("--out", type=Path, default=REPO / "docs/audit/evidence/phase-5/suite-eval.json")
    args = ap.parse_args(argv)
    started = datetime.now(UTC).isoformat(timespec="seconds")
    commit = git_state(REPO)["commit"]
    local = [
        validate_suite(
            SuiteSpec(
                sid,
                "local_measured",
                title,
                commit=commit,
                data_license="omniocr-synthetic-generated",
                evaluator=evaluator,
                evaluator_version=EVALUATOR_VERSION,
            )
        )
        for sid, title, evaluator in (
            ("omniocr-longtable-1", "Synthetic long-array invoices", "phase4_eval.run_scope + row_metrics"),
            ("omniocr-crop-1", "Whole page vs trusted ROI vs tight crop", "suite_eval.crop_study"),
        )
    ]
    suites = [s.to_json() for s in local] + [validate_suite(s).to_json() for s in EXTERNAL]
    docs = [
        (rows, invoice_gen.generate_invoice(SEED + 100 * rows + k, rows=rows))
        for rows in ROWS
        for k in range(args.per_bucket)
    ]
    tmp = Path(tempfile.mkdtemp(prefix="suite-eval-"))
    try:
        longtable: dict[str, Any] = {}
        for scope in args.scopes.split(","):
            per_bucket: dict[str, dict[str, Any]] = {}
            for i, (rows, doc) in enumerate(docs):
                r = run_scope(scope, [doc], tmp / f"{scope}-{i}")
                li = r["line_items"]
                pages = len(doc.ground_truth["pages"])
                b = bucket(rows=rows, pages=pages, seals=False, domain="invoice", language="zh+en")
                key = f"rows {b['array_rows']} / {b['table']}"
                agg = per_bucket.setdefault(
                    key, {"bucket": b, "documents": 0, "pages": 0, "counts": Counter(), "pairs": []}
                )
                agg["documents"] += 1
                agg["pages"] += pages
                for k in ("truth_rows", "matched", "missing", "duplicates", "inserted", "order_errors"):
                    agg["counts"][k] += int(li[k])
                agg["pairs"].append((li["matched"] > 0, li["row_recall"]))
                agg["counts"]["critical_auto_accepted"] += int(r["critical_auto_accepted"])
            longtable[scope] = {
                k: {
                    "bucket": v["bucket"],
                    "documents": v["documents"],
                    "pages": v["pages"],
                    "rows": dict(v["counts"])
                    | {
                        "row_recall": v["counts"]["matched"] / v["counts"]["truth_rows"]
                        if v["counts"]["truth_rows"]
                        else None
                    },
                    "table_score": paired_table(v["pairs"]),
                }
                for k, v in per_bucket.items()
            }
        crop: Counter[str] = Counter()
        if "tesseract" in args.scopes.split(","):
            for _, doc in docs[:: args.per_bucket]:
                crop += crop_study(doc, tmp)
        n = crop["targets"]
        crop_report = {
            "targets": n,
            "targets_not_on_page0": crop["targets_not_on_page0"],
            "by_input": {
                k: {
                    "mean_line_cer": crop[f"{k}:cer_sum_x1000"] / 1000 / n if n else None,
                    "value_hit_rate": crop[f"{k}:value_hit"] / n if n else None,
                }
                for k in ("full_page", "trusted_roi", "tight_crop")
            },
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "requirement": "FR-32.6 / G17 (long-array slice)",
        "scope": "offline_real (synthetic data; E09 real OCR; fixture is an oracle replay)",
        "suites": suites,
        "dataset": {
            "ref": f"synthetic-invoice@seed{SEED}",
            "rows": list(ROWS),
            "per_bucket": args.per_bucket,
        },
        "longtable": longtable,
        "crop": crop_report,
        "not_run": NOT_RUN,
        "run_manifest": run_manifest(
            REPO,
            command=["python", "tools/suite_eval.py", *(argv if argv is not None else sys.argv[1:])],
            seed=SEED,
            mock=False,
            dataset={"generator": invoice_gen.GENERATOR_VERSION, "rows": list(ROWS)},
            fingerprints={"evaluator": EVALUATOR_VERSION, "dpi": DPI},
            started_at=started,
        ),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"longtable": longtable, "crop": crop_report}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
