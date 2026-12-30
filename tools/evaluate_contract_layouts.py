"""Evaluate six contract fields through the CPU SDK on synthetic Chinese forms."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import tempfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cv2
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import select

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.cv import fixtures as fx
from omniocr.data_factory.dataset import _render_page
from omniocr.data_factory.synth import draw_text
from omniocr.extraction.providers import RulesProvider
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client
from omniocr.storage.models import ReviewItem

OPTIONS = {
    "schema": {"template": "purchase_contract"},
    "languages": "auto",
    "engines": ["E09"],
    "native_text": "off",
    "dpi": 250,
}


def forms() -> dict[str, list[str]]:
    return {
        "plain": ["甲方：测试采购有限公司", "乙方：示例销售有限公司", "签字人：李娜"],
        "qualified": ["甲方（采购方）：测试采购有限公司", "乙方（供应商）：示例销售有限公司", "签字人：李娜"],
        "reverse": [
            "供货方（乙方）：示例销售有限公司",
            "买方（甲方）：测试采购有限公司",
            "签字人（甲方）：李娜",
        ],
        "inline": ["甲方：测试采购有限公司    乙方：示例销售有限公司", "签字人：李娜    电话：12345678"],
        "contacts": [
            "甲方联系人：王丽",
            "乙方地址：测试路十号",
            "甲方：测试采购有限公司",
            "乙方：示例销售有限公司",
            "签字人电话：12345678",
            "签字人：李娜",
        ],
        "absent": ["甲方联系人：王丽", "乙方地址：测试路十号", "签字人电话：12345678"],
        "blank": ["甲方：", "联系人：王丽", "乙方：", "联系地址：测试路", "签字人：", "盖章："],
        "clauses": ["甲方应在收到货物后付款", "乙方负责送货", "签字人须持有效证件"],
    }


def contract(lines: list[str], code: str, *, amount: str = "18,600.00") -> bytes:
    out = io.BytesIO()
    c = Canvas(out, pagesize=A4, invariant=1)
    for i, line in enumerate(
        ["采购合同", "合同编号：" + code, "合同总金额：¥" + amount, "签订日期：2025年10月16日", *lines]
    ):
        draw_text(c, 54, 765 - i * 47, line, 15)
    c.showPage()
    c.save()
    return out.getvalue()


def confirmation(index: int) -> tuple[list[str], dict[str, str | None]]:
    if index == 0:
        return ["乙方（供方）：新星贸易有限公司", "甲方（需方）：东方科技有限公司", "甲方签字人：张明"], dict(
            party_a="东方科技有限公司", party_b="新星贸易有限公司", signer="张明"
        )
    if index == 1:
        return [
            "甲方地址：建设路",
            "乙方联系电话：12345678",
            "乙方：长江机械有限公司",
            "甲方：阳光科技有限公司",
            "签字人：王华",
        ], dict(party_a="阳光科技有限公司", party_b="长江机械有限公司", signer="王华")
    return ["甲方代表：李丽", "乙方联系人：刘明", "签字人地址：中山路"], dict(
        party_a=None, party_b=None, signer=None
    )


def scans(recovery: bool) -> Iterator[tuple[str, bytes, dict[str, str | None]]]:
    if recovery:
        for i in range(3):
            lines, truth = confirmation(i)
            code = f"SC-2031-0{931 + i}"
            truth.update(contract_no=code, amount="18600.00", sign_date="2025-10-16")
            image = _render_page(contract(lines, code), 250)[:, :, ::-1].copy()
            for mode in ("clean", "motion", "stamp", "tilt"):
                if mode == "motion":
                    arr = fx.motion_blur(image, 17)
                elif mode == "stamp":
                    arr = fx.stamp(image, center=(0.28, 0.36))
                elif mode == "tilt":
                    arr = fx.rotate_bound(image, (-3.5, 4.5, 2.8)[i])[0]
                else:
                    arr = image
                ok, png = cv2.imencode(".png", arr)
                assert ok
                yield f"{i}-{mode}", png.tobytes(), truth
        return
    for i, (name, lines) in enumerate(forms().items()):
        code = f"HT-2025-{i + 21:04d}"
        expected: dict[str, str | None] = {
            "party_a": "测试采购有限公司",
            "party_b": "示例销售有限公司",
            "signer": "李娜",
        }
        if name in {"blank", "absent", "clauses"}:
            expected = dict.fromkeys(expected, None)
        expected.update(contract_no=code, amount="18600.00", sign_date="2025-10-16")
        data = contract(lines, code)
        yield name, data, expected


def run(
    root: Path,
    mode: str,
    *,
    version: str | None = None,
    repair: str | None = None,
    review_names: bool = False,
    inputs: Iterator[tuple[str, bytes, dict[str, str | None]]] | None = None,
) -> dict[str, Any]:
    recovery = mode != "development"
    options = OPTIONS | ({"scan_recovery": mode == "on"} if recovery else {})
    if repair:
        options["repair"] = repair
    if version:
        options["scan_recovery_version"] = version
    ctx = build_context(root, profile="cpu", dsn=f"sqlite:///{root}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("layout").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "pair", {"operator"}))
    reviewer = (
        ids.create_api_key(admin, ids.create_principal(admin, "compare", {"reviewer"}))
        if review_names
        else None
    )
    rows = []
    probes = {}
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        for i, (name, data, expected) in enumerate(inputs if inputs is not None else scans(recovery)):
            jid = sdk.submit(
                data,
                filename="contract.png" if recovery else "contract.pdf",
                options=options,
                batch_key=f"synthetic-layout-contract-{i}",
            )["job_id"]
            ctx.runner().run_until_idle()
            result = sdk.result(jid)
            if inputs is not None:
                scan = result["document"]["pages"][0].get("deskew") or {}
                probes[name] = dict(
                    angle=scan.get("angle_ccw"),
                    recovery=scan.get("recovery"),
                    source=scan.get("original_sha256"),
                    ocr=scan.get("ocr_sha256"),
                )
            fields = {f["name"]: f for f in result["fields"]}
            for path, want in expected.items():
                f = fields[path]
                evidence = sdk.field_evidence(result["document_id"], path)["evidence"]
                pages = sorted({e["page_number"] for e in evidence if e["verified"]})
                located = any(
                    e.get("polygon")
                    and e.get("text_span")
                    and e["page_index"] == 0
                    and result["document"]["text"][slice(*e["text_span"])] == f["raw"]
                    for e in f["evidence"]
                )
                ok = (
                    (located if want else not f["evidence"] and f["raw"] is None)
                    and f["normalized"] == want
                    and pages == ([1] if want else [])
                    and "FIELD_CONFLICT" not in f["reasons"]
                )
                verdict = (
                    ("exact" if want else "abstain")
                    if ok
                    else "miss"
                    if f["normalized"] is None
                    else "wrong_or_conflict"
                )
                suggestion: dict[str, Any] = {}
                if reviewer and "LOW_SCORE_NAME" in f["reasons"]:
                    with ctx.db.tenant_session(admin) as session:
                        rid = session.execute(
                            select(ReviewItem.id).where(
                                ReviewItem.job_id == jid, ReviewItem.target == "field:" + path
                            )
                        ).scalar_one()
                    response = http.post(
                        f"/api/v1/documents/{result['document_id']}/evidence/query",
                        headers={"Authorization": f"Bearer {reviewer}"},
                        json={"review_item_id": rid, "query": {"fields": [path]}},
                    )
                    response.raise_for_status()
                    alternatives = [
                        hit["name_reread"] for hit in response.json()["hits"] if hit.get("name_reread")
                    ]
                    if alternatives:
                        [candidate] = alternatives
                        assert (
                            candidate["original"] == f["raw"]
                            and candidate["polygon"]
                            and f["disposition"] == "needs_review"
                        )
                        suggestion = {
                            "draft": candidate["value"],
                            "draft_matches": candidate["value"] == want,
                        }
                rows.append(
                    dict(
                        case=name,
                        sha256=hashlib.sha256(data).hexdigest(),
                        field=path,
                        expected=want,
                        observed=f["normalized"],
                        label=(f["provenance"] or {}).get("label"),
                        verified_pages=pages,
                        located=located,
                        reasons=f["reasons"],
                        verdict=verdict,
                        **suggestion,
                        **(
                            {
                                "disposition": f["disposition"],
                                "name_review": any(
                                    r["target"] == f"field:{path}"
                                    and bool(
                                        {"COMPOUND_SCAN_NAME", "LOW_SCORE_NAME"}.intersection(r["reasons"])
                                    )
                                    for r in result["verification"]["reviews"]
                                ),
                            }
                            if inputs is not None
                            else {}
                        ),
                    )
                )
                if not ok:
                    print(name, path, repr(f["normalized"]), f["reasons"], flush=True)
    ctx.db.dispose()
    return dict(
        group="synthetic_confirmation" if recovery else "synthetic_development",
        options=options,
        engine=ctx.providers["E09"].version(),
        rules=RulesProvider.version,
        counts=dict(Counter(r["verdict"] for r in rows)),
        rows=rows,
        **({"probes": probes} if inputs is not None else {}),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--mode", choices=["development", "off", "on"], default="development")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        report = run(Path(tmp), args.mode)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(report["counts"])
