"""Paired CPU experiment: multiple degradations of synthetic forms, fixed input order."""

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
from omniocr.domain.scan_recovery import COMPOUND, LEGACY

if TYPE_CHECKING or not __package__:
    from evaluate_contract_layouts import contract, run
else:
    from .evaluate_contract_layouts import contract, run


def samples(group: str) -> Iterator[tuple[str, bytes, dict[str, str | None]]]:
    controls = (
        [
            ("东方运输有限公司", "长城材料有限公司", "李华", 220, 15, -4.0),
            ("天成机械有限公司", "星光科技有限公司", "张明", 250, 19, 3.5),
        ]
        if group == "development"
        else [
            ("长江运输有限公司", "天地商贸有限公司", "张华", 240, 13, 5.5),
            ("明月科技有限公司", "大地机械有限公司", "刘明", 280, 21, -3.0),
        ]
    )
    for i, (a, b, sign, dpi, k, angle) in enumerate(controls):
        code = f"HT-2032-{1301 + i + (group != 'development') * 40}"
        lines = [f"甲方：{a}", f"乙方：{b}", f"签字人：{sign}"]
        truth: dict[str, str | None] = dict(
            contract_no=code, amount="18600.00", sign_date="2025-10-16", party_a=a, party_b=b, signer=sign
        )
        clean = _render_page(contract(lines, code), dpi)[:, :, ::-1].copy()
        for chain in (
            "clean",
            "tilt_stamp",
            "tilt_motion",
            "motion_tilt",
            "motion_stamp",
            "stamp_motion",
            "tilt_motion_stamp",
            "stamp_tilt_motion",
        ):
            frame = clean
            for op in chain.split("_"):
                if op == "tilt":
                    frame = fx.rotate_bound(frame, angle)[0]
                elif op == "motion":
                    if i == 1:
                        frame = fx.motion_blur(frame.transpose(1, 0, 2), k).transpose(1, 0, 2).copy()
                    else:
                        frame = fx.motion_blur(frame, k)
                elif op == "stamp":
                    frame = fx.stamp(frame, center=(0.25, 0.30))
            ok, png = cv2.imencode(".png", frame)
            assert ok
            yield f"{i}-{chain}", png.tobytes(), truth


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("group", choices=("development", "confirmation"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--legacy", action="store_true")
    args = ap.parse_args()
    method = LEGACY if args.legacy else COMPOUND
    with tempfile.TemporaryDirectory() as tmp:
        data = run(Path(tmp), "on", version=method, inputs=samples(args.group))
    data.update(group=args.group, method=method)
    args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    print(data["counts"])
