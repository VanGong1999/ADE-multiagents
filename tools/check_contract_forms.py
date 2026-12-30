"""Offline CPU regression for shuffled, single-record contract summary tables."""

import argparse
import csv
import io
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from zipfile import ZipFile

from reportlab.pdfgen.canvas import Canvas

from omniocr.data_factory.synth import _register_font, draw_text

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import check_inputs
else:
    from .check_invoice_batch import check_inputs

LABELS = {
    "contract_no": "合同编号",
    "party_a": "甲方",
    "party_b": "乙方",
    "sign_date": "签订日期",
    "amount": "合同金额",
}


def samples(root: Path, *, side: bool = False, metadata: bool = False) -> dict[str, dict[str, str]]:
    _register_font()
    truth = {}
    for i in range(3):
        name = f"form-{i}.pdf"
        c = Canvas(str(root / name), pagesize=(840, 595), invariant=1)
        draw_text(c, 42, 540, "采购合同", 22)
        items = [
            ("合同编号", "HT-2026-232" + str(i)),
            ("甲方", "青山测试有限公司"),
            ("乙方", "山海示例有限公司"),
            ("签订日期", "2026年5月16日"),
            ("合同金额", "15600.00元"),
        ]
        items = items[i:] + items[:i]
        if side:
            items.append(("签字人", "张明"))
            if metadata:
                items.insert(i, ("项目名称", "设备采购"))
                items.insert(5, ("签订地点", "上海市"))
            pairs = 2 if i == 2 else 1
            rows = len(items) // pairs
            edges = [32, 165, 420, 553, 808] if pairs == 2 else [32, 205, 540]
            for x in edges:
                c.line(x, 490 - 55 * rows, x, 490)
            for j in range(rows + 1):
                c.line(edges[0], 490 - 55 * j, edges[-1], 490 - 55 * j)
            for j, (label, value) in enumerate(items):
                row, col = divmod(j, pairs)
                draw_text(c, edges[2 * col] + 12, 455 - 55 * row, label, 15)
                draw_text(c, edges[2 * col + 1] + 12, 455 - 55 * row, value, 14)
        else:
            for j in range(6):
                c.line(32 + 155 * j, 380, 32 + 155 * j, 490)
            for j in range(3):
                c.line(32, 380 + 55 * j, 807, 380 + 55 * j)
            for j, (label, value) in enumerate(items):
                draw_text(c, 44 + 155 * j, 455, label, 15)
                draw_text(c, 44 + 155 * j, 400, value, 14)
            draw_text(c, 42, 310, "签字人：张明", 16)
        c.save()
        truth[name] = dict(
            amount="15600.00",
            contract_no="HT-2026-232" + str(i),
            party_a="青山测试有限公司",
            party_b="山海示例有限公司",
            sign_date="2026-05-16",
            signer="张明",
        )
    return truth


