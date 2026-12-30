"""Compare E09 first passes and repairs on generated test fixtures across platforms."""

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path

from fastapi.testclient import TestClient

from evaluate_deskew import sample
from evaluate_line_repairs import cohort
from evaluate_seal_contrast import cases
from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate, ruled_table
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client


def inputs() -> Iterator[tuple[str, bytes, dict[str, object]]]:
    yield "prefix.pdf", generate(60443).pdf, dict(auto_template=True, languages="chi_sim", dpi=250)
    yield (
        "skew.jpeg",
        sample(generate(674025).pdf, "jpeg", 8.0),
        dict(deskew=True, dpi="auto", auto_template=True, languages="auto"),
    )
    for group, stream, names in [
        ("seal", cases("holdout"), {"0-clear", "2-tilted"}),
        ("line", cohort("holdout"), {"1-clear", "4-clear"}),
    ]:
        for name, data, _ in stream:
            if name in names:
                yield (
                    f"{group}-{name}.png",
                    data,
                    dict(
                        languages="auto",
                        scan_recovery=True,
                        dpi=250,
                        schema={"template": "purchase_contract"},
                    ),
                )
    yield "grid.pdf", ruled_table(5).pdf, dict(engines=["E09"])


def main() -> None:
    print(TesseractCliProvider().version())
    with tempfile.TemporaryDirectory() as folder:
        ctx = build_context(Path(folder) / "var", profile="cpu")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("cpu-fixtures").api_key)
        op = ids.create_principal(admin, "cpu-operator", {"operator", "reviewer"})
        key = ids.create_api_key(admin, op)
        with TestClient(create_app(ctx)) as http:
            client = Client(str(http.base_url), key, http=http)
            for filename, data, opts in inputs():
                jid = client.submit(data, filename=filename, options={"native_text": "off", **opts})["job_id"]
                ctx.runner().run_until_idle()
                result = client.result(jid)
                fields = {
                    f["name"]: [f["raw"], f["normalized"], f["disposition"], f["reasons"]]
                    for f in result["fields"]
                    if f["name"] in {"amount", "party_a", "party_b"}
                }
                lines = [
                    (c["text"], c.get("repair_accepted", False))
                    for c in result["document"]["candidates"]
                    if c["granularity"] == "line"
                ]
                print(json.dumps({"fixture": filename, "fields": fields, "lines": lines}, ensure_ascii=False))
        ctx.db.dispose()


if __name__ == "__main__":
    main()
