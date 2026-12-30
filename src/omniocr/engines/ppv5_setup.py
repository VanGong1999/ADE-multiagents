"""Operator-only install of two content-pinned files. Never called during OCR."""

import os
import tempfile
from pathlib import Path
from urllib.request import urlopen

from omniocr.engines.ppv5_worker import DIGESTS, model_bytes

BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5"


def fetch_models(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=root) as stage:
        pending = []
        for task in DIGESTS:
            name = f"ch_PP-OCRv5_{task}_mobile.onnx"
            destination = root / name
            if destination.exists() or destination.is_symlink():
                model_bytes(root, task)
                continue
            path = Path(stage) / name
            with urlopen(f"{BASE}/{task}/{name}", timeout=30) as reply:  # noqa: S310 - fixed HTTPS URL
                if not reply.geturl().startswith("https://"):
                    raise ValueError("insecure redirect")
                data = reply.read(20 * 1024**2 + 1)
            path.write_bytes(data)
            model_bytes(Path(stage), task)
            pending.append((path, destination))
        for source, destination in pending:
            os.link(source, destination)
