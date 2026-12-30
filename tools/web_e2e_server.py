"""Loopback server for the Playwright workbench E2E (FR-23/FR-34): mock or CPU, synthetic data only.

Binds 127.0.0.1 on an ephemeral port (no fixed port, no external network), seeds one tenant with a
submitter (operator), a separate reviewer and an admin, registers fixture ground truth for synthetic
PDFs and writes `{base, keys, files}` to --state so the browser tests can sign in. Keys are minted for
this throwaway --var directory only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--var", required=True, type=Path)
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--ppocr-models", type=Path)
    args = ap.parse_args(argv)
    import cv2
    import numpy as np
    import uvicorn

    from omniocr.api.app import create_app
    from omniocr.app_context import build_context
    from omniocr.data_factory.invoice import generate_invoice
    from omniocr.data_factory.receipt import purchase_receipt
    from omniocr.data_factory.synth import (
        conflicting_cny_contract,
        generate,
        ruled_table,
        small_amount_contract,
        written_cny_contract,
    )
    from omniocr.identity.service import IdentityService

    if args.var.exists() and any(args.var.iterdir()):
        print(json.dumps({"error": "VAR_NOT_EMPTY"}), flush=True)
        return 2
    # A later front-end build may remove hashed chunks while a test is still navigating.
    # Serve one fixed bundle for the lifetime of this isolated test workspace.
    dist_source = Path(os.environ.get("OMNIOCR_WEB_DIST", REPO / "web" / "dist"))
    bundle = args.var / "test-web"
    shutil.copytree(dist_source, bundle)
    os.environ["OMNIOCR_WEB_DIST"] = str(bundle)

    ctx = build_context(
        args.var,
        profile="cpu" if args.cpu else "mock",
        ppocr_models=args.ppocr_models,
        dsn=f"sqlite:///{args.var}/omniocr.db",
    )
    ids = IdentityService(ctx.db)
    boot = ids.bootstrap("e2e")
    admin = ids.authenticate(boot.api_key)
    keys = {
        "admin": boot.api_key,
        "operator": ids.create_api_key(admin, ids.create_principal(admin, "e2e-operator", {"operator"})),
        "reviewer": ids.create_api_key(admin, ids.create_principal(admin, "e2e-reviewer", {"reviewer"})),
        "viewer": ids.create_api_key(admin, ids.create_principal(admin, "e2e-viewer", {"viewer"})),
    }
    files = {}
    upload = args.var / "uploads"
    upload.mkdir()
    figure = np.full((220, 320, 3), 200, np.uint8)
    cv2.rectangle(figure, (30, 30), (290, 190), (70, 90, 110), -1)
    ok, image = cv2.imencode(".jpg", figure)
    assert ok
    docs = {
        "hybrid": generate(5, figure_jpeg=image.tobytes()),
        "hybrid_multi": generate(15, figure_jpeg=image.tobytes()),
        "contract": generate(2024, pages=2, injection=True),
        "contract_gap": generate(808, pages=2),
        "contract_conflict": generate(208, pages=4, annex_amount="18,600.00"),
        "contract_long": generate(77, pages=6),
        "table": ruled_table(5),
        "invoice_gap": generate_invoice(915, rows=5),
        "invoice": generate_invoice(2024, rows=2, contradiction=True),
        "invoice_ref": generate_invoice(21400, rows=1, reference_line="原发票号码：87654321"),
    }
    if args.cpu:
        keys["second"] = ids.create_api_key(admin, ids.create_principal(admin, "e2e-second", {"reviewer"}))
        from contextlib import closing
        from io import BytesIO

        import pypdfium2 as pdfium
        from reportlab.pdfgen.canvas import Canvas

        from omniocr.data_factory.synth import SynthDoc, _register_font, draw_text

        _register_font()
        fragment = BytesIO()
        sheet = Canvas(fragment, pagesize=(595, 520), invariant=1)
        for i, line in enumerate(
            ("合成测试样本", "甲方：明川测试中心", "乙方：示例设备有限公司", "合同金额：18560.00元")
        ):
            draw_text(sheet, 68, 450 - i * 60, line, 18)
        sheet.showPage()
        sheet.save()

        stream = BytesIO()
        with closing(pdfium.PdfDocument.new()) as combined:
            for source in (purchase_receipt(), small_amount_contract()):
                with closing(pdfium.PdfDocument(source.pdf)) as pdf:
                    combined.import_pages(pdf)
            combined.save(stream)
        docs = {
            "unclassified": SynthDoc(fragment.getvalue(), {}),
            "table": ruled_table(84),
            "mixed_records": SynthDoc(stream.getvalue(), {}),
            "small_amount": small_amount_contract(),
            "prefix_amount": generate(60443),
            "invoice": generate_invoice(402, rows=2),
            "continued_invoice": generate_invoice(710778, rows=37),
            "receipt": purchase_receipt(conflict=True),
            "receipt_en": purchase_receipt(762, english=True),
            "cny_conflict": conflicting_cny_contract(),
            "cny_glyph": written_cny_contract("12345.87", "壹万贰仟叁佰肆拾伍元陆角柒分"),
            "采购合同-华东": small_amount_contract("145,080.32"),
            "采购合同-西南": small_amount_contract("123,456.78"),
            "采购合同-华北": small_amount_contract("375,516.93"),
        }
        if args.ppocr_models:
            from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
            from omniocr.engines.ppv5 import MobileCPU
            from omniocr.engines.tesseract import TesseractCliProvider

            # Loopback fixture only. Fail the first page of this exact synthetic
            # PDF, leaving the real alternate and all other pages untouched.
            outage = generate_invoice(712027, rows=23)
            docs["local_outage"] = outage
            docs["local_grid"] = generate_invoice(712031, rows=13)

            class OutageMobile(MobileCPU):
                def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
                    if page.source_sha256 == outage.sha256 and page.page_index == 0:
                        raise EngineError(EngineErrorCode.UNAVAILABLE)
                    return super().recognize(page, timeout_s)

            empty_doc = generate_invoice(712041, rows=9)
            docs["local_empty"] = empty_doc

            class EmptyTesseract(TesseractCliProvider):
                def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
                    if page.source_sha256 == empty_doc.sha256 and page.roi is None:
                        return EngineResult(
                            "E09",
                            self.version() or "fixture",
                            [],
                            b"",
                            "text/plain",
                            "mock",
                            lineage="tesseract",
                            input_variant=page.input_variant,
                        )
                    return super().recognize(page, timeout_s)

            ctx.providers["E09"] = EmptyTesseract()
            ctx.providers["E10"] = OutageMobile(args.ppocr_models)
    else:
        from collections import Counter
        from datetime import timedelta

        from sqlalchemy import select

        from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
        from omniocr.engines.fixture import SyntheticFixtureProvider
        from omniocr.pipeline.queue import now
        from omniocr.storage.models import Document, Job, WorkItem

        takeover_doc = generate(48845, pages=5)
        docs["takeover_contract"] = takeover_doc
        calls: Counter[int] = Counter()
        retry_doc = generate(48703, pages=3)
        docs["retry_contract"] = retry_doc

        class TransientFixture(SyntheticFixtureProvider):
            failed_once = False

            def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
                if page.source_sha256 == takeover_doc.sha256 and page.page_index in (1, 3, 4):
                    calls[page.page_index] += 1
                    if calls[page.page_index] == 1:
                        raise EngineError(EngineErrorCode.UNAVAILABLE, "synthetic outage")
                    if page.page_index == 3 and calls[3] == 2:
                        # Expire only the synthetic retry in this disposable mock DB.
                        # The normal watchdog and API workers handle recovery.
                        with ctx.db.tenant_session(admin) as session:
                            lost = session.scalars(
                                select(WorkItem)
                                .join(Job, Job.id == WorkItem.job_id)
                                .join(Document, Document.id == Job.document_id)
                                .where(
                                    Document.sha256 == takeover_doc.sha256,
                                    WorkItem.node_id.like("recognize#%"),
                                    WorkItem.attempt == 1,
                                    WorkItem.status == "running",
                                )
                            ).one()
                            lost.lease_expires_at = now() - timedelta(seconds=1)
                        raise RuntimeError("synthetic worker interruption")
                if page.source_sha256 == retry_doc.sha256 and page.page_index == 1 and not self.failed_once:
                    self.failed_once = True
                    raise EngineError(EngineErrorCode.UNAVAILABLE, "synthetic transient")
                return super().recognize(page, timeout_s)

        ctx.providers["FIXTURE"] = TransientFixture(ctx.fixture_dir)
    for name, doc in docs.items():
        fixture = doc.ground_truth
        if name in {"hybrid", "hybrid_multi"}:
            # Give only the synthetic OCR fixture a conflicting total. The PDF stays intact.
            fixture = json.loads(json.dumps(fixture))
            line = next(row for row in fixture["pages"][0]["lines"] if row["text"].startswith("金额："))
            line["text"] = "金额：¥18,600.00"
            if name == "hybrid_multi":
                for row in fixture["pages"][0]["lines"]:
                    if row["text"].startswith("合同编号："):
                        row["text"] = "合同编号：HT-2025-9999"
                    if row["text"].startswith("签订日期："):
                        row["text"] = "签订日期：2023-09-17"
        if name == "invoice_gap":
            fixture = json.loads(json.dumps(fixture))
            fixture["pages"][0]["lines"].pop(13)
        if name == "contract_gap":
            # Two nonadjacent omissions give the inbox two distinct areas to navigate.
            # With one omission, the same line can form either one or several gaps by font.
            # Leave the original PDF and truth intact.
            fixture = json.loads(json.dumps(fixture))
            fixture["pages"][1]["lines"].pop(4)
            fixture["pages"][1]["lines"].pop(1)
        if not args.cpu:
            (ctx.fixture_dir / f"{doc.sha256}.json").write_text(
                json.dumps(fixture, ensure_ascii=False), encoding="utf-8"
            )
        path = upload / f"{name}.pdf"
        path.write_bytes(doc.pdf)
        files[name] = str(path)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    args.state.write_text(
        json.dumps(
            {
                "base": base,
                "keys": keys,
                "files": files,
                "truth": {name: doc.ground_truth.get("fields", {}) for name, doc in docs.items()},
            }
        ),
        encoding="utf-8",
    )
    print(json.dumps({"listening": base}), flush=True)
    config = uvicorn.Config(
        create_app(ctx, start_workers=True), fd=sock.fileno(), log_level="warning", access_log=False
    )
    uvicorn.Server(config).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
