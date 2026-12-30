"""Read already collected local synthetic receipts. No network or service client."""

import json
import time
from pathlib import Path
from hashlib import sha256
from PIL import Image
from omniocr.data_factory.synth import generate
from omniocr.data_factory.invoice import generate_invoice
from omniocr.engines.base import PageInput, EngineError, EngineErrorCode
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.engines.mineru import parse_pipeline
from omniocr.evaluation.paired import grade, summarize
from omniocr.evaluation.structure import table_tree, teds, cell_exact_match

import argparse
from omniocr.evaluation.structure import iou, match_boxes, reading_order, prf

parser = argparse.ArgumentParser()
parser.add_argument("--dpi", choices=[200, 300], type=int, required=True)
dpi = parser.parse_args().dpi
root = Path("var/phase38-check" if dpi == 200 else "var/phase38-pair")
receipts = [
    e
    for e in map(json.loads, (root / "ledger").read_text().splitlines())
    if e["state"] == "ok" and e["engine"] == "E01" and e["group"] == "infer"
]
assert [e["number"] for e in receipts] == [1, 2, 3, 4, 5]
cpu = TesseractCliProvider()
pages = []
gt = {3: generate(3761, pages=1), 4: generate_invoice(3842, rows=2), 5: generate(5117, pages=1, font_size=12)}
refs = {
    1: ["采购合同", "合同编号：HT-2026-3782", "合同金额：90000.00", "金额大写：伍万元整"],
    2: ["采购合同 Purchase", "合同编号：HT-2026-1234", "金额：¥135,788.40"],
}
for n, doc in gt.items():
    refs[n] = [line["text"] for line in doc.ground_truth["pages"][0]["lines"]]
for n, receipt in enumerate(receipts, 1):
    path = root / f"p{n}.png"
    with Image.open(path) as img:
        w, h = img.size
    pin = PageInput(
        path,
        w,
        h,
        dpi,
        0,
        sha256((root / f"p{n}.pdf").read_bytes()).hexdigest(),
        "chi_sim",
        mixed_contract_spacing=n != 4,
    )
    reference = "\n".join(refs[n])
    page = {
        "id": n,
        "reference": reference,
        "raster": sha256(path.read_bytes()).hexdigest(),
        "size": [w, h],
        "runs": {},
    }
    page["source"] = pin.source_sha256
    for eid in ["E01", "E09"]:
        row = {"table": None, "status": "ok", "ms": None, "discarded": None}
        page["runs"][eid] = row
        if eid == "E01":
            parsed = parse_pipeline((root / f"reply{n}.json").read_bytes(), pin)
            result = parsed.result
            row.update(ms=receipt["elapsed_ms"], discarded=parsed.discarded)
            if n == 4:
                (cells,) = parsed.tables
                truth = gt[n].ground_truth["tables"][0]["cells"]
                a, b = table_tree(cells), table_tree(truth)
                row["table"] = {
                    "teds": teds(a, b),
                    "structure": teds(a, b, True),
                    **cell_exact_match(cells, truth),
                }
        else:
            start = time.monotonic()
            try:
                result = cpu.recognize(pin, 20)
            except EngineError as err:
                row.update(status="timeout" if err.code == EngineErrorCode.TIMEOUT else "failed")
                continue
            row.update(ms=round((time.monotonic() - start) * 1000))
        text = "\n".join(o.text for o in result.observations if o.granularity in ("block", "line"))
        row.update(text=text, **grade(reference, text))
        row["layout"] = None
        if n in (3, 5):
            truth_boxes = [
                tuple(x * dpi / 72 for x in line["bbox_pt"])
                for line in gt[n].ground_truth["pages"][0]["lines"]
            ]
            boxes = []
            for obs in result.observations:
                if obs.granularity == "line" and obs.polygon:
                    x, y = zip(*obs.polygon)
                    boxes.append((min(x), min(y), max(x), max(y)))
            pairs = match_boxes(boxes, truth_boxes, 0.5)
            order = reading_order(pairs)["kendall_tau_distance"]
            row["layout"] = {
                "iou": sum(iou(boxes[i], truth_boxes[j]) for i, j in pairs) / len(pairs) if pairs else None,
                "order": 1 - order if order is not None else None,
                **prf(len(pairs), len(boxes), len(truth_boxes)),
            }
    pages.append(page)
summary = {e: summarize([p["runs"][e] for p in pages]) for e in ("E01", "E09")}
data = {
    "dpi": dpi,
    "pages": pages,
    "summary": summary,
    "versions": {"E01": "2.6.4", "E09": cpu.version()},
    "device": {"E01": None, "E09": "CPU"},
    "cold_start": None,
    "dataset": "synthetic-development",
}
print(summary)
print(pages[3]["runs"]["E01"]["table"])
print([p["runs"]["E09"].get("missing") for p in pages])
Path(__file__).with_name("paired.json" if dpi == 200 else "paired-300.json").write_text(
    json.dumps(data, ensure_ascii=False, indent=2) + "\n"
)
