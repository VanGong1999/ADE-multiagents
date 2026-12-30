"""Offline synthetic OCR study. Score first readings and optional reviewer suggestions separately."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import select

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.cny_controls import CHECK
from omniocr.data_factory.synth import written_cny_contract
from omniocr.engines.cny_glyphs import VERSION, fingerprint
from omniocr.identity.service import IdentityService
from omniocr.storage.models import ReviewItem

# (printed words, independently entered amount, deliberately conflicting digits)
DEVELOPMENT = [
    ("壹万贰仟叁佰肆拾伍元陆角柒分", "12345.67", "12345.87"),
    ("壹万元整", "10000.00", "90000.00"),
    ("伍仟元整", "5000.00", "6000.00"),
    ("伍万元整", "50000.00", "90000.00"),
    ("贰万元整", "20000.00", "60000.00"),
]


def raster(words: str, digits: str, fmt: str) -> bytes:
    image = Image.new("L", (1600, 700), 255)
    draw = ImageDraw.Draw(image)
    face = "Sans" if fmt == "PNG" else "Serif"
    font = ImageFont.truetype(f"/usr/share/fonts/opentype/noto/Noto{face}CJK-Regular.ttc", 42, index=2)
    for i, line in enumerate(
        ("采购合同", "合同编号：HT-2026-4815", "合同金额：" + digits, "金额大写：" + words)
    ):
        draw.text((99, 90 + i * 122), line, font=font, fill=12)
    out = io.BytesIO()
    image.save(out, format=fmt, quality=83, dpi=(200, 200))
    return out.getvalue()


def grade(r: dict[str, Any], value: str, expected: str, observed: str | None, digits: str, words: str) -> str:
    if not r.get("computed"):
        return "missing"
    located = r.get("polygon") or r.get("citation", {}).get("polygon")
    if (
        located
        and r["computed"] == value
        and r["status"] == expected
        and observed == digits
        and "".join(r["raw"].split()) == words
    ):
        return "correct"
    return "wrong"


def run(series: str) -> dict[str, Any]:
    development = series == "development"
    cases = DEVELOPMENT if development else CHECK
    formats = ["PDF14", "PDF18"] if development else ["PDF16", "PNG", "JPEG"]
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("local-evaluation").api_key)

        def headers(role: str) -> dict[str, str]:
            key = ids.create_api_key(admin, ids.create_principal(admin, "local-" + role, {role}))
            return {"Authorization": "Bearer " + key}

        operator = headers("operator")
        reviewer = headers("reviewer")
        scope = ids.authenticate(operator["Authorization"].split()[1])
        with TestClient(create_app(ctx)) as api:
            for fmt in formats:
                for i, (words, value, other) in enumerate(cases):
                    for conflicting, digits in enumerate((value, other)):
                        name = f"case-{len(rows)}"
                        if fmt.startswith("PDF"):
                            data = written_cny_contract(digits, words, size=int(fmt[3:])).pdf
                            filename = name + ".pdf"
                        else:
                            data = raster(words, digits, fmt)
                            filename = name + "." + fmt.lower()
                        job = ctx.intake.submit(
                            scope,
                            filename,
                            io.BytesIO(data),
                            name,
                            {
                                "engines": ["E09"],
                                "dpi": 200,
                                "schema": {"template": "purchase_contract"},
                                "languages": "auto",
                                "native_text": "off",
                            },
                        )
                        ctx.runner().run_until_idle()
                        result = api.get(f"/api/v1/jobs/{job.job_id}/result", headers=operator)
                        result.raise_for_status()
                        f = next(f for f in result.json()["fields"] if f["name"] == "amount")
                        check = f.get("cny_check") or {}
                        expected = "mismatch" if conflicting else "match"
                        visual = {}
                        if check:
                            with ctx.db.tenant_session(scope) as s:
                                item = s.scalar(
                                    select(ReviewItem.id).where(
                                        ReviewItem.job_id == job.job_id, ReviewItem.target == "field:amount"
                                    )
                                )
                            if item:
                                receipt = api.post(
                                    f"/api/v1/documents/{job.document_id}/evidence/query",
                                    headers=reviewer,
                                    json={"query": {"fields": ["amount"]}, "review_item_id": item},
                                )
                                receipt.raise_for_status()
                                visual = receipt.json().get("cny_check", {}).get("visual", {})

                        rows.append(
                            dict(
                                format=fmt,
                                case=i,
                                expected=expected,
                                first=grade(check, value, expected, f.get("raw"), digits, words),
                                advisory=grade(visual, value, expected, f.get("raw"), digits, words),
                                status=check.get("status", "unpaired"),
                                held=f["normalized"] is None,
                                disposition=f["disposition"],
                                has_words=bool(check),
                            )
                        )
        version = ctx.providers["E09"].version()
        ctx.db.dispose()
    return dict(
        series=series,
        scope="synthetic, E09, 200 DPI, native text off, local OCR",
        version=version,
        decoder=VERSION,
        bank=fingerprint(),
        rows=rows,
        counts={k: dict(Counter(r[k] for r in rows)) for k in ("first", "advisory", "status", "disposition")},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("series", choices=["development", "confirmation"])
    print(json.dumps(run(parser.parse_args().series), indent=2))
