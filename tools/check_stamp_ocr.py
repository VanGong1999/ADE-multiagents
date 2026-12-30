"""Run a local MinerU smoke test with four invented stamp labels and known positions."""

import argparse
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from omniocr.engines.base import PageInput
from omniocr.engines.mineru4 import MinerU4

TITLES = ["数字识别测试样本", "文字提取测试专用", "文档解析模拟样张", "图像核对演示样章"]


def sample(font_path: Path) -> Image.Image:
    img = Image.new("RGB", (1500, 1550), "white")
    d = ImageDraw.Draw(img)

    def font(n: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(str(font_path), n)

    d.text((750, 135), "模拟文件  ·  样张无效", fill="black", font=font(58), anchor="mm")
    for k, title in enumerate(TITLES):
        x, y = 420 + k % 2 * 660, 520 + k // 2 * 660
        red = (215, 30, 40)
        d.ellipse((x - 250, y - 250, x + 250, y + 250), outline=red, width=10)
        d.text((x, y + 126), "测试专用", fill=red, font=font(47), anchor="mm")
        d.text((x, y - 2), "★", fill=red, font=font(142), anchor="mm")
        for j, c in enumerate(title):
            a = (j - (len(title) - 1) / 2) * 29
            glyph = Image.new("RGBA", (96, 96))
            ImageDraw.Draw(glyph).text((48, 48), c, fill=red, font=font(61), anchor="mm")
            glyph = glyph.rotate(-a, resample=Image.Resampling.BICUBIC)
            img.paste(
                glyph,
                (
                    round(x + 192 * math.sin(math.radians(a)) - 48),
                    round(y - 192 * math.cos(math.radians(a)) - 48),
                ),
                glyph,
            )
    return img


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", required=True, type=Path, help="Local Chinese TrueType font")
    args = parser.parse_args()
    img = sample(args.font)
    engine = MinerU4(Path(os.environ["OMNIOCR_MINERU4_DIR"]), Path(os.environ["OMNIOCR_MINERU4_PYTHON"]))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sample.png"
        img.save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        res = engine.recognize(PageInput(path, *img.size, 200, 0, digest, "chi_sim+eng"), 120)
    stamps = [region for region in res.visual_regions if region.kind == "stamp"]
    exact = 0
    for k, title in enumerate(TITLES):
        x, y = 420 + k % 2 * 660, 520 + k // 2 * 660
        hits = [s for s in stamps if s.box[0] < x < s.box[2] and s.box[1] < y < s.box[3]]
        if len(hits) == 1 and hits[0].seal_ocr == title + "\n测试专用":
            exact += 1
    print(
        json.dumps(
            dict(
                scope="synthetic_clean",
                engine=engine.version(),
                image_sha256=digest,
                expected=len(TITLES),
                detected=len(stamps),
                exact_at_center=exact,
            ),
            indent=2,
        )
    )
    if not exact == len(TITLES) == len(stamps):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
