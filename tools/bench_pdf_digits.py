"""Offline small-digit comparison under an identical two-megapixel PDF budget."""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from reportlab.pdfgen import canvas

from omniocr.intake.sandbox import run_worker


def score(root: Path, font: int) -> dict[str, dict[str, int]]:
    binary = shutil.which("tesseract")
    if not binary:
        raise RuntimeError("Install Tesseract with English data to run this comparison.")
    pdf = root / f"amounts-{font}.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(400, 600), invariant=1)
    rng = random.Random(178)
    tokens = [str(rng.randrange(10000000, 100000000)) for i in range(50)]
    c.setFont("Helvetica", font)
    for i, token in enumerate(tokens):
        c.drawString(65 + (i % 2) * 155, 550 - (i // 2) * 20, token)
    c.showPage()
    c.save()
    result = {}
    # The old 15% steps from 300 DPI for this page were 255, 216, 183.
    for key, dpi in [("previous", 183), ("current", 300)]:
        out = pdf.with_suffix("." + key + ".png")
        m = run_worker(["render", str(pdf), "application/pdf", "0", str(dpi), "2000000", str(out)])
        txt = subprocess.run(
            [
                binary,
                "stdin",
                "stdout",
                "-l",
                "eng",
                "--psm",
                "6",
                "--dpi",
                str(m["dpi"]),
                "-c",
                "tessedit_char_whitelist=0123456789",
            ],
            capture_output=True,
            timeout=30,
            check=True,
            input=out.read_bytes(),
        ).stdout.decode("utf-8")
        lines = ["".join(re.findall("[0-9]", t)) for t in txt.splitlines() if t.strip()]
        matched = sum(
            i // 2 < len(lines) and lines[i // 2][(i % 2) * 8 : (i % 2) * 8 + 8] == v
            for i, v in enumerate(tokens)
        )
        result[key] = dict(
            dpi=m["dpi"],
            pixels=m["width_px"] * m["height_px"],
            rows=len(lines),
            matched=matched,
            total=len(tokens),
        )
    return result


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps({str(f): score(Path(tmp), f) for f in [4, 5, 6, 8]}, indent=2))
