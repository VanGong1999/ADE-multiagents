"""End-to-end paired E09 check. Report all six fields, including abstentions."""

from __future__ import annotations

import argparse
import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np

from omniocr.cv import fixtures as fx
from omniocr.data_factory.dataset import _render_page
from omniocr.domain.scan_recovery import COMPOUND, CONTRAST

if TYPE_CHECKING or not __package__:
    from evaluate_combined_scans import samples
    from evaluate_contract_layouts import contract, run
else:
    from .evaluate_combined_scans import samples
    from .evaluate_contract_layouts import contract, run


def cases(group: str) -> Iterator[tuple[str, bytes, dict[str, str | None]]]:
    if group == "regression":
        for batch in ("development", "confirmation"):
            for name, png, truth in samples(batch):
                if name.endswith(("-stamp_motion", "-stamp_tilt_motion")):
                    yield f"{batch}-{name}", png, truth
        return
    for i, (a, b, sign, dpi, k, angle, cx, cy, color, blend) in enumerate(
        (
            ("青山运输有限公司", "明达机械有限公司", "王华", 230, 11, 3.0, 0.26, 0.33, (50, 50, 212), 0.9),
            ("海风科技有限公司", "大兴材料有限公司", "陈明", 260, 17, -4.5, 0.24, 0.31, (36, 36, 210), 1.0),
            ("中原机械有限公司", "南方贸易有限公司", "林华", 270, 19, 5.0, 0.28, 0.34, (32, 32, 222), 0.85),
            ("东海商贸有限公司", "山河科技有限公司", "周明", 245, 15, -3.5, 0.25, 0.29, (40, 40, 220), 1.0),
        )
        if group == "confirmation"
        else (
            ("华洋电气有限公司", "天蓝建材有限公司", "赵华", 225, 13, 3.5, 0.27, 0.30, (45, 45, 214), 0.93),
            ("金桥物流有限公司", "云峰电子有限公司", "吴明", 255, 15, -5.5, 0.24, 0.32, (26, 26, 218), 1.0),
            ("华安制造有限公司", "远大运输有限公司", "杨华", 275, 17, 4.0, 0.29, 0.34, (39, 39, 225), 0.88),
            ("东升贸易有限公司", "海洋机械有限公司", "方明", 235, 11, -2.5, 0.26, 0.29, (40, 40, 220), 0.96),
        )
    ):
        code = f"HT-2033-{2451 + i + (100 if group == 'holdout' else 0)}"
        lines = [f"甲方：{a}", f"乙方：{b}", f"签字人：{sign}"]
        truth = dict(
            contract_no=code, amount="18600.00", sign_date="2025-10-16", party_a=a, party_b=b, signer=sign
        )
        clean = _render_page(contract(lines, code), dpi)[:, :, ::-1].copy()
        marked = cv2.addWeighted(
            fx.stamp(clean, color=color, center=(cx, cy)), blend, clean, 1 - blend, 0
        ).astype(np.uint8, copy=False)
        for name, frame in [
            ("clear", clean),
            ("seal", marked),
            ("tilted", fx.rotate_bound(marked, angle)[0]),
        ]:
            if name != "clear":
                if i % 2:
                    frame = fx.motion_blur(frame.transpose(1, 0, 2), k).transpose(1, 0, 2).copy()
                else:
                    frame = fx.motion_blur(frame, k)
            ok, data = cv2.imencode(".png", frame)
            assert ok
            yield f"{i}-{name}", data.tobytes(), truth


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("group", choices=("regression", "confirmation", "holdout"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--baseline", action="store_true")
    args = ap.parse_args()
    version = COMPOUND if args.baseline else CONTRAST
    with tempfile.TemporaryDirectory() as tmp:
        results = run(Path(tmp), "on", version=version, inputs=cases(args.group))
    results.update(group=args.group, method=version)
    args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    print(results["counts"])
