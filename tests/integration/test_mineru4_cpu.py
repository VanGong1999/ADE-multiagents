"""Check all visible values in the three fixed reference PDFs via the local CPU workflow."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from tools.score_ocr_pair import reference

ROOT = Path(__file__).resolve().parents[2]


def check_batch(summary: dict, cli: str) -> None:
    expected = reference()
    for f in summary["files"]:
        assert f["status"] == "succeeded" and f["scope"] == "offline_real"
        fields = expected.pop(f["filename"])
        result, archive = f["outputs"]
        bundle = json.loads(Path(result).read_text())
        doc = bundle["document"]
        assert {c["engine_id"] for c in doc["candidates"]} == {"E01"}
        assert len(bundle["fields"]) == len(fields)
        assert {v["name"]: v["normalized"] for v in bundle["fields"]} == fields
        for v in bundle["fields"]:
            assert v["disposition"] != "accepted"
            assert any(
                e["polygon"] and e["text_span"] and doc["text"][slice(*e["text_span"])] == v["raw"]
                for e in v["evidence"]
            )
        subprocess.run([cli, "verify-export", archive], capture_output=True, check=True, timeout=30)
    assert not expected


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("OMNIOCR_MINERU4_DIR"), reason="no local MinerU 4 environment")
def test_basic_batch(tmp_path: Path) -> None:
    cli = str(ROOT / ".venv/bin/omniocr")
    cmd = [
        cli,
        "parse",
        "--profile",
        "cpu",
        "--engine",
        "E01",
        "--dpi",
        "200",
        "--native-text",
        "off",
        "--auto-template",
        "--var",
        str(tmp_path / "work"),
        "--out",
        str(tmp_path / "out"),
    ]
    cmd.extend(str(ROOT / "web/src/assets/eval" / name) for name in reference())
    result = subprocess.run(cmd, check=True, capture_output=True, timeout=450)
    check_batch(json.loads(result.stdout), cli)


def check_continued_invoice(bundle: dict, truth: dict, engine: str) -> None:
    """Check addresses independently of amount strings, including repeated values."""
    doc = bundle["document"]
    route = bundle["template_route"]
    assert route["label"] == "vat_invoice" and route["pages"][1]["link_basis"] == "invoice_table"
    assert {c["engine_id"] for c in doc["candidates"]} == {engine}
    expected = dict(truth["fields"])
    addresses = {}
    for table in truth["tables"]:
        for row in table["item_rows"]:
            i = row["item"]
            for col, key in enumerate(("name", "quantity", "amount"), 1):
                name = f"line_items[{i}].{key}"
                expected[name] = truth["line_items"][i][key]
                addresses[name] = (table["page_index"], row["row"], col)
    assert len(bundle["fields"]) == len(expected) == 84
    assert {v["name"]: v["normalized"] for v in bundle["fields"]} == expected
    atoms = {a["atom_id"]: a for page in doc["pages"] for a in page["atoms"]}
    for field in bundle["fields"]:
        assert field["disposition"] != "accepted"
        for ev in field["evidence"]:
            if (
                not ev["polygon"]
                or not ev["text_span"]
                or doc["text"][slice(*ev["text_span"])] != field["raw"]
            ):
                continue
            atom = atoms[ev["atom_id"]]
            if field["name"] in addresses:
                cell = atom if atom["kind"] == "cell" else atoms[atom["parent_id"]]
                assert cell["kind"] == "cell" and ev["page_index"] == cell["page_index"]
                assert (
                    cell["page_index"],
                    cell["attributes"]["row"],
                    cell["attributes"]["col"],
                ) == addresses[field["name"]]
            break
        else:
            pytest.fail(f"Missing grounded value for {field['name']}")


@pytest.mark.integration
@pytest.mark.parametrize("engine", ["E04", "E01"])
def test_continued_invoice_cpu(tmp_path: Path, engine: str) -> None:
    from omniocr.data_factory.invoice import generate_invoice

    if not os.environ.get({"E04": "OMNIOCR_PADDLE_DIR", "E01": "OMNIOCR_MINERU4_DIR"}[engine]):
        pytest.skip("requires local CPU model")
    sample = generate_invoice(120, rows=25)
    pdf = tmp_path / "multi.pdf"
    pdf.write_bytes(sample.pdf)
    result = subprocess.run(
        [
            str(ROOT / ".venv/bin/omniocr"),
            "parse",
            "--profile",
            "cpu",
            "--engine",
            engine,
            "--dpi",
            "200",
            "--native-text",
            "off",
            "--auto-template",
            "--var",
            str(tmp_path / "work"),
            "--out",
            str(tmp_path / "out"),
            str(pdf),
        ],
        check=True,
        capture_output=True,
        timeout=450,
    )
    summary = json.loads(result.stdout)
    assert summary["status"] == "succeeded" and summary["scope"] == "offline_real"
    check_continued_invoice(json.loads(Path(summary["outputs"][0]).read_bytes()), sample.ground_truth, engine)
