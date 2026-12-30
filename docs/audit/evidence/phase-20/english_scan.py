import hashlib
import io
import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.domain.transcript import transcript_atoms
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

reference = ["Purchase Order", "Order number 47291", "Invoice total 235.70"]
im = Image.new("RGB", (1200, 420), "white")
draw = ImageDraw.Draw(im)
font = ImageFont.truetype("DejaVuSans.ttf", 46)
for i, line in enumerate(reference):
    draw.text((65, 45 + 100 * i), line, fill="black", font=font)
source = io.BytesIO()
im.save(source, format="PNG", dpi=(200, 200))
with tempfile.TemporaryDirectory() as tmp:
    ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("scan-check").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "local-operator", {"operator"}))
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        ticket = sdk.submit(source.getvalue(), filename="purchase.png", options={"languages": "eng", "engines": ["E09"], "native_text": "off"})
        ctx.runner().run_until_idle(max_steps=100)
        data = sdk.result(ticket["job_id"])
        page, = data["document"]["pages"]
        lines = [a["text"] for a in transcript_atoms(page["atoms"]) if a["kind"] == "line"]
        report = {"scope": "isolated CPU Tesseract, synthetic 200 DPI PNG", "source_sha256": hashlib.sha256(source.getvalue()).hexdigest(), "reference": reference, "recognized": lines, "language": data["verification"]["drift"]["features"]["language"]}
        print(json.dumps(report, indent=2))
        assert lines == reference and report["language"] == "eng"
    ctx.db.dispose()
