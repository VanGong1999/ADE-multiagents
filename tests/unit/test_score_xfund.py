import hashlib
import json
import zipfile

import pytest
from tools import score_xfund as bench

from omniocr.domain.geometry import BBox


def box(left, right):
    return BBox(xmin=left, ymin=0, xmax=right, ymax=10)


def test_geometry_cannot_select_matching_text_or_double_credit_a_merged_line():
    labels = [
        {"text": "甲", "box": [0, 0, 10, 10], "label": "question"},
        {"text": "乙", "box": [10, 0, 20, 10], "label": "answer"},
    ]
    wrong = bench.compare(labels, [(box(10, 20), "甲"), (box(0, 10), "乙")])
    assert wrong["exact"] == 0 and wrong["substitutions"] == 2
    merged = bench.compare(labels, [(box(0, 20), "甲乙")])
    assert merged["missing"] == merged["insertions"] == merged["deletions"] == 1
    assert merged["exact"] == 0


def test_split_readings_keep_order_and_unmatched_text_is_charged():
    labels = [{"text": "金额 10", "box": [0, 0, 20, 10], "label": "answer"}]
    counts = bench.compare(
        labels, [(box(0, 10), "金额 "), (box(10, 20), "10"), (None, "X"), (box(21, 30), "10")]
    )
    assert counts["answer_exact"] == counts["split"] == 1
    assert counts["chars"] == 5 and counts["unassigned_chars"] == 3
    assert counts["unassigned_units"] == 2
    assert bench.compare(labels, [(box(0, 20), "金额10")])["deletions"] == 1


def test_missing_inputs_and_changed_archive_fail_closed(tmp_path, monkeypatch):
    records = [{"img": {"fname": "a.jpg"}}]
    content = json.dumps({"documents": records}).encode()
    (tmp_path / "zh.val.json").write_bytes(content)
    archive = tmp_path / "zh.val.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("a.jpg", b"source")
    monkeypatch.setattr(bench, "LABEL_SHA", hashlib.sha256(content).hexdigest())
    monkeypatch.setattr(bench, "COUNT", 1)
    with pytest.raises(ValueError, match="original XFUND"):
        bench.score(tmp_path, tmp_path)
    monkeypatch.setattr(bench, "ZIP_SHA", hashlib.sha256(archive.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="Missing 1"):
        bench.score(tmp_path, tmp_path)


def test_review_escapes_readings_and_preserves_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "COUNT", 1)
    with zipfile.ZipFile(tmp_path / "zh.val.zip", "w") as archive:
        archive.writestr("zh_val_0.jpg", b"fixture")
    result = tmp_path / "review.html"
    reading = "</script><img src=x>"
    runs = [{"zh_val_0": [{"hyp": reading}]}]
    bench.write_review(tmp_path, result, runs)
    assert reading not in result.read_text()
    assert r"\u003c/script>" in result.read_text()
    with pytest.raises(FileExistsError):
        bench.write_review(tmp_path, result, runs)


def test_localization_records_actual_split_boxes_without_filling_the_gap():
    labels = [{"text": "合同", "box": [0, 0, 30, 10], "label": "answer"}]
    details = []
    counts = bench.compare(labels, [(box(0, 10), "合"), (box(20, 30), "同")], details)
    assert counts["exact_low_iou"] == counts["exact"] == counts["assigned"] == 1
    assert counts["iou50"] == counts["exact_iou50"] == 0
    assert details[0]["read_boxes"] == [[0, 0, 10, 10], [20, 0, 30, 10]]
    assert details[0]["iou"] == pytest.approx(1 / 3)


def test_localization_threshold_is_inclusive_and_never_double_credits_one_reading():
    labels = [
        {"text": "甲", "box": [0, 0, 10, 10], "label": "question"},
        {"text": "乙", "box": [10, 0, 20, 10], "label": "answer"},
    ]
    counts = bench.compare(labels, [(box(0, 20), "甲乙"), (None, "乙")])
    assert counts["assigned"] == counts["iou50"] == counts["missing"] == 1
    assert counts["exact_iou50"] == 0
    wrong = bench.compare(labels, [(box(0, 10), "乙"), (box(10, 20), "甲")])
    assert wrong["iou50"] == 2 and wrong["exact_iou50"] == 0
