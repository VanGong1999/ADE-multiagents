"""Paired source isolation, geometry, on-text interference and negative controls."""

import json
from pathlib import Path

import cv2
import numpy as np

from omniocr.data_factory import dataset as ds


def test_augmentation_dataset(tmp_path: Path, monkeypatch) -> None:
    (recipe,) = ds.PROFILES["augment12"]
    assert len(set(recipe.variants)) == 13
    # One source is sufficient to check the 13 paths in the regression fixture.
    from dataclasses import replace

    monkeypatch.setitem(ds.PROFILES, "augment12", (replace(recipe, count=1),))
    result = ds.build(tmp_path, "augment12", "1", profile="augment12", seed=57)
    assert ds.validate(result.path)["valid"]
    assert len({s.sha256 for s in result.samples}) == 13
    assert {s.split for s in result.samples} == {"dev"}
    assert {s.unreadable_mask for s in result.samples if s.variant != "occlusion"} == {False}
    assert len({s.source_group for s in result.samples}) == 1
    baseline = None
    for s in result.samples:
        gt = json.loads((result.path / s.gt_ref).read_bytes())
        assert gt["derived_from"]["renderer_dpi"] == 300
        image = cv2.imread(str(result.path / s.input_ref), cv2.IMREAD_GRAYSCALE)
        page = gt["pages"][0]
        assert image.shape == (page["height_px"], page["width_px"])
        amount = page["lines"][5]
        x, y = np.floor(np.min(amount["polygon_px"], axis=0)).astype(int)
        x1, y1 = np.ceil(np.max(amount["polygon_px"], axis=0)).astype(int)
        crop = image[y:y1, x:x1]
        if s.variant == "original":
            assert image.shape[0] > 3400 and s.dpi == 300
            baseline = crop.copy()
        if s.variant == "downsampling":
            assert image.shape[0] < 800 and s.dpi == 60 and crop.min() < 120
            assert gt["derived_from"]["transform"][0][0] < 0.21
        if s.variant == "occlusion":
            assert s.unreadable_mask and not amount["visible"] and not amount["visible_text"]
            assert np.max(crop) == 30
            assert [ln["line_index"] for ln in page["lines"] if not ln["visible"]] == [5]
        if s.variant in ("watermark", "stamp"):
            assert baseline is not None and np.count_nonzero(crop != baseline) > 500
        if s.variant in ("rotation", "perspective"):
            assert gt["derived_from"]["transform"] and crop.min() < 70
    assert result.samples[0].variant == "original"


def test_pair_report_cannot_credit_a_guess_or_a_missing_citation() -> None:
    from tools.evaluate_augment12 import grade

    gt = {
        "fields": {"contract_no": "HT-X", "amount": "1,233.42"},
        "pages": [{"lines": [{"visible": i != 5} for i in range(8)]}],
    }
    number = dict(name="contract_no", normalized="HT-X", raw="HT-X")
    amount = dict(name="amount", normalized="1233.42")
    result = {"document": {"text": "HT-X"}, "fields": [number, amount]}
    assert grade(result, gt) == {"contract_no": "unlocated", "amount": "unsafe"}
    number["evidence"] = [{"polygon": [[1, 2], [2, 2], [2, 3], [1, 3]], "text_span": [0, 4], "page_index": 0}]
    amount["normalized"] = None
    assert grade(result, gt) == {"contract_no": "exact", "amount": "masked"}
    number["normalized"] = "wrong"
    assert grade(result, gt)["contract_no"] == "wrong"


def test_three_development_sources_have_full_controls() -> None:
    import hashlib
    import itertools

    data = Path("web/src/assets/eval/augment12")
    report = json.loads((data / "results.json").read_text())
    assert report["scope"] == "synthetic development only"
    rows = report["rows"]
    assert len(rows) == len({r["sha256"] for r in rows}) == 39
    assert {r["source"] for r in rows} == {570000, 570001, 570002}
    for _, group in itertools.groupby(rows, key=lambda r: r["source"]):
        assert tuple(r["variant"] for r in group) == ds.AUGMENT_VARIANTS
    for row in rows:
        png = data / row["preview"]
        assert hashlib.sha256(png.read_bytes()).hexdigest() == row["preview_sha256"]
        assert row["status"] == "succeeded" and row["accepted"] == 0
        if row["variant"] == "occlusion":
            assert row["fields"]["amount"] == "masked"
