"""Check table evidence on three generated PDFs using two installed local OCR engines."""

import argparse
import hashlib
import io
import json
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import _register_font, draw_text
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

SAMPLES = {
    "supplies": [
        ["项目", "数量", "单位", "金额（元）"],
        ["钢板", "120", "千克", "500.00"],
        ["钢管", "120", "米", "500.00"],
        ["铝板", "120", "吨", "500.00"],
    ],
    "inventory": [
        ["Item", "Qty", "Unit", "Price (USD)"],
        ["Copper", "110", "kg", "100.00"],
        ["Cobalt", "110", "mg", "100.00"],
        ["Nickel", "110", "g", "100.00"],
    ],
    "chemistry": [
        ["项目", "结果", "单位", "参考值"],
        ["葡萄糖", "15.2", "mmol/L", "12.0"],
        ["总蛋白", "15.2", "g/L", "12.0"],
        ["尿酸", "15.2", "μmol/L", "12.0"],
    ],
}
X, Y, W, H = 68, 715, 111, 44
DPI = 200


def pdf(labels: list[list[str]]) -> bytes:
    _register_font()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    draw_text(c, X, Y + 31, "明细表 Line items", 14)
    c.setLineWidth(1.2)
    for i in range(len(labels) + 1):
        c.line(X, Y - i * H, X + 4 * W, Y - i * H)
    for i in range(5):
        c.line(X + i * W, Y, X + i * W, Y - len(labels) * H)
    for i, row in enumerate(labels):
        for j, val in enumerate(row):
            draw_text(c, X + 9 + j * W, Y - i * H - 26, val, 13)
    c.showPage()
    c.save()
    return buf.getvalue()


def score(page: dict[str, Any], labels: list[list[str]]) -> dict[str, int]:
    """Count each unique expected coordinate once, including missing cells in the denominator."""
    cells = [a for a in page["atoms"] if a["kind"] == "cell" and not a["attributes"].get("superseded_by")]
    exact = 0
    for i, row in enumerate(labels):
        for j, val in enumerate(row):
            hits = [c for c in cells if c["attributes"].get("row") == i and c["attributes"].get("col") == j]
            if len(hits) != 1 or not hits[0]["polygon"] or hits[0]["attributes"].get("content") != "text":
                continue
            xs, ys = zip(*hits[0]["polygon"], strict=True)
            x, y = (X + (j + 0.5) * W) * DPI / 72, (A4[1] - Y + (i + 0.5) * H) * DPI / 72
            if min(xs) < x < max(xs) and min(ys) < y < max(ys) and hits[0]["text"] == val:
                exact += 1
    return {"expected": sum(map(len, labels)), "located_exact": exact}


def measure(
    first: dict[str, Any], second: dict[str, Any], check: dict[str, Any], name: str, engine: str
) -> dict[str, Any]:
    digest = hashlib.sha256(pdf(SAMPLES[name])).hexdigest()
    pages = []
    for d, expected in zip((first, second), ("E04", engine), strict=True):
        doc = d["document"]
        if doc["source_sha256"] != digest or {c["engine_id"] for c in doc["candidates"]} != {expected}:
            raise ValueError("wrong source or engine")
        [page] = doc["pages"]
        if page["outcome"] != "ok" or page["render_dpi"] != DPI:
            raise ValueError("unexpected render")
        pages.append(page)
    if pages[0]["render_sha256"] != pages[1]["render_sha256"] or check["status"] != "compared":
        raise ValueError("cannot compare the two renderings")
    [row] = check["pages"]
    report = row.get("table_review", {})
    links = 0
    for entry in report.get("context_diffs", []):
        if entry["base"]["text"] != entry["other"]["text"] or not entry["sources"]:
            raise ValueError("missing context")
        for side, page in zip(("base", "other"), pages, strict=True):
            cells = {a["atom_id"]: a for a in page["atoms"] if a["kind"] == "cell"}
            for link in [entry, *entry["sources"]]:
                hit = link[side]
                if hit is None:
                    continue
                cell = cells[hit["atom_id"]]
                if (
                    not cell["polygon"]
                    or cell["text"] != hit["text"]
                    or cell["parent_id"] != hit["table_id"]
                    or any(cell["attributes"][k] != link[k] for k in ("row", "col"))
                ):
                    raise ValueError("wrong cell citation")
                links += 1
    return {
        "sample": name,
        "sha256": digest,
        "status": row["status"],
        "E04": score(pages[0], SAMPLES[name]),
        engine: score(pages[1], SAMPLES[name]),
        "comparison": check.get("table_counts"),
        "verified_links": links,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--second", choices=["E01", "E09"], required=True)
    args = parser.parse_args()
    results = []
    with tempfile.TemporaryDirectory() as folder:
        ctx = build_context(Path(folder) / "var", profile="cpu")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("isolated-samples").api_key)
        key = ids.create_api_key(admin, ids.create_principal(admin, "samples", {"reviewer", "operator"}))
        with TestClient(create_app(ctx), headers={"Authorization": "Bearer " + key}) as http:
            sdk = Client(str(http.base_url), key, http=http)
            for name, labels in SAMPLES.items():
                job = sdk.submit(
                    pdf(labels),
                    filename=name + ".pdf",
                    options={
                        "native_text": "off",
                        "engines": ["E04"],
                        "dpi": DPI,
                        "languages": "chi_sim+eng",
                    },
                )
                ctx.runner().run_until_idle()
                first = sdk.result(job["job_id"])
                alt = sdk.reread_local(job["job_id"], args.second, idempotency_key=name)
                ctx.runner().run_until_idle()
                second = sdk.result(alt["job_id"])
                response = http.get(f"/api/v1/documents/{first['document_id']}/compare?base=1&other=2")
                response.raise_for_status()
                results.append(
                    measure(first, second, response.json()["readings"]["crosscheck"], name, args.second)
                )
        ctx.db.dispose()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
