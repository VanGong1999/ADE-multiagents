"""Paired synthetic small-print diagnostic. One full-line match per reference at its row."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from omniocr.engines.paddle_mobile import infer


def evaluate(root: Path, font: Path) -> list[dict[str, int]]:
    report = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, size in enumerate([15, 14, 13, 12]):
            p = Path(tmp) / f"{i}.png"
            im = Image.new("RGB", (2400, 3300), "white")
            draw = ImageDraw.Draw(im)
            lines = [
                "采购合同",
                f"合同编号：HT-2026-008{i}",
                "甲方：明川科技有限公司",
                "乙方：星河设备有限公司",
                f"合同总金额：人民币1288{i}.50元",
                "签订日期：2026年12月10日",
            ]
            for j, s in enumerate(lines):
                draw.text((180, 200 + 140 * j), s, fill="black", font=ImageFont.truetype(str(font), size))
            im.save(p)
            for limit in (960, 1536):
                rows = infer(root, p, *im.size, limit)
                correct = sum(
                    any(
                        text == s and abs(sum(point[1] for point in box) / 4 - (200 + 140 * j)) < 30
                        for text, box in rows
                    )
                    for j, s in enumerate(lines)
                )
                report.append(
                    dict(
                        font_px=size,
                        long_edge=limit,
                        expected=len(lines),
                        detected=len(rows),
                        correct=correct,
                    )
                )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--font", type=Path, default=Path("/System/Library/Fonts/STHeiti Medium.ttc"))
    args = parser.parse_args()
    print(json.dumps(evaluate(args.root, args.font), indent=2))
