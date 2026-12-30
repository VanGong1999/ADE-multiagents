"""Development-only measurement with known synthetic crop and occlusion boundary."""

import hashlib
import json
import tempfile
from pathlib import Path

import cv2
import numpy as np

from omniocr.data_factory.dataset import _degrade
from omniocr.data_factory.synth import generate
from omniocr.engines.base import PageInput
from omniocr.engines.tesseract import TesseractCliProvider


def digits(value: str) -> str:
    return "".join(c for c in value if c.isdigit())


provider = TesseractCliProvider()
rows = []
with tempfile.TemporaryDirectory() as tmp:
    for seed in range(138, 143):
        png, gt, deg = _degrade(generate(seed), "occlude", seed)
        image = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), 0)
        mask_bottom = int(image.shape[0] * deg["params"]["box_frac"][3]) + 1
        line = next(row for row in gt["pages"][0]["lines"] if row["text"].startswith("金额："))
        truth = line["text"].split("¥")[1]
        for padding in (0, 8):
            start = mask_bottom - padding
            roi = image[start:457, 130:505].copy()
            roi[:padding] = 255
            path = Path(tmp) / "line.png"
            cv2.imwrite(str(path), roi)
            inp = PageInput(
                path,
                roi.shape[1],
                roi.shape[0],
                150,
                0,
                hashlib.sha256(png).hexdigest(),
                "chi_sim",
                layout="line",
            )
            result = provider.recognize(inp, timeout_s=10)
            text = "".join(o.text for o in result.observations if o.granularity == "line")
            rows.append(
                dict(
                    seed=seed,
                    padding=padding,
                    digits_match=digits(text) == digits(truth),
                    label_match="金额" in "".join(text.split()),
                )
            )
print(
    json.dumps(
        dict(scope="synthetic development only, known boundary and strip, no production use", rows=rows),
        indent=2,
    )
)
