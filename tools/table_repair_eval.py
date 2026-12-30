"""Compare table reread policies on frozen synthetic development invoices using the local CPU engine."""

from __future__ import annotations

import argparse
import json
import tempfile
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from unittest.mock import patch

from omniocr.data_factory.dataset import build, load
from phase5_eval import run_condition, summarize


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="omniocr-table-repair-") as tmp:
        root = Path(tmp)
        ds = build(root / "ds", "smoke", "1.0.0", profile="smoke", seed=42).path
        header, samples = load(ds)
        dev = [s for s in samples if s.split == "dev" and s.doc_type == "vat_invoice"]
        conditions = {}
        for name in ("label_value_only", "all_numeric_cells", "critical_numeric_cells"):
            policy: AbstractContextManager[object]
            if name == "all_numeric_cells":
                policy = patch(
                    "omniocr.repair.diagnose._cited_cells",
                    side_effect=lambda page, _: {atom.atom_id for atom in page.atoms if atom.kind == "cell"},
                )
            elif name == "label_value_only":
                policy = patch("omniocr.repair.diagnose._cited_cells", return_value=set())
            else:
                policy = nullcontext()
            with policy:
                rows, extra = run_condition("tesseract_chinese", dev, ds, root / name)
            result = summarize(rows, extra)
            conditions[name] = {k: result[k] for k in ("cer", "critical_fields", "documents", "pages")}
    report = {
        "scope": "synthetic dev invoices, offline E09",
        "dataset": header["manifest_sha256"],
        "conditions": conditions,
    }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
