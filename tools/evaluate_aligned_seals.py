"""Paired v4/v5 test for synthetic stamped pages blurred before rotation. No internal inputs."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import cv2

from omniocr.cv import fixtures as fx
from omniocr.data_factory.dataset import _render_page
from omniocr.domain.scan_recovery import METHOD, PARTIAL

if TYPE_CHECKING or not __package__:
    from evaluate_contract_layouts import contract, run
    from evaluate_line_repairs import cohort
else:
    from .evaluate_contract_layouts import contract, run
    from .evaluate_line_repairs import cohort


def samples(group: str) -> Iterator[tuple[str, bytes, dict[str, str | None]]]:
    if group == "names":
        yield from cohort("clean")
        yield next(row for row in cohort("holdout") if row[0] == "1-clear")
        return
    for i, (buyer, seller, person, dpi, angle, length) in enumerate(
        (
            ("新湖金属有限公司", "汇康商贸有限公司", "蒋平", 220, 3.5, 11),
            ("云州食品有限公司", "佳胜机电有限公司", "刘晨", 235, -4, 13),
            ("松华设备有限公司", "欣荣建材有限公司", "杨凯", 250, 5, 15),
            ("金源运输有限公司", "顺通机械有限公司", "林敏", 265, -3, 17),
            (None, "辉达材料有限公司", "赵涵", 245, -5.5, 13),
            ("丰禾商贸有限公司", None, "韩梅", 230, 4.5, 11),
            ("星月工程有限公司", "青河电气有限公司", "周旭", 255, -4.5, 17),
            ("西林水务有限公司", "长青化工有限公司", "程雪", 260, 3.5, 15),
        )
    ):
        lines = ["甲方：" + (buyer or ""), "乙方：" + (seller or ""), "签字人：" + person]
        if i % 3 == 1:
            lines[:2] = reversed(lines[:2])
        code = f"HT-2037-{5101 + i}"
        amount = f"{23370 + i * 2365:,}.{23 + 2 * i:02d}"
        clean = _render_page(contract(lines, code, amount=amount), dpi)[:, :, ::-1].copy()
        seal = fx.stamp(clean, center=(0.28, 0.33))
        frame = (
            fx.motion_blur(seal.transpose(1, 0, 2), length).transpose(1, 0, 2).copy()
            if i % 2
            else fx.motion_blur(seal, length)
        )
        ok, data = cv2.imencode(".png", fx.rotate_bound(frame, angle)[0])
        assert ok
        yield (
            f"{i}-{'vertical' if i % 2 else 'horizontal'}",
            data.tobytes(),
            dict(
                contract_no=code,
                amount=amount.replace(",", ""),
                sign_date="2025-10-16",
                party_a=buyer,
                party_b=seller,
                signer=person,
            ),
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("group", choices=("names", "holdout"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--prior", action="store_true")
    args = ap.parse_args()
    method = PARTIAL if args.prior else METHOD
    with tempfile.TemporaryDirectory() as tmp:
        report = run(
            Path(tmp),
            "on",
            version=method,
            repair="auto",
            review_names=args.group == "names",
            inputs=samples(args.group),
        )
    report.update(group=args.group, method=method)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report["counts"])
