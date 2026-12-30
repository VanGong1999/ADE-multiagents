"""Exercise all six accepted media types, a multi-record split and offline exports."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import conflicting_cny_contract, generate, ruled_table
from omniocr.intake.sandbox import run_worker

ROOT = Path(__file__).resolve().parents[1] / "web/src/assets/eval"


def generate_files(out: Path) -> None:
    out.mkdir()

    def render(name: str) -> Image.Image:
        png = out.parent / (name + ".png")
        run_worker(
            ["render", str(ROOT / (name + ".pdf")), "application/pdf", "0", "200", "25000000", str(png)]
        )
        with Image.open(png) as image:
            return image.convert("RGB")

    (out / "native-annex.pdf").write_bytes(generate(811, pages=3).pdf)
    (out / "conflict.pdf").write_bytes(conflicting_cny_contract().pdf)
    (out / "table.pdf").write_bytes(ruled_table(812).pdf)
    shutil.copyfile(ROOT / "p4-200.png", out / "invoice.png")
    render("receipt-0").save(out / "receipt.jpg", quality=88)
    render("receipt-4").save(out / "mismatch.webp", quality=90)
    render("p3").save(out / "contract.bmp")
    render("p1").save(
        out / "multipage.tiff", save_all=True, append_images=[render("p2")], compression="tiff_lzw"
    )
    render("receipt-1").save(out / "receipt-scan.pdf", resolution=200)


def check(cli: str, base: Path, engine: str = "E04") -> dict[str, Any]:
    source = base / "source"
    generate_files(source)
    return check_inputs(cli, engine, base, source)


def check_inputs(cli: str, engine: str, base: Path, source: Path) -> dict[str, Any]:
    def invoke(*args: str) -> dict[str, Any]:
        result = subprocess.run([cli, *args], capture_output=True, timeout=900)
        if result.returncode and not result.stdout:
            raise RuntimeError(f"{args[0]} failed with exit {result.returncode}")
        return dict(json.loads(result.stdout))

    work = str(base / "work")
    summary = invoke(
        "parse",
        "--profile",
        "cpu",
        "--engine",
        engine,
        "--var",
        work,
        "--out",
        str(base / "out"),
        "--auto-template",
        "--native-text",
        "auto",
        "--languages",
        "auto",
        "--dpi",
        "200",
        *map(str, sorted(source.iterdir())),
    )
    jobs = summary["files"]
    assert len(jobs) == len({f["job_id"] for f in jobs}) == 9
    assert {f["filename"] for f in jobs} == {f.name for f in source.iterdir()}
    report: dict[str, Any] = {}
    for item in jobs:
        name = item["filename"]
        result, archive = item["outputs"]
        subprocess.run([cli, "verify-export", archive], check=True, capture_output=True, timeout=30)
        bundle = json.loads(Path(result).read_text())
        doc = bundle["document"]
        pages = doc["pages"]
        native = name in {"conflict.pdf", "native-annex.pdf", "table.pdf"}
        assert item["scope"] == "offline_real"
        assert {c["engine_id"] for c in doc["candidates"]} == ({"PDF_TEXT"} if native else {engine})
        assert len(pages) == {"native-annex.pdf": 3, "multipage.tiff": 2}.get(name, 1)
        assert all(p["outcome"] == "ok" for p in pages)
        route = bundle["template_route"]
        fields = {v["name"]: v["normalized"] for v in bundle["fields"]}
        assert all(v["disposition"] != "accepted" for v in bundle["fields"])
        if name == "multipage.tiff":
            assert not fields and route["reason"] == "MULTIPLE_RECORDS"
            plan = {k: item[k] for k in ("revision", "revision_sha256")}
            plan["ranges"] = [dict(start=i, end=i + 1, template="purchase_contract") for i in range(2)]
            path = base / "plan.json"
            path.write_text(json.dumps(plan))
            split = invoke(
                "doc",
                "split",
                item["document_id"],
                "--plan",
                str(path),
                "--var",
                work,
                "--out",
                str(base / "split"),
                "--idempotency-key",
                "split-two",
            )
            assert split["status"] == "succeeded" and split["revision"] == item["revision"] + 1
            split_data = json.loads(Path(split["outputs"][0]).read_text())
            codes = [v["normalized"] for v in split_data["fields"] if v["name"].endswith(".contract_no")]
            assert codes == ["HT-2026-3782", "HT-2026-1234"]
            subprocess.run(
                [cli, "verify-export", split["outputs"][1]], check=True, capture_output=True, timeout=30
            )
        elif name == "table.pdf":
            assert not fields and route["reason"] == "NO_SIGNAL"
        else:
            assert item["status"] == "succeeded"
            if name == "conflict.pdf":
                assert fields["amount"] is None and fields["contract_no"] == "HT-2026-3782"
            elif name == "mismatch.webp":
                assert fields["total"] is None and fields["receipt_no"] == "CG-30005"
            elif name == "contract.bmp":
                assert fields["contract_no"] == "HT-2023-3642" and fields["amount"] == "939303.51"
            elif name == "invoice.png":
                assert fields["invoice_no"] == "31463883" and fields["total"] == "10147.45"
            elif name == "native-annex.pdf":
                assert fields["contract_no"] == generate(811, pages=3).ground_truth["fields"]["contract_no"]
            else:
                scan = name == "receipt-scan.pdf"
                truth = purchase_receipt(int(scan), swap=scan).ground_truth
                expected = dict(truth["fields"])
                for i, row in enumerate(truth["line_items"]):
                    expected.update({f"line_items[{i}].{k}": v for k, v in row.items()})
                assert fields == expected, name
        report[name] = dict(
            status=item["status"],
            pages=len(pages),
            template=route["label"],
            reason=route["reason"],
            fields=len(fields),
            normalized=sum(v is not None for v in fields.values()),
            engines=sorted({c["engine_id"] for c in doc["candidates"]}),
            zip_verified=True,
        )
    return {"files": report, "split_verified": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--engine", choices=("E01", "E04"), default="E04")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(check(args.cli, Path(tmp).resolve(), args.engine), indent=2))
