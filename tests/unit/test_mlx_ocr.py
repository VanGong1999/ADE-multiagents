import base64
import hashlib
import io
import json

import pytest
from examples.mlx_ocr import MANIFEST, PREFIX, decode, prepare, registration
from PIL import Image

from omniocr.engines.custom import LocalModel


def test_model_pins_and_registration():
    specs = json.loads(MANIFEST.read_text())
    assert {"paddle", "glm", "hunyuan"} == specs.keys()
    for key, spec in specs.items():
        model = LocalModel.model_validate(registration(spec, 19090))
        assert model.preset == key and model.model == spec["repo"]
        assert len(spec["revision"]) == 40
        assert "model.safetensors" in spec["files"]
        assert all(len(digest) == 64 for digest in spec["files"].values())


def test_only_pinned_files_load(tmp_path):
    root = tmp_path / "ocr"
    root.mkdir()
    spec = {"repo": "test/ocr", "files": {"config.json": hashlib.sha256(b"{}").hexdigest()}}
    path = root / "config.json"
    path.write_bytes(b"{}")
    assert prepare(tmp_path, spec, False) == root
    (root / "other.py").touch()
    with pytest.raises(ValueError, match="extra"):
        prepare(tmp_path, spec, False)
    path.write_bytes(b"new")
    with pytest.raises(ValueError, match="integrity"):
        prepare(tmp_path, spec, False)


def test_local_reader_only_accepts_pinned_png_data():
    buf = io.BytesIO()
    Image.new("L", (1500, 750)).save(buf, format="PNG")
    image = {"url": PREFIX + base64.b64encode(buf.getvalue()).decode()}
    body = dict(
        model="fixture",
        stream=False,
        max_tokens=512,
        messages=[
            dict(
                role="user", content=[dict(type="image_url", image_url=image), dict(type="text", text="OCR:")]
            )
        ],
    )
    name, page, prompt, limit = decode(json.dumps(body).encode(), {"fixture"})
    assert (name, page.size, page.mode, prompt, limit) == ("fixture", (1152, 576), "RGB", "OCR:", 512)
    for invalid in [{"model": "elsewhere"}, {"max_tokens": 2049}, {"max_tokens": True}, {"stream": True}]:
        with pytest.raises(ValueError):
            decode(json.dumps({**body, **invalid}).encode(), {"fixture"})
    for src in ["file:///tmp/test.png", "https://example.com/image.png", PREFIX + "AA=="]:
        image["url"] = src
        with pytest.raises((ValueError, OSError)):
            decode(json.dumps(body).encode(), {"fixture"})


def test_workbench_mlx_profiles_match_all_pinned_service_registrations():
    source = MANIFEST.parents[1] / "web/src/components/mlxPresets.json"
    presets = json.loads(source.read_text())
    specs = json.loads(MANIFEST.read_text())
    assert presets == [registration(specs[key], 19090) for key in ("glm", "paddle", "hunyuan")]
    for preset in presets:
        LocalModel.model_validate(preset)
        assert preset["max_tokens"] <= 2048
