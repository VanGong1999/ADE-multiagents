"""Score literal VAT fields, including optional multi-page source row and column checks."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from omniocr.data_factory.invoice import generate_invoice
from omniocr.domain.evidence import CitationIndex
from omniocr.domain.ir import DocumentRevision


def generate_files(root: Path, *, long_tables: bool = False) -> dict[str, dict[str, str]]:
    expected = {}
    for i, count in enumerate((21, 43, 52) if long_tables else (1, 2, 3, 4)):
        sample = generate_invoice(
            (18400 if long_tables else 820) + i,
            rows=count,
            contradiction=i == 2,
            vertical_sections=i == (1 if long_tables else 3),
        )
        if long_tables:
            (root / f"invoice-{i}.rows.json").write_text(json.dumps(sample.ground_truth["tables"]))
        path = root / f"invoice-{i}.pdf"
        path.write_bytes(sample.pdf)
        truth = sample.ground_truth
        fields = dict(truth["fields"])
        for index, row in enumerate(truth["line_items"]):
            for key in ("name", "quantity", "amount"):
                fields[f"line_items[{index}].{key}"] = row[key]
        expected[path.name] = fields
    return expected


def score(
    bundle: dict[str, Any], truth: dict[str, str], *, tables: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    fields = {f["name"]: f for f in bundle["fields"]}
    if len(fields) != len(bundle["fields"]):
        raise ValueError("duplicate field path")
    index = CitationIndex(DocumentRevision.model_validate(bundle["document"]))
    misplaced = misplaced_items(bundle, tables) if tables else []
    matched = []
    grounded = []
    wrong = []
    for name, value in truth.items():
        field = fields.get(name, {})
        actual = field.get("normalized")
        if actual != value:
            if actual is not None:
                wrong.append(name)
            continue
        matched.append(name)
        if (
            name not in misplaced
            and field["evidence"]
            and all(index.quote(e, field["raw"]) for e in field["evidence"])
        ):
            grounded.append(name)
    return {
        **({"misplaced": misplaced} if tables is not None else {}),
        "expected": len(truth),
        "exact": len(matched),
        "grounded": len(grounded),
        "unmatched": sorted(truth.keys() - set(grounded)),
        "wrong": wrong,
        "extra": sorted(fields.keys() - truth.keys()),
        "total_mismatch": "DERIVATION_MISMATCH" in fields.get("total", {}).get("reasons", []),
    }


def misplaced_items(bundle: dict[str, Any], tables: list[dict[str, Any]]) -> list[str]:
    """A matching value from a different source row or column does not count."""
    atoms = {a["atom_id"]: a for page in bundle["document"]["pages"] for a in page["atoms"]}
    fields = {f["name"]: f for f in bundle["fields"]}
    bad = []
    for table in tables:
        for record in table["item_rows"]:
            columns = table.get("field_columns", {"name": 1, "quantity": 2, "amount": 3})
            for key, col in columns.items():
                name = f"line_items[{record['item']}].{key}"
                evidence = fields.get(name, {}).get("evidence", [])
                if len(evidence) != 1:
                    bad.append(name)
                    continue
                ref = evidence[0]
                atom = atoms.get(ref["atom_id"])
                for _ in range(2):
                    if not atom or atom["kind"] == "cell":
                        break
                    atom = atoms.get(atom.get("parent_id", ""))
                if (
                    not atom
                    or atom["kind"] != "cell"
                    or atom["page_index"] != table["page_index"]
                    or ref["page_index"] != table["page_index"]
                    or atom["attributes"].get("row") != record["row"]
                    or atom["attributes"].get("col") != col
                ):
                    bad.append(name)
    return bad


def run(cli: str, engine: str, root: Path, *, long_tables: bool = False) -> dict[str, Any]:
    expected = generate_files(root, long_tables=long_tables)
    return check_inputs(cli, engine, root, root, expected, long_tables=long_tables)


def check_inputs(
    cli: str,
    engine: str,
    root: Path,
    source: Path,
    truth: dict[str, dict[str, str]],
    *,
    long_tables: bool = False,
    check_cells: bool = False,
    routes: dict[str, str] | None = None,
    cross_check: str | None = None,
) -> dict[str, Any]:
    if cross_check == engine:
        raise ValueError("cross-check requires distinct engines")
    engines = {engine}
    audit = []
    if cross_check:
        engines.add(cross_check)
        audit = ["--engine", cross_check, "--mode", "audit", "--repair", "off", "--languages", "chi_sim+eng"]
    expected = dict(truth)
    command = [
        cli,
        "parse",
        "--profile",
        "cpu",
        "--engine",
        engine,
        *audit,
        "--native-text",
        "off",
        "--auto-template",
        "--dpi",
        "200",
        "--var",
        str(root / "work"),
        "--out",
        str(root / "out"),
        *(str(source / name) for name in expected),
    ]
    batch = json.loads(subprocess.run(command, capture_output=True, timeout=600, check=True).stdout)
    results = {}
    for job in batch["files"]:
        name = job["filename"]
        if job["status"] != "succeeded" or job["scope"] != "offline_real":
            raise ValueError(f"{name}: incomplete local OCR")
        result, archive = job["outputs"]
        bundle = json.loads(Path(result).read_text())
        if {c["engine_id"] for c in bundle["document"]["candidates"]} != engines:
            raise ValueError(f"{name}: unexpected engine")
        subprocess.run([cli, "verify-export", archive], capture_output=True, timeout=30, check=True)
        if name not in expected:
            raise ValueError("unexpected or duplicate result")
        with (source / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != bundle["document"]["source_sha256"]:
                raise ValueError(f"{name}: source mismatch")
        target = expected.pop(name)
        tables = None
        if check_cells or long_tables:
            tables = json.loads((source / name).with_suffix(".rows.json").read_text())
            if not tables and any(k.startswith("line_items[") for k in target):
                raise ValueError(f"{name}: missing cell expectations")
        results[name] = score(bundle, target, tables=tables)
        if routes is not None:
            report = results[name]
            report["route_correct"] = bundle["template_route"]["label"] == routes[name]
            report["missing"] = sorted(
                target.keys() - {f["name"] for f in bundle["fields"] if f["normalized"] is not None}
            )

        if long_tables:
            assert tables is not None
            results[name]["pages"] = len(bundle["document"]["pages"])
            if len(tables) != results[name]["pages"] or bundle["template_route"]["label"] != "vat_invoice":
                raise ValueError(f"{name}: incomplete table chain")
    if expected:
        raise ValueError("missing document")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--engine", choices=("E01", "E04", "E09"), required=True)
    parser.add_argument(
        "--long-tables", action="store_true", help="Check repeated headers and source cells over seven pages"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="invoice-check-") as tmp:
        report = run(args.cli, args.engine, Path(tmp), long_tables=args.long_tables)
    print(json.dumps(report, indent=2))
    if any(
        item["unmatched"]
        or item["extra"]
        or item.get("misplaced")
        or item["total_mismatch"] != (name == "invoice-2.pdf")
        for name, item in report.items()
    ):
        raise SystemExit(1)
