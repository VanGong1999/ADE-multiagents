"""FR-19.1–19.5 / FR-24.4: frozen dataset versions, group-isolated splits, layout-derived ground truth."""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path

import cv2
import numpy as np
import pytest

from omniocr.cli.main import main
from omniocr.data_factory.dataset import DatasetError, build, load, validate


@pytest.fixture(scope="module")
def smoke(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build(tmp_path_factory.mktemp("ds"), "smoke", "1.0.0", seed=7).path


def _codes(report: dict) -> set[str]:
    return {f["code"] for f in report["findings"] if f["severity"] == "error"}


def _writable_copy(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    for p in dst.rglob("*"):
        p.chmod(0o755 if p.is_dir() else 0o644)
    return dst


def test_build_is_frozen_valid_and_group_isolated(smoke: Path) -> None:
    report = validate(smoke)
    assert report["valid"], report["findings"]
    header, samples = load(smoke)
    assert header["frozen"] and header["counts"]["documents"] == len(samples)
    by_group: dict[str, set[str]] = {}
    for s in samples:
        by_group.setdefault(s.source_group, set()).add(s.split)
        assert s.license and s.sha256 and s.annotation_version
    assert all(len(v) == 1 for v in by_group.values())
    variants = [g for g, v in by_group.items() if sum(s.source_group == g for s in samples) > 1]
    assert variants, "variants of one document share a source group"
    assert all(not (p.stat().st_mode & 0o222) for p in smoke.rglob("*") if p.is_file())
    with pytest.raises(DatasetError) as exc:
        build(smoke.parents[1], "smoke", "1.0.0", seed=7)
    assert exc.value.code == "DATASET_VERSION_EXISTS"


def test_build_is_reproducible(smoke: Path, tmp_path: Path) -> None:
    again = build(tmp_path, "smoke", "1.0.0", seed=7)
    assert again.header["manifest_sha256"] == load(smoke)[0]["manifest_sha256"]


def test_validate_catches_tampering(smoke: Path, tmp_path: Path) -> None:
    ds = _writable_copy(smoke, tmp_path / "copy")
    rows = [json.loads(x) for x in (ds / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    group = next(r["source_group"] for r in rows if r["variant"] == "small_font")
    moved = next(r for r in rows if r["source_group"] == group and r["variant"] == "small_font")
    moved["split"] = "test" if moved["split"] != "test" else "dev"
    rows[1]["license"] = ""
    rows[2]["sha256"] = rows[3]["sha256"]
    (ds / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    codes = _codes(validate(ds))
    assert {
        "MANIFEST_DIGEST_MISMATCH",
        "SPLIT_NOT_REPRODUCIBLE",
        "GROUP_SPANS_SPLITS",
        "LICENSE_NOT_ALLOWED",
        "HASH_MISMATCH",
        "DUPLICATE_HASH",
    } <= codes


def test_validate_checks_geometry_and_labels(smoke: Path, tmp_path: Path) -> None:
    ds = _writable_copy(smoke, tmp_path / "copy")
    _, samples = load(ds)
    inv = next(s for s in samples if s.template_family == "invoice")
    gt_path = ds / inv.gt_ref
    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    gt["pages"][0]["lines"][0]["bbox_pt"] = [10.0, 10.0, 9999.0, 20.0]
    gt["tables"][0]["cells"].append(dict(gt["tables"][0]["cells"][0]))
    gt_path.write_text(json.dumps(gt), encoding="utf-8")
    other = next(s for s in samples if s.template_family == "contract")
    g2 = json.loads((ds / other.gt_ref).read_text(encoding="utf-8"))
    g2["fields"] = {}
    (ds / other.gt_ref).write_text(json.dumps(g2), encoding="utf-8")
    codes = _codes(validate(ds))
    assert {"BBOX_OUT_OF_PAGE", "TABLE_SPAN_OVERLAP", "EMPTY_LABELS"} <= codes


def test_raster_ground_truth_follows_the_transform(smoke: Path) -> None:
    _, samples = load(smoke)
    rot = next(s for s in samples if s.variant == "rot3")
    img = cv2.imdecode(np.frombuffer((smoke / rot.input_ref).read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    gt = json.loads((smoke / rot.gt_ref).read_text(encoding="utf-8"))
    page = gt["pages"][0]
    assert (page["width_px"], page["height_px"]) == (img.shape[1], img.shape[0])
    for ln in page["lines"][:4]:
        mask = np.zeros_like(img)
        cv2.fillPoly(mask, [np.array(ln["polygon_px"], np.int32)], 255)
        inside = float(img[mask > 0].mean())
        assert inside < float(img.mean()) - 5, "ink sits inside the transformed polygon"
    occ = next(s for s in samples if s.variant == "occlude")
    g = json.loads((smoke / occ.gt_ref).read_text(encoding="utf-8"))
    hidden = [ln for ln in g["pages"][0]["lines"] if not ln["visible"]]
    assert occ.unreadable_mask and hidden and all(ln["visible_text"] == "" and ln["text"] for ln in hidden)


def test_contradictory_invoice_keeps_the_printed_value(smoke: Path) -> None:
    _, samples = load(smoke)
    s = next(x for x in samples if x.template_family == "invoice_contradiction")
    gt = json.loads((smoke / s.gt_ref).read_text(encoding="utf-8"))
    f = gt["fields"]
    assert gt["contradictions"][0]["kind"] == "total_mismatch"
    assert Decimal(f["total"]) != Decimal(f["amount_ex_tax"]) + Decimal(f["tax_amount"])
    assert "contradiction" in s.defect_tags


def test_cli_build_validate_split(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["dataset", "build", "--root", str(tmp_path), "--name", "cli", "--version", "0.1", "--seed", "3"]
    assert main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["valid"] and out["counts"]["pages"] > 0
    assert main(argv) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "DATASET_VERSION_EXISTS"
    assert main(["dataset", "validate", out["path"]]) == 0
    capsys.readouterr()
    assert main(["dataset", "split", out["path"]]) == 0
    split = json.loads(capsys.readouterr().out)
    assert sum(v["documents"] for v in split["splits"].values()) == out["counts"]["documents"]


def test_scan_quality_profile_preserves_line_geometry_and_intensity(tmp_path: Path) -> None:
    from omniocr.data_factory.dataset import PROFILES, _make

    (recipe,) = PROFILES["scan_quality"]
    _, original, _, _ = _make(recipe, 91, "clean")
    outputs = set()
    for variant in recipe.variants[1:]:
        encoded, gt, ext, degradation = _make(recipe, 91, variant)
        assert ext == "png" and degradation and degradation["name"] == variant
        assert encoded not in outputs
        outputs.add(encoded)
        image = cv2.imdecode(np.frombuffer(encoded, np.uint8), cv2.IMREAD_COLOR)
        page = gt["pages"][0]
        assert image.shape[:2] == (page["height_px"], page["width_px"])
        assert [line["text"] for line in page["lines"]] == [
            line["text"] for line in original["pages"][0]["lines"]
        ]
        if variant == "stamp":
            assert np.any(image[:, :, 2].astype(float) - image[:, :, 0] > 50)
        if variant == "curl":
            assert gt["derived_from"]["nonlinear_transform"] == degradation["params"]
            mask = np.zeros(image.shape[:2], np.uint8)
            cv2.fillPoly(mask, [np.array(page["lines"][0]["polygon_px"], np.int32)], 255)
            assert image[mask > 0].mean() < image.mean() - 5
