"""Optional Apple Silicon OCR service. See docs/adr/0075-mlx-ocr.md."""

from __future__ import annotations

import argparse
import base64
import gc
import hashlib
import io
import json
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from PIL import Image

MANIFEST = Path(__file__).with_name("mlx_ocr_models.json")
PREFIX = "data:image/png;base64,"
MIB = 1024**2


def prepare(root: Path, spec: dict[str, Any], download: bool) -> Path:
    folder = root / str(spec["repo"]).split("/")[1]
    if download:
        from huggingface_hub import hf_hub_download  # type: ignore[import-not-found]

        for filename in spec["files"]:
            hf_hub_download(spec["repo"], filename, revision=spec["revision"], local_dir=folder)
    for filename, digest in spec["files"].items():
        with (folder / filename).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"File integrity check failed for {filename}")
    if {p.name for p in folder.iterdir()} - set(spec["files"]) - {".cache", "README.md", ".gitattributes"}:
        raise ValueError("Use a dedicated model folder without extra files")
    return folder


def registration(spec: dict[str, Any], port: int) -> dict[str, Any]:
    return {
        "model": spec["repo"],
        "preset": spec["preset"],
        "name": spec["name"] + " · MLX 4-bit",
        "alias": "mlx_" + spec["preset"],
        "version": "v1-" + spec["revision"][:12],
        "timeout_s": 120,
        "max_tokens": 2048,
        "port": port,
    }


def decode(body: bytes, allowed: set[str]) -> tuple[str, Image.Image, str, int]:
    data = json.loads(body)
    model = data["model"]
    limit = data["max_tokens"]
    if model not in allowed or type(limit) is not int or not 1 <= limit <= 2048:
        raise ValueError
    (message,) = data["messages"]
    first, second = message["content"]
    url = first["image_url"]["url"]
    prompt = second["text"]
    if (
        message["role"] != "user"
        or data.get("stream") is not False
        or first["type"] != "image_url"
        or second["type"] != "text"
        or not isinstance(prompt, str)
        or not 0 < len(prompt) <= 1024
        or not isinstance(url, str)
        or not url.startswith(PREFIX)
    ):
        raise ValueError
    raw = base64.b64decode(url[len(PREFIX) :], validate=True)
    if len(raw) > 12 * MIB:
        raise ValueError
    with Image.open(io.BytesIO(raw), formats=["PNG"]) as im:
        if im.width * im.height > 25_000_000 or getattr(im, "is_animated", False):
            raise ValueError
        im.thumbnail((1152, 1152))
        return model, im.convert("RGB"), prompt, limit


class Reader:
    def __init__(self, paths: dict[str, Path]):
        import mlx.core as mx  # type: ignore[import-not-found]
        import psutil

        self.paths = paths
        self.active: tuple[str, Any, Any] | None = None
        self.mx = mx
        self.psutil = psutil
        mx.set_cache_limit(256 * MIB)
        mx.set_memory_limit(4096 * MIB)

    def read(self, name: str, image: Image.Image, prompt: str, limit: int) -> dict[str, Any]:
        from mlx_vlm import load, stream_generate  # type: ignore[import-not-found]
        from mlx_vlm.prompt_utils import apply_chat_template  # type: ignore[import-not-found]

        start = time.monotonic()
        if self.active is None or self.active[0] != name:
            self.active = None
            gc.collect()
            self.mx.clear_cache()
            if self.psutil.virtual_memory().available < 5120 * MIB:
                raise MemoryError
            model, processor = load(str(self.paths[name]), trust_remote_code=False)
            self.active = (name, model, processor)
        if self.psutil.virtual_memory().available < 3072 * MIB:
            raise MemoryError
        _, model, processor = self.active
        template = apply_chat_template(processor, model.config, prompt, num_images=1)
        tokens = []
        reason = None
        for part in stream_generate(
            model, processor, template, image=[image], max_tokens=limit, temperature=0
        ):
            if time.monotonic() - start > 110:
                raise TimeoutError
            tokens.append(part.text)
            reason = part.finish_reason
        if reason not in ("stop", "length"):
            raise ValueError
        return {
            "object": "chat.completion",
            "model": name,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": reason,
                    "message": {"role": "assistant", "content": "".join(tokens)},
                }
            ],
        }


class Handler(BaseHTTPRequestHandler):
    timeout = 12
    reader: Reader

    def log_message(self, *args: Any) -> None:
        # No request paths, headers, images, prompts or recognized text in the log.
        pass

    def do_POST(self) -> None:
        if (
            self.path != "/v1/chat/completions"
            or self.headers.get("Host") != f"127.0.0.1:{self.connection.getsockname()[1]}"
            or "Origin" in self.headers
            or self.headers.get_content_type() != "application/json"
            or "Transfer-Encoding" in self.headers
        ):
            self.send_error(403)
            return
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 17 * MIB:
                raise ValueError
            args = decode(self.rfile.read(length), set(self.reader.paths))
        except (KeyError, ValueError, TypeError, OSError, RecursionError, Image.DecompressionBombError):
            self.send_error(400)
            return
        try:
            response = json.dumps(self.reader.read(*args), ensure_ascii=False).encode()
        except (MemoryError, TimeoutError):
            self.send_error(503)
            return
        except Exception:
            self.send_error(500)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def main() -> None:
    os.umask(0o077)
    specs = json.loads(MANIFEST.read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("download", "config", "serve"))
    parser.add_argument("models", choices=specs, nargs="+")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=19090)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or args.port in {8000, 8022, 8014, 50101, 18008}:
        parser.error("Use a dedicated local OCR port")
    if args.action != "download":
        os.environ["HF_HUB_OFFLINE"] = "1"
    selected = [specs[key] for key in dict.fromkeys(args.models)]
    paths = {spec["repo"]: prepare(args.root, spec, args.action == "download") for spec in selected}
    if args.action == "config":
        print(json.dumps({"models": [registration(spec, args.port) for spec in selected]}, indent=2))
    elif args.action == "serve":
        with HTTPServer(("127.0.0.1", args.port), Handler) as server:
            Handler.reader = Reader(paths)
            print("Local OCR ready", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                return


if __name__ == "__main__":
    main()
