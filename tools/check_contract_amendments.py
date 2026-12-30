"""Verify current contract numbers, prices or signing dates in a mixed batch of synthetic amendments."""

import argparse
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from reportlab.pdfgen.canvas import Canvas

from omniocr.data_factory.synth import _register_font, draw_text

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import check_inputs
else:
    from .check_invoice_batch import check_inputs

CASES = (
    ("变更前合同金额", "变更后合同金额"),
    ("调整前合同总金额", "调整后合同总金额"),
    ("原约定合同总金额", "本合同总金额"),
    ("上次合同金额", "本合同金额"),
    ("旧合同总金额", "变更后合同总价"),
    ("原合同约定的合同金额", "调整后合同价款"),
)


NUMBER_LABELS = (
    ("变更前合同编号", "变更后合同编号"),
    ("调整前甲方合同编号", "甲方合同编号"),
    ("修改前的采购合同编号", "本合同编号"),
    ("原合同号", "合同号"),
    ("原协议编号", "本协议编号"),
    ("旧合同号", "乙方合同号"),
)
DATE_PREFIXES = ("变更前合同", "调整前", "更正前的合同", "修订前协议", "修改前合同", "更新前合同")


def samples(root: Path, *, dates: bool = False, numbers: bool = False) -> dict[str, dict[str, str]]:
    _register_font()
    truth = {}
    if numbers:
        rows = [(old + "：HT-2023-003", "合同金额：15600.00元") for old, _ in NUMBER_LABELS]
    elif dates:
        rows = [(prefix + "签订日期：2023年2月1日", "合同金额：15600.00元") for prefix in DATE_PREFIXES]
    else:
        rows = [(old + "：12000.00元", new + "：15600.00元") for old, new in CASES]
    for i, (prior, current) in enumerate(rows):
        name = f"change-{i}.pdf"
        code = f"HT-2026-231{i}" if numbers else f"HT-2026-228{i}"
        label = NUMBER_LABELS[i][1] if numbers else "合同编号"
        c = Canvas(str(root / name), pagesize=(595, 720), invariant=1)
        for j, line in enumerate(
            [
                "采购合同",
                label + "：" + code,
                "甲方：青山测试有限公司",
                "乙方：山海示例有限公司",
                prior,
                prior,
                current,
                "签订日期：2026年5月16日",
                "签字人：张明",
            ]
        ):
            draw_text(c, 54, 655 - j * 55, line, 16)
        c.save()
        truth[name] = dict(
            amount="15600.00",
            contract_no=code,
            party_a="青山测试有限公司",
            party_b="山海示例有限公司",
            sign_date="2026-05-16",
            signer="张明",
        )
    return truth


def verify(root: Path, *, dates: bool = False, numbers: bool = False) -> None:
    paths = list((root / "out").glob("*/result.json"))
    if len(paths) != len(NUMBER_LABELS if numbers else DATE_PREFIXES if dates else CASES):
        raise ValueError("incomplete batch")
    for path in paths:
        bundle = json.loads(path.read_text())
        if numbers:
            code = next(f for f in bundle["fields"] if f["name"] == "contract_no")
            if (
                code["disposition"] != "needs_review"
                or "FIELD_CONFLICT" in code["reasons"]
                or len(code["evidence"]) != 1
                or not code["normalized"]
                or not code["normalized"].startswith("HT-2026-231")
            ):
                raise ValueError("wrong contract number or review state")
            start, end = code["evidence"][0]["text_span"]
            if bundle["document"]["text"][start:end] != code["raw"] or code["raw"] != code["normalized"]:
                raise ValueError("wrong contract number citation")
        if dates:
            date = next(f for f in bundle["fields"] if f["name"] == "sign_date")
            if (
                date["normalized"] != "2026-05-16"
                or "FIELD_CONFLICT" in date["reasons"]
                or len(date["evidence"]) != 1
            ):
                raise ValueError("incorrect signing date or conflict")
            start, end = date["evidence"][0]["text_span"]
            if bundle["document"]["text"][start:end] != date["raw"] or date["raw"] != "2026年5月16日":
                raise ValueError("wrong signing date citation")
        field = next(f for f in bundle["fields"] if f["name"] == "amount")
        if field["disposition"] != "needs_review" or "FIELD_CONFLICT" in field["reasons"]:
            raise ValueError("incorrect review state")
        if len(field["evidence"]) != 1 or field["normalized"] != "15600.00":
            raise ValueError("missing or wrong price")
        ref = field["evidence"][0]
        line = next(a for a in bundle["document"]["pages"][0]["atoms"] if a["atom_id"] == ref["atom_id"])
        if "15600.00" not in line["text"] or "12000.00" in line["text"]:
            raise ValueError("wrong price citation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--numbers", action="store_true", help="repeat superseded contract numbers")
    mode.add_argument(
        "--dates", action="store_true", help="repeat prior signing dates instead of prior prices"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="amendments-") as tmp:
        root = Path(tmp)
        truth = samples(root, dates=args.dates, numbers=args.numbers)
        scores = check_inputs(
            args.cli, "E04", root, root, truth, routes=dict.fromkeys(truth, "purchase_contract")
        )
        print(json.dumps(scores, indent=2))
        if any(r["unmatched"] or r["extra"] or not r["route_correct"] for r in scores.values()):
            raise SystemExit(1)
        verify(root, dates=args.dates, numbers=args.numbers)
