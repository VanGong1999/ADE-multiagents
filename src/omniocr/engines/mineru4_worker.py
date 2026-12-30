"""Runs only under a separate, explicitly configured MinerU environment."""

import json
import sys
from importlib import import_module
from importlib.metadata import version
from pathlib import Path


def main() -> None:
    if version("mineru") != "4.4.6":
        raise ValueError("unexpected MinerU version")
    image, destination = map(Path, sys.argv[1:])
    parser = import_module("mineru").MinerUParser(tier="basic", parse_mode="ocr", image_analysis=False)
    result = parser.parse(image)
    (page,) = result.pages
    payload = page.model_dump(mode="json", exclude_none=True)
    destination.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
