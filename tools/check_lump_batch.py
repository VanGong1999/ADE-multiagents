"""Generate or inspect a four-file, CPU-only contract amount regression batch."""

import argparse
import hashlib
import io
import json
from pathlib import Path

from reportlab.pdfgen.canvas import Canvas

from omniocr.data_factory.synth import _register_font, draw_text

CASES = (
    ("协议", "65200.00", "陆万伍仟", "贰佰元整", "match"),
    ("合同", "23700.00", "贰万叁仟", "柒佰元整", "match"),
    ("协议", "45900.00", "肆万伍仟", "捌佰元整", "mismatch"),
    ("合同", "12000.00", "壹万贰仟", "元整", "match"),
)


def fixture(role: str, digits: str, words: str, end: str) -> bytes:
    _register_font()
    buf = io.BytesIO()
    pdf = Canvas(buf, pagesize=(595, 840), invariant=1)
    for j, line in enumerate(
        [
            "技术服务" + role,
            "本" + role + "费用总额为包干价人民币_" + digits + "元（含税），（大写_" + words,
            end + "）。",
        ]
    ):
        draw_text(pdf, 34, 795 - j * 29, line, 13)
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def sample(case: tuple[str, ...], scan: bool) -> bytes:
    pdf = fixture(*case[:4])
    if not scan:
        return pdf
    from PIL import Image

    from omniocr.data_factory.dataset import _render_page

    buf = io.BytesIO()
    Image.fromarray(_render_page(pdf, 180)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


def inspect_batch(folder: Path, scan: bool, allow_unresolved: bool = False) -> None:
    suffix = "jpg" if scan else "pdf"
    expected = {
        hashlib.sha256((folder / f"clause{i}.{suffix}").read_bytes()).hexdigest(): case
        for i, case in enumerate(CASES)
    }
    assert len(expected) == len(CASES)
    measured = []
    for path in sorted((folder / "out").glob("job_*/result.json")):
        data = json.loads(path.read_text())
        doc = data["document"]
        role, digits, words, end, status = expected.pop(doc["source_sha256"])
        assert hashlib.sha256(sample((role, digits, words, end), scan)).hexdigest() == doc["source_sha256"]
        versions = {c["engine_version"] for c in doc["candidates"] if c["engine_id"] == "E04"}
        assert len(versions) == 1
        f = next(f for f in data["fields"] if f["name"] == "amount")
        check = f.get("cny_check", {})
        assert f["critical"] and f["disposition"] in {"needs_review", "missing", "unsupported"}
        if check:
            assert check["computed"] == (digits if status == "match" else "45800.00")
            assert check["status"] == status and f["raw"] == digits + "元"
            assert check["raw"] == words and check["ending_raw"] == end
            for ref, value in (
                (f["evidence"][0], f["raw"]),
                (check["citation"], words),
                (check["ending_citation"], end),
            ):
                assert doc["text"][slice(*ref["text_span"])] == value and ref["polygon"]
                assert ref["source_sha256"] == doc["source_sha256"]
            assert f["disposition"] == "needs_review"
            assert f["normalized"] == (digits if status == "match" else None)
        else:
            assert f["normalized"] is None
        measured.append(
            {
                "engine": versions.pop(),
                "expected": status,
                "actual": check.get("status", "unresolved"),
                "disposition": f["disposition"],
            }
        )
    assert not expected
    print(json.dumps(measured, indent=2))
    if not allow_unresolved and any(row["actual"] == "unresolved" for row in measured):
        raise SystemExit("Incomplete amount extraction in the regression batch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["generate", "inspect"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--scan", action="store_true", help="Use 180 dpi JPEG files instead of PDFs")
    parser.add_argument(
        "--allow-unresolved", action="store_true", help="Measure missing amounts in a baseline run"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Verification needs Python assertions enabled")
    suffix = "jpg" if args.scan else "pdf"
    if args.command == "generate":
        args.folder.mkdir(parents=True, exist_ok=False)
        for i, case in enumerate(CASES):
            (args.folder / f"clause{i}.{suffix}").write_bytes(sample(case, args.scan))
    else:
        inspect_batch(args.folder, args.scan, args.allow_unresolved)
