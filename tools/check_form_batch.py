"""Check paired native and raster versions of three synthetic forms against the same truth."""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from omniocr.data_factory.synth import _register_font, draw_text
from omniocr.intake.sandbox import run_worker

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import score
else:
    from .check_invoice_batch import score

forms = {
    "certificate": (
        "荣誉证书",
        [
            ("证书编号", "certificate_no", "TEST-6823"),
            ("获奖者", "holder", "陈晨"),
            ("荣誉称号", "title", "优秀技术志愿者"),
            ("颁发单位", "issuer", "远山测试中心"),
            ("颁发日期", "issue_date", "2025-05-16"),
        ],
    ),
    "business_license": (
        "营业执照",
        [
            ("统一社会信用代码", "uscc", "TEST123456789ABCDE"),
            ("名称", "name", "星河测试有限公司"),
            ("法定代表人", "legal_representative", "李明"),
            ("注册资本", "registered_capital", "壹佰万元整"),
            ("成立日期", "established", "2024-01-25"),
            ("住所", "address", "测试市示例路八号"),
        ],
    ),
    "red_header_notice": (
        "会议通知",
        [
            ("文号", "doc_no", "示例发〔2026〕26号"),
            ("发文机关", "issuer", "远山测试中心"),
            ("标题", "title", "关于举办技术交流会的通知"),
            ("成文日期", "issue_date", "2026-08-21"),
            ("收件地址", "recipient_address", "测试市南街十号"),
            ("发件地址", "sender_address", "测试市北街五号"),
        ],
    ),
}


def generate(root: Path) -> dict[str, dict[str, str]]:
    _register_font()
    inputs = root / "inputs"
    inputs.mkdir()
    for key, (title, entries) in forms.items():
        path = inputs / (key + ".pdf")
        c = Canvas(str(path), pagesize=(595, 700), invariant=1)
        c.setFillColorRGB(0.66, 0.09, 0.08)
        draw_text(c, 220, 617, title, 26)
        c.setFillColorRGB(0.12, 0.12, 0.14)
        draw_text(c, 188, 566, "合成测试样本 · 无法律效力", 15)
        c.line(55, 545, 540, 545)
        for i, (label, field, value) in enumerate(entries):
            if field in ("issue_date", "established"):
                value = value[:4] + "年" + value[5:7] + "月" + value[8:] + "日"
            draw_text(c, 70, 482 - 54 * i, label + "：" + value, 16)
        c.showPage()
        c.save()
        temp = root / (key + ".png")
        run_worker(["render", str(path), "application/pdf", "0", "180", "25000000", str(temp)])
        with Image.open(temp) as im:
            im.convert("RGB").save(inputs / (key + ".jpg"), quality=85)
    return {p.name: {field: value for _, field, value in forms[p.stem][1]} for p in sorted(inputs.iterdir())}


def check(cli: str, engine: str, root: Path) -> dict[str, Any]:
    expected = generate(root)
    return check_inputs(cli, engine, root, root / "inputs", expected)


def check_inputs(
    cli: str, engine: str, root: Path, source: Path, truth: dict[str, dict[str, str]]
) -> dict[str, Any]:
    expected = dict(truth)
    if len(expected) != 6:
        raise ValueError("Incomplete source pairs")
    invocation = [
        cli,
        "parse",
        "--profile",
        "cpu",
        "--engine",
        engine,
        "--auto-template",
        "--native-text",
        "auto",
        "--languages",
        "auto",
        "--dpi",
        "200",
        "--var",
        str(root / "work"),
        "--out",
        str(root / "out"),
        *(str(source / n) for n in expected),
    ]
    batch = json.loads(subprocess.run(invocation, capture_output=True, timeout=900, check=True).stdout)
    results = {}
    for job in batch["files"]:
        name = job["filename"]
        if job["scope"] != "offline_real" or job["status"] != "succeeded":
            raise ValueError(f"{name}: incomplete local run")
        result, archive = job["outputs"]
        bundle = json.loads(Path(result).read_text())
        label = bundle["template_route"]["label"]
        engines = {c["engine_id"] for c in bundle["document"]["candidates"]}
        if label != Path(name).stem or engines != ({"PDF_TEXT"} if name.endswith(".pdf") else {engine}):
            raise ValueError(f"{name}: unexpected route or provider")
        subprocess.run([cli, "verify-export", archive], capture_output=True, timeout=30, check=True)
        results[name] = dict(
            score(bundle, expected.pop(name)), template=label, engines=sorted(engines), zip_verified=True
        )
    if expected:
        raise ValueError("Missing results")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--engine", choices=("E04", "E01", "E09"), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="form-check-") as tmp:
        report = check(args.cli, args.engine, Path(tmp).resolve())
    print(json.dumps(report, indent=2))
    if any(item["unmatched"] or item["extra"] for item in report.values()):
        raise SystemExit(1)
