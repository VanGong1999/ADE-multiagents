"""Run a local MinerU smoke test with a bar chart and a line chart on a page without body text."""

import argparse
import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from omniocr.engines.base import PageInput
from omniocr.engines.mineru4 import MinerU4

TITLES = ["Orders by quarter (units)", "Monthly volume (units)"]


def sample(font_path: Path) -> Image.Image:
    img = Image.new("RGB", (1400, 1820), "white")
    d = ImageDraw.Draw(img)

    def label(x: int, y: int, text: str, n: int = 32, anchor: str = "mm") -> None:
        d.text((x, y), text, fill="#102036", font=ImageFont.truetype(str(font_path), n), anchor=anchor)

    label(700, 86, "Quarterly Review", 48)
    for i, title in enumerate(TITLES):
        top = 160 + 810 * i
        label(180, top + 18, "Units", 28)
        for j, c in enumerate(["#135499", "#cf4672"]):
            x = 660 + 270 * j
            d.rectangle((x, top, x + 35, top + 30), fill=c)
            label(x + 48, top + 15, ["Online", "In store"][j], 30, "lm")
        base = top + 520
        for k in range(5):
            y = base - 100 * k
            label(135, y, str(25 * k), 24, "rm")
            d.line((150, y, 1260, y), fill="#b0b4bd", width=2)
        d.line((150, top + 120, 150, base, 1260, base), fill="black", width=3)
        for k in range(4):
            x = 290 + k * 273
            label(x, base + 35, ["Q1", "Q2", "Q3", "Q4"][k] if not i else ["Jan", "Feb", "Mar", "Apr"][k], 28)
        for j, series in enumerate([[25, 40, 36, 67], [47, 83, 59, 80]]):
            c = ["#135499", "#cf4672"][j]
            points: list[int] = []
            for k, v in enumerate(series):
                x = 290 + k * 273 + (0 if i else 90 * j - 45)
                y = base - v * 4
                if i:
                    d.ellipse((x - 8, y - 8, x + 8, y + 8), fill=c)
                    points.extend((x, y))
                else:
                    d.rectangle((x - 39, y, x + 39, base), fill=c)
                label(x, y - 28, str(v), 26)
            if i:
                d.line(points, fill=c, width=6)
        label(700, base + 105, "Figure " + str(i + 1) + ". " + title, 34)
    return img


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", required=True, type=Path, help="Local TrueType font")
    args = parser.parse_args()
    img = sample(args.font)
    engine = MinerU4(Path(os.environ["OMNIOCR_MINERU4_DIR"]), Path(os.environ["OMNIOCR_MINERU4_PYTHON"]))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.png"
        img.save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        res = engine.recognize(PageInput(path, *img.size, 200, 0, digest, "eng"), 120)
    charts = {i: r for i, r in enumerate(res.visual_regions) if r.is_chart}
    exact = 0
    for i, title in enumerate(TITLES):
        y = 450 + 810 * i
        hits = [key for key, r in charts.items() if r.box[0] < 700 < r.box[2] and r.box[1] < y < r.box[3]]
        if len(hits) == 1 and any(
            r.kind == "caption" and r.parent == hits[0] and r.text == f"Figure {i + 1}. {title}"
            for r in res.visual_regions
        ):
            exact += 1
    print(
        json.dumps(
            dict(
                scope="synthetic_regions_and_captions",
                engine=engine.version(),
                image_sha256=digest,
                expected=len(TITLES),
                detected=len(charts),
                linked_exact_at_center=exact,
            ),
            indent=2,
        )
    )
    if not exact == len(TITLES) == len(charts):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
