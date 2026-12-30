"""Isolate ADE local repairs on synthetic contracts. Review proposals never count as extracted fields."""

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
from omniocr.domain.scan_recovery import CONTRAST, PARTIAL

if TYPE_CHECKING or not __package__:
    from evaluate_contract_layouts import contract, run
    from evaluate_seal_contrast import cases
else:
    from .evaluate_contract_layouts import contract, run
    from .evaluate_seal_contrast import cases


def cohort(group: str) -> Iterator[tuple[str, bytes, dict[str, str | None]]]:
    if group == "clean":
        for i, (buyer, seller, sign, dpi) in enumerate(
            (
                ("飞跃设备有限公司", "泰山机械有限公司", "孙强", 210),
                ("海星工程有限公司", "佳和物流有限公司", "周平", 230),
                ("永昌纺织有限公司", "华达贸易有限公司", "刘峰", 240),
                ("春风仪器有限公司", "智远电气有限公司", "赵春", 250),
                ("旭升运输有限公司", "盛业实业有限公司", "方莉", 260),
                ("锦华材料有限公司", "北辰化工有限公司", "陆文", 280),
                ("南方水务有限公司", "百川食品有限公司", "冯雪", 300),
                ("晨曦新能源有限公司", "天宇商贸有限公司", "彭刚", 270),
            )
        ):
            lines = (
                ["甲方：" + buyer, "乙方：" + seller]
                if i % 2 == 0
                else ["乙方（供方）：" + seller, "甲方（需方）：" + buyer]
            )
            lines.append("签字人：" + sign)
            code = f"HT-2036-{6100 + i}"
            amount = f"{13500 + i * 1203:,}.{19 + i:02d}"
            frame = _render_page(contract(lines, code, amount=amount), dpi)[:, :, ::-1].copy()
            ok, png = cv2.imencode(".png", frame)
            assert ok
            yield (
                f"{i}-clean",
                png.tobytes(),
                dict(
                    contract_no=code,
                    amount=amount.replace(",", ""),
                    sign_date="2025-10-16",
                    party_a=buyer,
                    party_b=seller,
                    signer=sign,
                ),
            )
        return
    if group == "regression":
        yield from cases("holdout")
        return
    for i, (a, b, sign, amount, dpi, angle, length) in enumerate(
        (
            ("青云物流有限公司", "星辰运输有限公司", "周华", "12,468.72", 225, 4.5, 13),
            ("永和材料有限公司", "朝阳电气有限公司", "王刚", "29,060.36", 260, -3.5, 15),
            ("明清机械有限公司", "远方商贸有限公司", "黄明", "16,840.00", 275, 4.0, 17),
            ("东风实业有限公司", "青山商务有限公司", "郭华", "75,301.23", 245, -5.5, 11),
            ("万兴运输有限公司", None, "李军", "19,000.00", 240, 3.5, 15),
            (None, "星源机械有限公司", "陈红", "81,123.67", 255, -4.5, 17),
        )
        if group == "confirmation"
        else (
            ("新城运输有限公司", "和盛贸易有限公司", "田华", "16,480.95", 235, -3.5, 15),
            ("飞达电气有限公司", "永盛材料有限公司", "张军", "37,980.53", 250, 4.0, 13),
            ("海天科技有限公司", "安泰机械有限公司", "王涛", "68,402.19", 265, -5.0, 19),
            ("荣华商贸有限公司", "旭日建材有限公司", "张红", "81,362.87", 255, 3.5, 17),
            (None, "嘉明电子有限公司", "杜华", "19,567.29", 230, -5.5, 13),
            ("鸿远工程有限公司", None, "林军", "46,075.33", 270, 4.5, 15),
        )
    ):
        lines = ["甲方：" + (a or ""), "乙方：" + (b or ""), "签字人：" + sign]
        if i % 2:
            lines[:2] = reversed(lines[:2])
        code = f"HT-2034-{3881 + i + (group == 'holdout') * 200}"
        clean = _render_page(contract(lines, code, amount=amount), dpi)[:, :, ::-1].copy()
        marked = fx.rotate_bound(fx.stamp(clean, center=(0.28, 0.33)), angle)[0]
        frame = (
            fx.motion_blur(marked, length)
            if i % 2 == 0
            else fx.motion_blur(marked.transpose(1, 0, 2), length).transpose(1, 0, 2).copy()
        )
        for variant, image in [("clear", clean), ("compound", frame)]:
            ok, png = cv2.imencode(".png", image)
            assert ok
            yield (
                f"{i}-{variant}",
                png.tobytes(),
                dict(
                    contract_no=code,
                    amount=amount.replace(",", ""),
                    sign_date="2025-10-16",
                    party_a=a,
                    party_b=b,
                    signer=sign,
                ),
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("group", choices=("regression", "confirmation", "holdout", "clean"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--off", action="store_true")
    ap.add_argument("--prior", action="store_true")
    args = ap.parse_args()
    method = CONTRAST if args.prior else PARTIAL
    with tempfile.TemporaryDirectory() as tmp:
        report = run(
            Path(tmp), "on", version=method, repair="off" if args.off else "auto", inputs=cohort(args.group)
        )
    report.update(group=args.group, method=method)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report["counts"])
