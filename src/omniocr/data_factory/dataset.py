"""Versioned, frozen synthetic datasets (FR-19.1–19.6, FR-24.4).

A dataset version is written once into ``<root>/<name>/<version>/`` and never rewritten: the builder
refuses an existing version, files are made read-only, and ``dataset.json`` pins the digest of
``manifest.jsonl``. Splits are assigned by hashing the source group, so a document and all of its
variants (font size, raster degradations) always land in the same split. Ground truth comes from the
renderer's layout (and the known transform for raster variants), never from OCR.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from omniocr.calibration.upper_bound import split_by_source_group
from omniocr.data_factory import invoice as invoice_gen
from omniocr.data_factory import synth
from omniocr.intake.sandbox import run_worker

FORMAT = "omniocr-dataset-1"
DEGRADATION_VERSION = "degrade-1"
SPLIT_RATIOS = (0.6, 0.2, 0.2)
LICENSE = "omniocr-synthetic-generated"
FONT_LICENSES = {"OmniSynthLatin": "Bitstream-Vera+DejaVu-changes", "OmniSynthCJK": "Apache-2.0"}
ALLOWED_LICENSES = frozenset({LICENSE})
RASTER_DPI = 150
AUGMENT_DPI = 300
AUGMENT_VARIANTS = (
    "original",
    "gaussian_blur",
    "motion_blur",
    "jpeg",
    "rotation",
    "perspective",
    "gaussian_noise",
    "shadow",
    "low_contrast",
    "occlusion",
    "downsampling",
    "watermark",
    "stamp",
)
AUGMENT_VERSION = "paired-scan-1"


class DatasetError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Recipe:
    family: str
    doc_type: str
    count: int
    pages: int = 1
    rows: int = 6
    injection: bool = False
    contradiction: bool = False
    variants: tuple[str, ...] = ("clean",)


PROFILES: dict[str, tuple[Recipe, ...]] = {
    "augment12": (Recipe("contract_aug12", "purchase_contract", 3, variants=AUGMENT_VARIANTS),),
    "smoke": (
        Recipe("contract", "purchase_contract", 6, variants=("clean", "small_font")),
        Recipe("contract_scan", "purchase_contract", 3, variants=("rot3", "noise_jpeg", "occlude")),
        Recipe("contract_multipage", "purchase_contract", 2, pages=3),
        Recipe("contract_injection", "purchase_contract", 2, injection=True),
        Recipe("invoice", "vat_invoice", 6),
        Recipe("invoice_long", "vat_invoice", 2, rows=40),
        Recipe("invoice_contradiction", "vat_invoice", 3, contradiction=True),
    ),
    "scan_quality": (
        Recipe(
            "contract_scan_quality",
            "purchase_contract",
            6,
            variants=(
                "clean",
                "perspective",
                "shadow",
                "fade",
                "stamp",
                "show_through",
                "curl",
                "combined_light",
                "combined_medium",
                "combined_heavy",
            ),
        ),
    ),
    "pilot": (
        Recipe("contract", "purchase_contract", 60, variants=("clean", "small_font")),
        Recipe("contract_scan", "purchase_contract", 20, variants=("rot3", "noise_jpeg", "occlude")),
        Recipe("contract_multipage", "purchase_contract", 20, pages=3),
        Recipe("contract_injection", "purchase_contract", 10, injection=True),
        Recipe("invoice", "vat_invoice", 50),
        Recipe("invoice_long", "vat_invoice", 15, rows=40),
        Recipe("invoice_contradiction", "vat_invoice", 15, contradiction=True),
    ),
}


@dataclass
class Sample:
    sample_id: str
    source_group: str
    template_family: str
    doc_type: str
    seed: int
    variant: str
    input_ref: str
    gt_ref: str
    sha256: str
    page_count: int
    defect_tags: list[str]
    renderer: str
    dpi: int | None
    unreadable_mask: bool
    degradation: dict[str, Any] | None
    annotation_version: str
    split: str = ""
    language: str = "zh+en"
    license: str = LICENSE

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def font_digests() -> dict[str, str]:
    return {name: _sha(path.read_bytes())[:16] for name, path in synth.FONTS.items()}


def _render_page(pdf: bytes, dpi: int) -> np.ndarray[Any, np.dtype[np.uint8]]:
    """Rasterise page 1 through the sandboxed worker, the only process allowed to parse PDFs."""
    import cv2

    with tempfile.TemporaryDirectory(prefix="omniocr-ds-") as tmp:
        src, out = Path(tmp) / "in.pdf", Path(tmp) / "page.png"
        src.write_bytes(pdf)
        meta = run_worker(["render", str(src), "application/pdf", "0", str(dpi), str(1 << 26), str(out)])
        if meta.get("dpi") != dpi:
            raise DatasetError("RENDER_DOWNSAMPLED", f"worker rendered at {meta.get('dpi')} dpi")
        bgr = cv2.imread(str(out), cv2.IMREAD_COLOR)
    if bgr is None:
        raise DatasetError("RENDER_FAILED", "worker produced no image")
    return np.ascontiguousarray(bgr[:, :, ::-1]).astype(np.uint8)


def _poly(bbox_pt: list[float], scale: float, m: np.ndarray[Any, Any] | None) -> list[list[float]]:
    x0, y0, x1, y1 = (v * scale for v in bbox_pt)
    pts = np.array([[x0, y0, 1.0], [x1, y0, 1.0], [x1, y1, 1.0], [x0, y1, 1.0]])
    if m is not None:
        pts = (m @ pts.T).T
        pts = pts / pts[:, 2:3]
    return [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in pts]


def _degrade(
    doc: synth.SynthDoc,
    variant: str,
    seed: int,
    *,
    original: np.ndarray[Any, np.dtype[np.uint8]] | None = None,
) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
    """Render page 1 and apply a degradation whose geometry is known, carrying the GT polygons along."""
    import cv2

    from omniocr.cv import fixtures as fx

    dpi = RASTER_DPI if original is None else AUGMENT_DPI
    img = _render_page(doc.pdf, dpi) if original is None else original
    scale = dpi / 72
    m: np.ndarray[Any, Any] | None = None
    occluded: tuple[float, float, float, float] | None = None
    params: dict[str, Any]
    curl_amp = 0.0
    # The paired profile keeps the original raster, font, layout and all other
    # inputs fixed. Anchor overlays on the target line rather than blank paper.
    if original is not None and variant in {"occlusion", "watermark", "stamp"}:
        h, w = img.shape[:2]
        amount = next(
            line for line in doc.ground_truth["pages"][0]["lines"] if line["text"].startswith("金额：")
        )
        x0, y0, x1, y1 = (round(v * scale) for v in amount["bbox_pt"])
        if variant == "occlusion":
            coords = ((x0 - 4) / w, (y0 - 4) / h, (x1 + 4) / w, (y1 + 4) / h)
            img = fx.occlude(img, coords)
            occluded = (int(coords[0] * w), int(coords[1] * h), int(coords[2] * w), int(coords[3] * h))
            params, tags = {"box_frac": list(coords)}, ["occlusion"]
        elif variant == "watermark":
            top = (y0 + y1) // 2 - 145
            left = x0 - 80
            img = img.copy()
            img[top : top + 340, left : left + 850] = fx.watermark(img[top : top + 340, left : left + 850])
            params, tags = (
                {"text": "SAMPLE", "origin_px": [left, top], "width": 850, "height": 340},
                ["watermark"],
            )
        else:
            center = ((x0 + x1) / (2 * w), (y0 + y1) / (2 * h))
            img = fx.stamp(img, center=center)
            params, tags = {"center": list(center), "color_bgr": [40, 40, 220]}, ["stamp"]
    elif variant == "original":
        params, tags = {}, ["clean"]
    elif variant == "gaussian_blur":
        params, tags = {"sigma": 3.2}, ["gaussian_blur"]
        img = fx.blur(img, **params)
    elif variant == "motion_blur":
        params, tags = {"length": 25}, ["motion_blur"]
        img = fx.motion_blur(img, **params)
    elif variant == "jpeg":
        params, tags = {"q": 12}, ["compression"]
        img = fx.jpeg(img, **params)
    elif variant == "gaussian_noise":
        params, tags = {"sigma": 18.0, "noise_seed": seed, "strip": 128}, ["noise"]
        # Bound the float workspace even for a 300 dpi full-page source.
        img = img.copy()
        for y in range(0, len(img), 128):
            img[y : y + 128] = fx.gauss_noise(img[y : y + 128], sigma=params["sigma"], seed=seed + y)
    elif variant == "downsampling":
        h, w = img.shape[:2]
        img = fx.tiny_text(img, 0.2)
        sy, sx = img.shape[0] / h, img.shape[1] / w
        m = np.diag([sx, sy, 1.0])
        params, tags = {"factor": 0.2, "effective_dpi": round(dpi * 0.2)}, ["low_resolution"]
    elif variant == "perspective":
        img, m = fx.perspective(img, inset=0.10)
        params, tags = {"inset": 0.10}, ["perspective"]
    elif variant == "shadow":
        params, tags = {"strength": 0.6}, ["shadow"]
        img = fx.shadow(img, params["strength"])
    elif variant in ("fade", "low_contrast"):
        params, tags = {"lo": 155, "hi": 248}, ["fade"]
        img = fx.low_contrast(img, **params)
    elif variant == "stamp":
        params, tags = {"center": [0.48, 0.25], "color_bgr": [40, 40, 220]}, ["stamp"]
        # The dataset encodes BGR matrices with imencode; fixtures draw this seal in BGR.
        img = fx.stamp(img, center=(0.48, 0.25))
    elif variant == "show_through":
        params, tags = {"back": "mirrored_front", "opacity": 0.25}, ["show_through"]
        img = fx.bleed_through(img, img)
    elif variant == "curl":
        curl_amp = 0.012 * img.shape[0]
        params = {"amp_px": curl_amp, "width_px": img.shape[1], "mapping": "dst_y=src_y-amp*sin(pi*x/width)"}
        tags = ["curl"]
        img, _, _ = fx.curl(img, curl_amp)
    elif variant in {"combined_light", "combined_medium", "combined_heavy"}:
        strength, sigma, q = {
            "combined_light": (0.2, 4.0, 70),
            "combined_medium": (0.4, 8.0, 45),
            "combined_heavy": (0.6, 12.0, 20),
        }[variant]
        params = {"strength": strength, "sigma": sigma, "jpeg_q": q, "noise_seed": seed}
        tags = ["shadow", "noise", "compression"]
        img = fx.jpeg(fx.gauss_noise(fx.shadow(img, strength), sigma=sigma, seed=seed), q=q)
    elif variant in ("rot3", "rotation"):
        img, m = fx.rotate_bound(img, 3.0)
        params = {"deg": 3.0}
        tags = ["rotation"]
    elif variant == "noise_jpeg":
        img = fx.jpeg(fx.gauss_noise(img, sigma=12.0, seed=seed), q=25)
        params = {"sigma": 12.0, "jpeg_q": 25, "noise_seed": seed}
        tags = ["noise", "compression"]
    elif variant == "occlude":
        box = (0.1, 0.18, 0.9, 0.24)
        img = fx.occlude(img, box)
        h, w = img.shape[:2]
        occluded = (box[0] * w, box[1] * h, box[2] * w, box[3] * h)
        params = {"box_frac": list(box)}
        tags = ["occlusion"]
    else:
        raise DatasetError("UNKNOWN_VARIANT", variant)
    ok, png = cv2.imencode(".png", img)
    if not ok:
        raise DatasetError("ENCODE_FAILED", variant)
    gt_page = doc.ground_truth["pages"][0]
    lines = []
    for ln in gt_page["lines"]:
        poly = _poly(ln["bbox_pt"], scale, m)
        if curl_amp:
            # Sample both curved edges, including the extremum when the label crosses the spine.
            left, top = poly[0]
            right, bottom = poly[2]
            width = img.shape[1]
            xs = sorted(set(np.linspace(left, right, 17).tolist() + [min(right, max(left, width / 2))]))
            poly = [
                [round(x, 2), round(float(y - curl_amp * np.sin(np.pi * x / width)), 2)]
                for y, edge in ((top, xs), (bottom, reversed(xs)))
                for x in edge
            ]
        visible = True
        if occluded is not None:
            xs, ys = [p[0] for p in poly], [p[1] for p in poly]
            visible = (
                max(xs) <= occluded[0]
                or min(xs) >= occluded[2]
                or max(ys) <= occluded[1]
                or min(ys) >= occluded[3]
            )
        lines.append(
            {
                "line_index": ln["line_index"],
                "text": ln["text"],
                "visible_text": ln["text"] if visible else "",
                "visible": visible,
                "polygon_px": poly,
            }
        )
    h, w = img.shape[:2]
    gt = {k: v for k, v in doc.ground_truth.items() if k != "pages"} | {
        "coordinate_space": "image_pixels_top_left",
        "derived_from": {"renderer_dpi": dpi, "transform": None if m is None else m.tolist()},
        "pages": [{"page_index": 0, "width_px": w, "height_px": h, "lines": lines}],
    }
    if curl_amp:
        gt["derived_from"]["nonlinear_transform"] = params
    deg = {
        "name": variant,
        "version": AUGMENT_VERSION if original is not None else DEGRADATION_VERSION,
        "params": params,
    }
    return png.tobytes(), gt, deg | {"tags": tags}


def _make(
    recipe: Recipe,
    base_seed: int,
    variant: str,
    *,
    paired: synth.SynthDoc | None = None,
    original: np.ndarray[Any, np.dtype[np.uint8]] | None = None,
) -> tuple[bytes, dict[str, Any], str, dict[str, Any] | None]:
    if recipe.family == "contract_aug12":
        doc = paired or synth.generate(base_seed)
        if original is None:
            original = _render_page(doc.pdf, AUGMENT_DPI)
    elif recipe.doc_type == "vat_invoice":
        doc = invoice_gen.generate_invoice(
            base_seed, rows=recipe.rows, injection=recipe.injection, contradiction=recipe.contradiction
        )
    else:
        doc = synth.generate(
            base_seed,
            pages=recipe.pages,
            injection=recipe.injection,
            font_size=11.0 if variant == "small_font" else 14.0,
        )
    if variant in ("clean", "small_font"):
        return doc.pdf, doc.ground_truth, "pdf", None
    data, gt, deg = _degrade(doc, variant, base_seed, original=original)
    return data, gt, "png", deg


def _tags(recipe: Recipe, variant: str, gt: dict[str, Any], deg: dict[str, Any] | None) -> list[str]:
    tags = set(deg["tags"]) if deg else set()
    if variant == "small_font":
        tags.add("small_text")
    if recipe.injection:
        tags.add("prompt_injection")
    if recipe.contradiction:
        tags.add("contradiction")
    if len(gt["pages"]) > 1:
        tags.add("multi_page")
    if any(t.get("continuation_of") is not None for t in gt.get("tables", [])):
        tags.add("cross_page_table")
    return sorted(tags) or ["clean"]


@dataclass
class BuildResult:
    path: Path
    header: dict[str, Any]
    samples: list[Sample] = field(default_factory=list)


def build(root: Path, name: str, version: str, profile: str = "smoke", seed: int = 42) -> BuildResult:
    if profile not in PROFILES:
        raise DatasetError("UNKNOWN_PROFILE", profile)
    if not name.replace("-", "").replace("_", "").isalnum() or not version.replace(".", "").isalnum():
        raise DatasetError("INVALID_NAME", f"{name}@{version}")
    final = root / name / version
    if final.exists():
        raise DatasetError("DATASET_VERSION_EXISTS", f"{name}@{version} is frozen; build a new version")
    staging = root / name / f".{version}.staging"
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "samples").mkdir(parents=True)
    samples: list[Sample] = []
    for ri, recipe in enumerate(PROFILES[profile]):
        for i in range(recipe.count):
            base_seed = seed * 10_000 + ri * 1000 + i
            group = f"{recipe.family}:{base_seed}"
            paired = synth.generate(base_seed) if profile == "augment12" else None
            original = _render_page(paired.pdf, AUGMENT_DPI) if paired else None
            if original is not None:
                original.flags.writeable = False
            for variant in recipe.variants:
                data, gt, ext, deg = _make(recipe, base_seed, variant, paired=paired, original=original)
                dpi = gt.get("derived_from", {}).get("renderer_dpi")
                sid = f"{recipe.family}-{base_seed}-{variant}"
                (staging / "samples" / f"{sid}.{ext}").write_bytes(data)
                (staging / "samples" / f"{sid}.gt.json").write_text(
                    json.dumps(gt, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
                )
                unreadable = any(not ln.get("visible", True) for p in gt["pages"] for ln in p["lines"])
                samples.append(
                    Sample(
                        sample_id=sid,
                        source_group=group,
                        template_family=recipe.family,
                        doc_type=recipe.doc_type,
                        seed=base_seed,
                        variant=variant,
                        input_ref=f"samples/{sid}.{ext}",
                        gt_ref=f"samples/{sid}.gt.json",
                        sha256=_sha(data),
                        page_count=len(gt["pages"]),
                        defect_tags=_tags(recipe, variant, gt, deg),
                        renderer="reportlab" if deg is None else f"reportlab+pdfium@{dpi}dpi+opencv",
                        dpi=None if deg is None else deg["params"].get("effective_dpi", dpi),
                        unreadable_mask=unreadable,
                        degradation=None if deg is None else {k: v for k, v in deg.items() if k != "tags"},
                        annotation_version=str(gt["generator"]),
                    )
                )
    split = split_by_source_group(samples, lambda s: s.source_group, SPLIT_RATIOS, salt=f"{FORMAT}|{name}")
    for part, items in split.items():
        for s in items:
            s.split = part
    manifest = "".join(json.dumps(s.to_json(), ensure_ascii=False, sort_keys=True) + "\n" for s in samples)
    (staging / "manifest.jsonl").write_text(manifest, encoding="utf-8")
    header = {
        "format": FORMAT,
        "name": name,
        "version": version,
        "profile": profile,
        "seed": seed,
        "frozen": True,
        "kind": "synthetic",
        "manifest_sha256": _sha(manifest.encode("utf-8")),
        "generators": {"contract": synth.GENERATOR_VERSION, "invoice": invoice_gen.GENERATOR_VERSION},
        "degradations": AUGMENT_VERSION if profile == "augment12" else DEGRADATION_VERSION,
        "fonts": font_digests(),
        "font_licenses": FONT_LICENSES,
        "license": LICENSE,
        "split_ratios": list(SPLIT_RATIOS),
        "split_salt": f"{FORMAT}|{name}",
        "counts": summarize(samples),
    }
    (staging / "dataset.json").write_text(
        json.dumps(header, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
    )
    for p in staging.rglob("*"):
        if p.is_file():
            p.chmod(0o444)
    os.rename(staging, final)
    return BuildResult(final, header, samples)


def summarize(samples: list[Sample]) -> dict[str, Any]:
    by_split: dict[str, Counter[str]] = defaultdict(Counter)
    for s in samples:
        by_split[s.split]["documents"] += 1
        by_split[s.split]["pages"] += s.page_count
    buckets: dict[str, Counter[str]] = {
        "template_family": Counter(s.template_family for s in samples),
        "doc_type": Counter(s.doc_type for s in samples),
        "defect_tag": Counter(t for s in samples for t in s.defect_tags),
        "language": Counter(s.language for s in samples),
    }
    return {
        "documents": len(samples),
        "pages": sum(s.page_count for s in samples),
        "source_groups": len({s.source_group for s in samples}),
        "splits": {k: dict(v) for k, v in sorted(by_split.items())},
        "buckets": {k: dict(sorted(v.items())) for k, v in buckets.items()},
    }


def load(path: Path) -> tuple[dict[str, Any], list[Sample]]:
    header = json.loads((path / "dataset.json").read_text(encoding="utf-8"))
    rows = (path / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    return header, [Sample(**json.loads(r)) for r in rows if r.strip()]


def _finding(code: str, sample: str | None, detail: str, severity: str = "error") -> dict[str, Any]:
    return {"code": code, "sample_id": sample, "detail": detail, "severity": severity}


def _check_geometry(s: Sample, gt: dict[str, Any], out: list[dict[str, Any]]) -> None:
    for page in gt.get("pages", []):
        w = page.get("width_pt", page.get("width_px"))
        h = page.get("height_pt", page.get("height_px"))
        for ln in page.get("lines", []):
            if "bbox_pt" in ln:
                x0, y0, x1, y1 = ln["bbox_pt"]
                pts = [(x0, y0), (x1, y1)]
                if not (x0 < x1 and y0 < y1):
                    out.append(_finding("BBOX_INVALID", s.sample_id, f"line {ln['line_index']}"))
            else:
                pts = [(p[0], p[1]) for p in ln.get("polygon_px", [])]
                # Affine/projective variants preserve four corners. A curved edge is sampled
                # along its length, so the nonlinear polygon carries more than four vertices.
                curved = gt.get("derived_from", {}).get("nonlinear_transform") is not None
                valid_count = 4 <= len(pts) <= 128 if curved else len(pts) == 4
                if not valid_count:
                    out.append(_finding("BBOX_INVALID", s.sample_id, f"line {ln.get('line_index')}"))
            if any(not (-0.5 <= x <= w + 0.5 and -0.5 <= y <= h + 0.5) for x, y in pts):
                out.append(_finding("BBOX_OUT_OF_PAGE", s.sample_id, f"line {ln.get('line_index')}"))
    for t in gt.get("tables", []):
        occupied: set[tuple[int, int]] = set()
        for c in t["cells"]:
            if c["row_span"] < 1 or c["col_span"] < 1 or c["row"] < 0 or c["col"] < 0:
                out.append(_finding("TABLE_SPAN_INVALID", s.sample_id, f"cell {c['row']},{c['col']}"))
                continue
            cover = {
                (r, k)
                for r in range(c["row"], c["row"] + c["row_span"])
                for k in range(c["col"], c["col"] + c["col_span"])
            }
            if cover & occupied:
                out.append(_finding("TABLE_SPAN_OVERLAP", s.sample_id, f"cell {c['row']},{c['col']}"))
            occupied |= cover


def validate(path: Path) -> dict[str, Any]:
    """Check a frozen version; ``valid`` is false on any error-severity finding."""
    out: list[dict[str, Any]] = []
    try:
        header, samples = load(path)
    except (OSError, ValueError, TypeError) as exc:
        return {"valid": False, "findings": [_finding("UNREADABLE_DATASET", None, type(exc).__name__)]}
    manifest = (path / "manifest.jsonl").read_bytes()
    if _sha(manifest) != header.get("manifest_sha256"):
        out.append(_finding("MANIFEST_DIGEST_MISMATCH", None, "manifest.jsonl changed after freezing"))
    if not header.get("frozen"):
        out.append(_finding("NOT_FROZEN", None, "dataset.json frozen flag missing"))
    seen_hash: dict[str, str] = {}
    groups: dict[str, set[str]] = defaultdict(set)
    families: dict[str, set[str]] = defaultdict(set)
    expected = split_by_source_group(
        samples, lambda s: s.source_group, tuple(header["split_ratios"]), salt=header["split_salt"]
    )
    expected_split = {s.sample_id: part for part, items in expected.items() for s in items}
    for s in samples:
        groups[s.source_group].add(s.split)
        families[s.template_family].add(s.split)
        if expected_split.get(s.sample_id) != s.split:
            out.append(_finding("SPLIT_NOT_REPRODUCIBLE", s.sample_id, f"recorded {s.split}"))
        if s.license not in ALLOWED_LICENSES:
            out.append(_finding("LICENSE_NOT_ALLOWED", s.sample_id, s.license or "missing"))
        try:
            data = (path / s.input_ref).read_bytes()
            gt = json.loads((path / s.gt_ref).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            out.append(_finding("MISSING_FILE", s.sample_id, type(exc).__name__))
            continue
        if _sha(data) != s.sha256:
            out.append(_finding("HASH_MISMATCH", s.sample_id, s.input_ref))
        if s.sha256 in seen_hash:
            out.append(_finding("DUPLICATE_HASH", s.sample_id, f"same bytes as {seen_hash[s.sha256]}"))
        seen_hash.setdefault(s.sha256, s.sample_id)
        if not gt.get("fields") or not any(p.get("lines") for p in gt.get("pages", [])):
            out.append(_finding("EMPTY_LABELS", s.sample_id, "fields or lines missing"))
        hidden = any(not ln.get("visible", True) for p in gt.get("pages", []) for ln in p.get("lines", []))
        if hidden != s.unreadable_mask:
            out.append(_finding("UNREADABLE_POLICY", s.sample_id, "unreadable_mask disagrees with GT"))
        _check_geometry(s, gt, out)
    for g, parts in groups.items():
        if len(parts) > 1:
            out.append(_finding("GROUP_SPANS_SPLITS", None, f"{g}: {sorted(parts)}"))
    for fam, parts in families.items():
        if len(parts) > 1:
            out.append(
                _finding(
                    "TEMPLATE_FAMILY_SHARED",
                    None,
                    f"{fam} appears in {sorted(parts)}; synthetic families share one generator template",
                    "warning",
                )
            )
    return {
        "valid": not any(f["severity"] == "error" for f in out),
        "dataset": f"{header.get('name')}@{header.get('version')}",
        "samples": len(samples),
        "findings": out,
    }
