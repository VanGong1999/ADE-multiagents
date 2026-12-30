"""Compare development scores and separately check regeneration of the rendered inputs."""

import hashlib
import json
from contextlib import closing
from io import BytesIO
from pathlib import Path

import pypdfium2 as pdfium

from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate

HERE = Path(__file__).parent


def scores(folder):
    report = json.loads((HERE.parent / folder / "paired.json").read_bytes())
    identity = None
    for run in report["runs"]:
        packets = [row.pop("source") for row in run["rows"]]
        assert len(set(packets)) == 3 and len(packets) == 12
        assert all(len(set(packets[i : i + 4])) == 1 for i in (0, 4, 8))
        if identity is None:
            identity = packets
        assert packets == identity
    return report


def render(n):
    parts = [
        purchase_receipt(seed=6713 + n * 2),
        purchase_receipt(seed=6714 + n * 2),
        generate(60441 + n),
        generate_invoice(60441 + n, rows=n + 2),
    ]
    buf = BytesIO()
    with closing(pdfium.PdfDocument.new()) as packet:
        for part in parts[n:] + parts[:n]:
            with closing(pdfium.PdfDocument(part.pdf)) as source:
                packet.import_pages(source)
        packet.save(buf)
    hashes = []
    with closing(pdfium.PdfDocument(buf.getvalue())) as doc:
        for index in range(len(doc)):
            with closing(doc[index]) as page:
                for dpi in [200, 250]:
                    with closing(page.render(scale=dpi / 72)) as bitmap:
                        hashes.append(hashlib.sha256(bitmap.to_numpy().tobytes()).hexdigest())
    return hashlib.sha256(buf.getvalue()).hexdigest(), hashes


current = scores("phase-43")
assert current == scores("phase-41")
first = [render(n) for n in range(3)]
second = [render(n) for n in range(3)]
assert [r[1] for r in first] == [r[1] for r in second]
print(
    json.dumps(
        dict(
            scope="synthetic development only, fresh regenerations, prior page images not archived",
            scores_equal_excluding_source_hash=True,
            fresh_packet_byte_equal=[a[0] == b[0] for a, b in zip(first, second, strict=True)],
            same_fresh_renders=sum(len(r[1]) for r in first),
            dpi=[200, 250],
            page_sha256=[r[1] for r in first],
        ),
        indent=2,
    )
)