def verify(root: Path, *, check_overlap: bool = False, side: bool = False) -> int:
    count = 0
    paths = list((root / "out").glob("*/result.json"))
    if len(paths) != 3:
        raise ValueError("incomplete batch")
    for path in paths:
        result = json.loads(path.read_text())
        document = result["document"]
        atoms = {a["atom_id"]: a for a in document["pages"][0]["atoms"]}
        fields = {f["name"]: f for f in result["fields"]}
        with ZipFile(path.with_name("export.zip")) as archive:
            rows = list(csv.DictReader(io.StringIO(archive.read("fields.csv").decode("utf-8-sig"))))
        if len(rows) != len(fields) or {row["field"] for row in rows} != set(fields):
            raise ValueError("missing or duplicate exported field")
        for row in rows:
            item = fields[row["field"]]
            if any(row[key] != item[key] for key in ("raw", "normalized", "disposition")):
                raise ValueError("CSV value or review state changed")
            if not item["evidence"] or any(
                row[key] != str(item["evidence"][0][key]) for key in ("page_index", "atom_id")
            ):
                raise ValueError("CSV citation changed")
        labels = {**LABELS, "signer": "签字人"} if side else LABELS
        for name, label in labels.items():
            field = fields[name]
            if len(field["evidence"]) != 1 or "FIELD_CONFLICT" in field["reasons"]:
                raise ValueError("missing or competing evidence")
            if name in ("contract_no", "amount") and field["disposition"] != "needs_review":
                raise ValueError("critical field not in review")
            ref = field["evidence"][0]
            start, end = ref["text_span"]
            if document["text"][start:end] != field["raw"] or ref["page_index"] != 0:
                raise ValueError("wrong text span")
            cell = atoms[ref["atom_id"]]
            for _ in range(2):
                if cell["kind"] == "cell":
                    break
                cell = atoms[cell["parent_id"]]
            attrs = cell["attributes"]
            if side:
                if cell["kind"] != "cell":
                    raise ValueError("citation outside the form")
                keys = [
                    a
                    for a in atoms.values()
                    if a["kind"] == "cell"
                    and a["parent_id"] == cell["parent_id"]
                    and a["attributes"]["row"] == attrs["row"]
                    and a["attributes"]["col"] + a["attributes"].get("col_span", 1) == attrs["col"]
                ]
                if (
                    len(keys) != 1
                    or keys[0]["text"].strip() != label
                    or field["provenance"]["label"] != label
                ):
                    raise ValueError("wrong left neighbor")
                count += 1
                continue
            if cell["kind"] != "cell" or attrs["row"] != 1:
                raise ValueError("citation outside the summary row")
            headers = [
                a
                for a in atoms.values()
                if a["kind"] == "cell"
                and a["parent_id"] == cell["parent_id"]
                and a["attributes"]["row"] == 0
                and a["attributes"]["col"] == attrs["col"]
                and a["attributes"].get("col_span", 1) == attrs.get("col_span", 1)
            ]
            if len(headers) != 1:
                raise ValueError("no unique covering header")
            title = headers[0]["text"] or " ".join(
                a["text"]
                for a in atoms.values()
                if a.get("parent_id") == headers[0]["atom_id"] and a["kind"] == "line"
            )
            if title.strip() != label:
                if (
                    not check_overlap
                    or field["disposition"] != "needs_review"
                    or "CONTRACT_HEADER_CONFLICT" not in field["reasons"]
                ):
                    raise ValueError("wrong source column or missing review warning")
                lines = [
                    a
                    for a in atoms.values()
                    if a.get("parent_id") == headers[0]["atom_id"] and a["kind"] == "line"
                ]
                intact = [a for a in lines if a["text"] == label and not a["attributes"].get("split_from")]
                pieces = [a for a in lines if a["attributes"].get("split_from")]
                if (
                    len(lines) != 2
                    or len(intact) != 1
                    or len(pieces) != 1
                    or field["provenance"]["label"] != label
                ):
                    raise ValueError("expected one intact header plus one split reading")
                if not set(intact[0]["candidate_ids"]).isdisjoint(pieces[0]["candidate_ids"]):
                    raise ValueError("reused header evidence")
                for axis in (0, 1):
                    original = [xy[axis] for xy in intact[0]["polygon"]]
                    piece = [xy[axis] for xy in pieces[0]["polygon"]]
                    if not min(original) <= min(piece) < max(piece) <= max(original):
                        raise ValueError("split reading is outside the header")
            count += 1
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--side", action="store_true", help="Check one or two label/value pairs per row")
    parser.add_argument("--metadata", action="store_true", help="Include project name and signing location")
    parser.add_argument("--dual", action="store_true", help="Require E04 and E09 in CPU audit mode")
    args = parser.parse_args()
    if args.metadata:
        args.side = True
    with tempfile.TemporaryDirectory(prefix="contract-forms-") as tmp:
        root = Path(tmp)
        truth = samples(root, side=args.side, metadata=args.metadata)
        scores = check_inputs(
            args.cli,
            "E04",
            root,
            root,
            truth,
            routes=dict.fromkeys(truth, "purchase_contract"),
            cross_check="E09" if args.dual else None,
        )
        print(json.dumps(scores, indent=2))
        if any(r["unmatched"] or r["extra"] or not r["route_correct"] for r in scores.values()):
            raise SystemExit(1)
        print("verified source cells", verify(root, side=args.side, check_overlap=args.dual))
