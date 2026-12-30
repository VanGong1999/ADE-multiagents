"""Pinned OpenDataLab ONNX CPU assets, including dictionaries and model configs."""

import hashlib
from pathlib import Path

REVISION = "e4fc880d61ed921c967ce796f2f9ec0956f65dce"
REPOSITORY = "MinerU-4_models_onnx"
FILES = {
    "Layout/PP-DocLayoutV2/inference.onnx": (
        213963712,
        "cd540dc296ff3115fe78efa65b68501e6a8dc74b198acc9834a725ffaa095aac",
    ),
    "Layout/PP-DocLayoutV2/inference.yml": (
        1482,
        "93100e0fb2cd76b9d246a853deea85e191d8333b2cfca7be76e82e4c4ebfa819",
    ),
    "MFR/pp_formulanet_plus_m/PP-FormulaNet_plus-M.onnx": (
        591263297,
        "20a32595c2b30282dcd069e6295e9fad96115697beb66acb9b681b814006d193",
    ),
    "MFR/pp_formulanet_plus_m/PP-FormulaNet_plus-M_inference.yml": (
        2244564,
        "87b5f3d7f2b2fe553627d77b37f496608ca150ebd0ef62d362591edca47b5538",
    ),
    "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.onnx": (
        21159378,
        "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634",
    ),
    "OCR/paddleocr/ch_PP-OCRv6_small_rec_inference.yml": (
        150752,
        "c0541b06832948d7d3052e9ac6b572c6063d79ecd800493f4ec14d1b901c16d7",
    ),
    "OCR/paddleocr/ch_PP-OCRv6_tiny_det_infer.onnx": (
        1780590,
        "193bab7a04fca699a6c82e6abb5b81bdb28177f0abd4062552b04908dafb19f8",
    ),
    "OCR/paddleocr/ch_PP-OCRv6_tiny_det_inference.yml": (
        1068,
        "a1fa68ab31e29252936328e728633180908f997023d9eacb81f175e326676554",
    ),
    "OCR/paddleocr/seal_PP-OCRv4_det_infer.onnx": (
        4769171,
        "3e190df84542c2756975febe8f73603b587a23c7f7badfdd3fc8a986540d5bc0",
    ),
    "OCR/paddleocr/seal_PP-OCRv4_det_inference.yml": (
        711,
        "e5b8dd5a727602bdd526d9db152cc767bc761198c453460df7c8f7ae59d2ea3c",
    ),
    "Table/PP-LCNet_x1_0_table_cls.onnx": (
        6776877,
        "c84bf1d79c1c74d534b5b12adb14dd12151c42f7ae3e4be4f1042b830f80b949",
    ),
    "Table/slanet-plus.onnx": (7758650, "f74953de6868a1da7117407ef3a51ff877a97bad72e9368a857c8c274e1f5d69"),
    "Table/unet.onnx": (8335007, "0ea48d3a17e35ef5c2e498a5e799566073234d39b1079ca21d9f4fafe73c6d20"),
}


def verify_file(path: Path, name: str) -> None:
    size, expected = FILES[name]
    if path.stat().st_size != size:
        raise ValueError("MinerU asset size mismatch")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("MinerU asset checksum mismatch")


def verify_models(root: Path) -> None:
    for name in FILES:
        verify_file(root / REPOSITORY / name, name)
