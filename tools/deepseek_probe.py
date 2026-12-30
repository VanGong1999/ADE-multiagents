"""Live DeepSeek contract discovery under approval A4 (synthetic inputs only).

Observes the real contract instead of guessing it: model list, chat response shape and usage fields,
truncation behaviour, whether image input is accepted on the chat path, and whether the OCR path that
the registry placeholder names exists. Every call is counted against the A4 usage ledger before it is
sent. The key is read from .env into memory only; output records status codes, field names, usage and
latency - never the key, never internal data (all inputs are hard-coded synthetic strings or an image
drawn here)."""

from __future__ import annotations

import base64
import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from omniocr.config import active_approval  # noqa: E402
from omniocr.egress.secrets import SecretRef, load_env_file, redact  # noqa: E402
from omniocr.egress.transport import TransportError, TransportTimeout, UrllibTransport  # noqa: E402
from omniocr.egress.usage import ApprovalUsage, BudgetExhausted  # noqa: E402
from omniocr.engines.deepseek.chat import build_chat_body, parse_chat_response  # noqa: E402

ORIGIN = "https://api.deepseek.com"
SYNTHETIC_TEXT = "采购合同 Purchase Contract\n合同编号：HT-2031-0042\n金额：¥12,345.60\n签订日期：2031-05-06"


class _Done(Exception):
    pass


def synthetic_png() -> bytes:
    img = np.full((120, 520, 3), 255, np.uint8)
    cv2.putText(img, "INVOICE No. SYN-2031-0042", (12, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    cv2.putText(img, "TOTAL 12345.60", (12, 95), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 2)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf)


def shape(obj: Any, depth: int = 0) -> Any:
    """Keys and types only (no values) so the recorded contract carries no content."""
    if depth > 4:
        return type(obj).__name__
    if isinstance(obj, dict):
        return {k: shape(v, depth + 1) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return [shape(obj[0], depth + 1)] if obj else []
    return type(obj).__name__


def main() -> int:
    appr = active_approval("A4")
    if appr is None:
        print("A4 approval missing, expired or kill-switched", file=sys.stderr)
        return 2
    load_env_file(REPO / ".env", frozenset({"DEEPSEEK_API_KEY"}))
    token = SecretRef("env:DEEPSEEK_API_KEY").resolve().reveal()
    usage = ApprovalUsage(REPO / "var")
    transport = UrllibTransport()
    results: list[dict[str, Any]] = []

    def call(
        name: str, method: str, path: str, body: bytes, ctype: str = "application/json"
    ) -> tuple[int, bytes]:
        usage.consume_call(appr, "DS-PROBE")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": ctype}
        t0 = time.monotonic()
        try:
            resp = transport.send(ORIGIN + path, headers, body, 60.0, method=method)
        except TransportTimeout:
            results.append({"probe": name, "outcome": "unknown_delivery_timeout"})
            return -1, b""
        except TransportError as exc:
            results.append({"probe": name, "outcome": "transport_error", "error": redact(str(exc))[:120]})
            return -1, b""
        ms = round((time.monotonic() - t0) * 1000)
        if token.encode() in resp.body:
            raise SystemExit("response echoed the credential; aborting")
        rec: dict[str, Any] = {"probe": name, "status": resp.status, "latency_ms": ms}
        rec["headers"] = sorted(h for h in resp.headers if h.startswith(("content-type", "x-ds", "retry")))
        try:
            data = json.loads(resp.body or b"null")
            rec["body_shape"] = shape(data)
            if isinstance(data, dict) and isinstance(data.get("usage"), dict):
                u = data["usage"]
                rec["usage"] = {k: v for k, v in u.items() if isinstance(v, int)}
                usage.record_tokens(
                    appr.id, int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0))
                )
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                rec["error_type"] = data["error"].get("type")
                rec["error_code"] = data["error"].get("code")
        except ValueError:
            rec["body_shape"] = "non_json"
        results.append(rec)
        return resp.status, resp.body

    only = set(sys.argv[1:])
    try:
        status, body = call("models", "GET", "/models", b"")
        listed = json.loads(body).get("data", []) if status == 200 else []
        models = [m.get("id") for m in listed]
        results[-1]["model_ids"] = models
        results[-1]["modalities"] = {
            m.get("id"): {
                "input": m.get("input_modalities"),
                "output": m.get("output_modalities"),
                "context_window": m.get("context_window"),
                "max_output_tokens": m.get("max_output_tokens"),
            }
            for m in listed
        }
        if "modalities" in only:
            for m in listed:
                if "image" not in (m.get("input_modalities") or []):
                    continue
                img = base64.b64encode(synthetic_png()).decode()
                req = {
                    "model": m["id"],
                    "stream": False,
                    "max_tokens": 64,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "Return only the invoice number printed in this synthetic image.",
                                },
                                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}},
                            ],
                        }
                    ],
                }
                status, body = call(
                    f"image_read:{m['id']}", "POST", "/chat/completions", json.dumps(req).encode()
                )
                if status == 200:
                    msg = (json.loads(body).get("choices") or [{}])[0].get("message", {})
                    results[-1]["reads_synthetic_number"] = "SYN-2031-0042" in (
                        msg.get("content") or ""
                    ).replace(" ", "")
            raise _Done

        fields = ["contract_no", "amount", "date"]
        chat_model = "deepseek-chat"
        status, body = call(
            "chat_json",
            "POST",
            "/chat/completions",
            build_chat_body(chat_model, "field_extract_v1", SYNTHETIC_TEXT, fields),
        )
        if status == 200:
            out = parse_chat_response(status, body, fields)
            results[-1]["classified"] = out.outcome
            results[-1]["model_echo"] = json.loads(body).get("model")
            results[-1]["values_match_synthetic"] = (
                out.content is not None
                and out.content.get("contract_no") == "HT-2031-0042"
                and out.content.get("date") == "2031-05-06"
            )
        status, body = call(
            "chat_truncation",
            "POST",
            "/chat/completions",
            build_chat_body(chat_model, "field_extract_v1", SYNTHETIC_TEXT, fields, max_tokens=3),
        )
        if status == 200:
            results[-1]["classified"] = parse_chat_response(status, body, fields).outcome
        img = base64.b64encode(synthetic_png()).decode()
        vision = {
            "model": chat_model,
            "stream": False,
            "max_tokens": 64,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Read the invoice number in this synthetic image."},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}},
                    ],
                }
            ],
        }
        call("chat_image_input", "POST", "/chat/completions", json.dumps(vision).encode())
        boundary = uuid.uuid4().hex
        mp = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nocr\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="p.png"\r\n'
                "Content-Type: image/png\r\n\r\n"
            ).encode()
            + synthetic_png()
            + f"\r\n--{boundary}--\r\n".encode()
        )
        call("ocr_path_placeholder", "POST", "/v1/tools/ocr", mp, f"multipart/form-data; boundary={boundary}")
    except _Done:
        pass
    except BudgetExhausted as exc:
        results.append({"probe": "budget", "outcome": exc.reason})
    report = {
        "approval": appr.id,
        "observed_at": datetime.now(UTC).isoformat(),
        "origin": ORIGIN,
        "inputs": "synthetic only (hard-coded text, generated PNG)",
        "probes": results,
        "usage_after": usage.state(appr.id).__dict__,
    }
    name = "deepseek-modalities.json" if "modalities" in only else "deepseek-probe.json"
    report_path = REPO / "docs" / "audit" / "evidence" / "live" / name
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
