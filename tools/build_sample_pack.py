"""Generate and verify a synthetic document pack with the installed CPU workbench."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zipfile import ZIP_DEFLATED, ZipFile

if TYPE_CHECKING or not __package__:
    import check_form_batch
    import check_invoice_batch
    import check_mixed_batch
    import check_scan_batch
else:
    from tools import check_form_batch, check_invoice_batch, check_mixed_batch, check_scan_batch

GUIDE = """OmniOCR Hub · 多文件试用包

本包仅含合成数据，不能用作真实凭证。先解压，逐组选择文件上传。不要上传整个 ZIP 或根目录下的说明和核对结果。

所有组均使用 PP-OCRv5 Mobile、200 DPI 和自动选模板。每组可一次全选。
处理完成后点击字段回看原图，金额等关键字段仍需复核。

01-mixed   9 份混合文件，PDF 文字层选自动，语言选自动。
  contract.bmp 与 native-annex.pdf 适合核对合同编号和跨页条款。
  multipage.tiff 是两份合同。请检查第 1、2 页的分段和模板，再生成新版本。
  table.pdf 是普通表格，可直接核对表格并导出 Excel。
  conflict.pdf 的金额大小写冲突，mismatch.webp 的总计不一致。不要把缺失金额补成零。

02-forms   6 份表单，PDF 文字层选自动，语言选自动。
  证书、营业执照、通知各有 PDF 与 JPEG 两种版本。PDF 走文字层，JPEG 使用图像识别。
  需要对照时，在同一份图片上使用换引擎重读并核对版本差异。

03-invoices   4 份发票，关闭 PDF 文字层。
  invoice-2.pdf 故意印错了总额，核对明细与票面总额的提醒。
  invoice-3.pdf 包含竖排标签，检查购销双方是否对应。

04-scans   6 份扫描件，关闭 PDF 文字层，勾选自动方向和倾斜校正。
  观察 90°、180°、270°、轻度倾斜和模糊时的结果。可在处理过程查看方向依据。

checks.json 按文件列出生成此包时的检查结果。grounded 只计入有原文定位且与预期匹配的字段。
manifest.json 列出每个输入文件的大小和 SHA-256。重复版式与不同分辨率不代表独立样本。
"""


def check_results(group: str, results: dict[str, Any]) -> None:
    for name, row in results.items():
        if group == "01-mixed":
            partial = name in {"multipage.tiff", "table.pdf"}
            if not row["zip_verified"] or row["status"] != ("partial" if partial else "succeeded"):
                raise ValueError(f"{name}: unexpected status or invalid export")
            continue
        if (
            not row["expected"]
            or row["expected"] != row["grounded"]
            or row["unmatched"]
            or row["extra"]
            or row["total_mismatch"] != (group == "03-invoices" and name == "invoice-2.pdf")
            or (group == "04-scans" and row["state"] != "succeeded")
        ):
            raise ValueError(f"{name}: unexpected score or missing warning")


def collect(cli: str, base: Path, compare: bool = False) -> tuple[dict[str, Path], dict[str, object]]:
    sources: dict[str, Path] = {}
    reports: dict[str, object] = {}
    for group, count in (("01-mixed", 9), ("02-forms", 6), ("03-invoices", 4), ("04-scans", 6)):
        root = base / group
        root.mkdir()
        folder = root
        truth: dict[str, dict[str, str]] = {}
        if group == "01-mixed":
            folder = root / "source"
            check_mixed_batch.generate_files(folder)
        elif group == "02-forms":
            folder = root / "inputs"
            truth = check_form_batch.generate(root)
        elif group == "03-invoices":
            truth = check_invoice_batch.generate_files(root)
        else:
            truth = check_scan_batch.generate_files(root)
        expected = set(truth) if truth else {f.name for f in folder.iterdir()}
        for engine in ("E04", "E01") if compare else ("E04",):
            print(group, engine, flush=True)
            work = root / engine
            work.mkdir()
            if group == "01-mixed":
                report = check_mixed_batch.check_inputs(cli, engine, work, folder)
                results = report["files"]
            else:
                if group == "02-forms":
                    report = check_form_batch.check_inputs(cli, engine, work, folder, truth)
                elif group == "03-invoices":
                    report = check_invoice_batch.check_inputs(cli, engine, work, folder, truth)
                else:
                    report = check_scan_batch.check_inputs(
                        cli, engine, work, folder, truth, ["--auto-orient", "--deskew"]
                    )
                results = report
            if len(results) != count or set(results) != expected:
                raise ValueError(f"{group}: incomplete results")
            check_results(group, results)
            reports[group if engine == "E04" else "MinerU/" + group] = report
        for name in sorted(results):
            if (
                "\\" in name
                or Path(name).name != name
                or Path(name).suffix
                not in {
                    ".bmp",
                    ".jpg",
                    ".pdf",
                    ".png",
                    ".tiff",
                    ".webp",
                }
            ):
                raise ValueError("Unexpected input file")
            src = folder / name
            if src.is_symlink() or not src.is_file():
                raise ValueError("Missing generated input")
            sources[f"{group}/{name}"] = src
    return sources, reports


def write_pack(target: Path, sources: dict[str, Path], reports: dict[str, object]) -> None:
    manifest = {}
    with ZipFile(target, "x", compression=ZIP_DEFLATED) as archive:
        for name, path in sources.items():
            data = path.read_bytes()
            manifest[name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            archive.writestr(name, data)
        guide = GUIDE
        if "MinerU/01-mixed" in reports:
            guide += "\n同一批输入也用 MinerU 4.4.6 Basic 做了对照。\n"
            guide += "checks.json 中以 MinerU/ 开头的四组为对照结果，PDF 文字层另计。\n"
        archive.writestr("README.txt", guide)
        for key, payload in (("manifest", manifest), ("checks", reports)):
            archive.writestr(key + ".json", json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    with ZipFile(target) as archive:
        if archive.testzip() or len(archive.namelist()) != len(manifest) + 3:
            raise ValueError("Incomplete sample archive")
        for name, info in manifest.items():
            if hashlib.sha256(archive.read(name)).hexdigest() != info["sha256"]:
                raise ValueError("Input digest changed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument(
        "--compare-mineru", action="store_true", help="Run MinerU on each of the same files after PP-OCRv5"
    )
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Select a new ZIP filename")
    if not __debug__:
        parser.error("The mixed batch checks require assertions")
    with tempfile.TemporaryDirectory(prefix="omniocr-samples-") as tmp:
        inputs, reports = collect(args.cli, Path(tmp).resolve(), args.compare_mineru)
        write_pack(args.output, inputs, reports)
        print(len(inputs), "verified files", flush=True)


if __name__ == "__main__":
    main()
