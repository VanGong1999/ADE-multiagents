"""Rescore a local synthetic receipt directory without contacting any engine."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from omniocr.data_factory.cny_controls import CHECK
from omniocr.engines.base import PageInput
from omniocr.engines.glm import parse_transcription
from omniocr.engines.mineru import parse_pipeline
from omniocr.engines.tesseract import parse_tsv
from omniocr.extraction.cny import financial_amount


@dataclass(frozen=True)
class Case:
    index: int
    style: str
    words: str
    numeric: str
    conflict: bool
    width: int
    height: int
    png: bytes


def generate(index: int) -> Case:
    if not 0 <= index < 72:
        raise ValueError("invalid case index")
    style, case = divmod(index % 36, 12)
    i, conflict = divmod(case, 2)
    words, value, other = CHECK[i]
    numeric = other if conflict else value
    size, face, weight = [(24, "Sans", "Regular"), (36, "Serif", "Regular"), (44, "Sans", "Medium")][style]
    width, height = size * 28, size * 12
    if index >= 36:
        width, height = [(768, 1086), (960, 1358), (1088, 1538)][style]
    image = Image.new("RGB", (width, height), "white")
    font = ImageFont.truetype(f"/usr/share/fonts/opentype/noto/Noto{face}CJK-{weight}.ttc", size, index=2)
    draw = ImageDraw.Draw(image)
    for j, line in enumerate(
        ("采购合同", "合同编号：HT-2026-4815", f"合同金额：{numeric}", "金额大写：" + words)
    ):
        y = size * (1 + j * 2.5) if index < 36 else size * (3 + j * 2)
        draw.text((size * 2, y), line, font=font, fill="#101010")
    if index >= 36:
        for j, line in enumerate(
            (
                "甲方：青禾设备有限公司",
                "乙方：华东仪器有限公司",
                "一、设备交付与验收",
                "签署日期：2026年12月01日",
            )
        ):
            draw.text((size * 2, size * (12 + j * 2)), line, font=font, fill="#101010")
    out = io.BytesIO()
    image.save(out, format="PNG")
    return Case(
        index,
        ["sans24", "serif36", "sans44"][style],
        words,
        numeric,
        bool(conflict),
        width,
        height,
        out.getvalue(),
    )


def labels(lines: list[str]) -> dict[str, str]:
    """Exact ownership only. Repeated labels and prose do not earn field credit."""
    import re

    result = {}
    for key, label in (("contract_no", "合同编号"), ("amount", "合同金额"), ("words", "金额大写")):
        observed = []
        for line in lines:
            clean = "".join(line.split())
            match = re.fullmatch(label + r"[:：](.*)", clean)
            if match:
                observed.append(match[1])
        if len(observed) == 1 and observed[0]:
            result[key] = observed[0]
    return result


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def score(root: Path) -> dict[str, Any]:
    results = []
    for i in range(36, 72):
        case = generate(i)
        expected = {"contract_no": "HT-2026-4815", "amount": case.numeric, "words": case.words}
        row: dict[str, Any] = {
            "index": i,
            "group": case.style,
            "expected": "mismatch" if case.conflict else "match",
            "source": sha(case.png),
        }
        readings = {}
        for e in ("E01", "E02", "E09"):
            folder = root / e
            raw = (folder / f"response-{i}.json").read_bytes()
            if e != "E09":
                events = [json.loads(line) for line in (folder / "usage.jsonl").read_text().splitlines()]
                if (
                    sum(
                        r["state"] == "ok" and r["input"] == sha(case.png) and r["response"] == sha(raw)
                        for r in events
                    )
                    != 1
                ):
                    raise ValueError("missing or ambiguous response binding")
            pg = PageInput(
                root / f"image-{i}.png", case.width, case.height, None, 0, sha(case.png), "chi_sim"
            )
            if e == "E01":
                obs = parse_pipeline(raw, pg, scope="authorized_live").result.observations
            elif e == "E02":
                obs = parse_transcription(raw, scope="authorized_live").observations
            else:
                obs = parse_tsv(raw.decode())
            values = labels([o.text for o in obs if o.granularity == "line"])
            readings[e] = values
            row[e] = {
                key: ("missing" if key not in values else "exact" if values[key] == value else "wrong")
                for key, value in expected.items()
            }
            row[e]["located_lines"] = sum(1 for o in obs if o.granularity == "line" and o.polygon)
            row[e]["response"] = sha(raw)
            if row[e]["words"] == "exact":
                parsed = financial_amount(values["words"])
                if not parsed or (parsed != case.numeric) != case.conflict:
                    raise ValueError("unexpected amount truth")
        row["dual"] = {
            key: (
                "missing"
                if any(key not in readings[e] for e in ("E01", "E02"))
                else "disagree"
                if readings["E01"][key] != readings["E02"][key]
                else row["E01"][key]
            )
            for key in expected
        }
        results.append(row)
    counts = {
        e: {k: dict(Counter(r[e][k] for r in results)) for k in ("contract_no", "amount", "words")}
        for e in ("E01", "E02", "E09", "dual")
    }
    return dict(
        scope="synthetic paired full page controls, live E01 + E02, offline E09", rows=results, counts=counts
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", required=True, type=Path)
    print(json.dumps(score(parser.parse_args().receipts), indent=2))
