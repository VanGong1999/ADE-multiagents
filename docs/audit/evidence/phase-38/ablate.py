"""Disjoint development invoices. Same measured crop for each condition. No network."""

import json, tempfile
from pathlib import Path
from collections import defaultdict
import cv2
from omniocr.cv.structure import LinedTable
from omniocr.data_factory.invoice import generate_invoice
from omniocr.engines.base import PageInput, EngineError
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.evaluation.paired import grade, summarize
from omniocr.evaluation.tiles import _table_cells
from omniocr.intake.sandbox import run_worker
from omniocr.domain.table_grid import TableGrid
from omniocr.evaluation.structure import cell_exact_match, teds, table_tree

cv2.setNumThreads(1)
results = defaultdict(list)
rows = []
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for i in range(12):
        n = 91520 + i
        dpi = (200, 300)[i % 2]
        source = generate_invoice(n, rows=2 + i // 2)
        pdf = root / "invoice.pdf"
        pdf.write_bytes(source.pdf)
        pixel = root / "invoice.png"
        info = run_worker(["render", str(pdf), "application/pdf", "0", str(dpi), "25000000", str(pixel)])
        h, w = info["height_px"], info["width_px"]
        grids = json.load(open(info["tables_path"]))["tables"]
        if len(grids) != 1:
            rows.append({"seed": n, "failed": "grid_detection"})
            continue
        grid = TableGrid.from_json(grids[0])
        x0, y0, x1, y1 = grid.box
        box = (max(0, x0 - 12), max(0, y0 - 12), min(w, x1 + 12), min(h, y1 + 12))
        x, y, r, b = box
        raw = cv2.imread(str(pixel), 0)[y:b, x:r].copy()
        layer = LinedTable().apply(raw)
        if layer.image is None:
            rows.append({"seed": n, "failed": "layer"})
            continue
        old = raw.copy()
        old[layer.image > 0] = 255
        truth = source.ground_truth["tables"][0]["cells"]
        ref = "\n".join(c["text"] for c in truth)
        case = {"seed": n, "dpi": dpi, "source": source.sha256, "rows": 2 + i // 2}
        for condition, image, psm in [
            ("prior", old, 4),
            ("projected", layer.layers["text_without_rules"], 4),
            ("uniform", layer.layers["text_without_rules"], 6),
        ]:
            tile = root / "crop.png"
            assert cv2.imwrite(str(tile), image)
            pin = PageInput(tile, r - x, b - y, dpi, 0, source.sha256, "chi_sim", roi=box, page_size=(w, h))
            try:
                result = TesseractCliProvider(psm=psm).recognize(pin, 20)
            except EngineError as exc:
                row = {"status": "failed", "code": exc.code.value}
            else:
                cells, unowned = _table_cells(grid, result.observations, box)
                pred = [
                    dict(row=c.row, col=c.col, row_span=c.row_span, col_span=c.col_span, text=t)
                    for c, t in zip(grid.cells, cells, strict=True)
                ]
                row = grade(ref, "\n".join(cells)) | {
                    "status": "ok",
                    "unowned": unowned,
                    "cells": cell_exact_match(pred, truth),
                    "teds": teds(table_tree(pred), table_tree(truth)),
                }
            case[condition] = row
            results[condition].append(row)
        rows.append(case)
summary = {}
for k, v in results.items():
    ok = [r for r in v if r["status"] == "ok"]
    summary[k] = summarize(v) | {
        "hits": sum(r["cells"]["correct"] for r in ok),
        "cells": sum(r["cells"]["truth_cells"] for r in ok),
        "teds": sum(r["teds"] for r in ok) / len(ok) if ok else None,
    }
    s = summary[k]
    print(k, s["cer"], s["numeric"]["f1"], s["hits"], s["cells"], s["teds"])
Path(__file__).with_name("ablation.json").write_text(
    json.dumps({"split": "development", "summary": summary, "cases": rows}, ensure_ascii=False, indent=2)
    + "\n"
)
