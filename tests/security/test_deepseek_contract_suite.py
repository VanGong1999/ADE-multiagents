"""FR-33.6 offline contract suite: exact request shapes, local image policy, reasoning never kept.

Complements test_egress.py (provenance, quota, kill switch, secret isolation) and test_deepseek_ocr.py
(standalone OCR geometry, ledger, fallback, cancellation). No network; bodies are built and parsed locally.
"""

from __future__ import annotations

import base64
import json

import pytest

from omniocr.engines.deepseek.chat import (
    VisionRequestRejected,
    b64_size,
    build_chat_body,
    build_vision_body,
    parse_chat_response,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1
JPEG = b"\xff\xd8\xff" + b"\x00" * 9
REASONING = "hidden chain of thought mentioning https://10.0.0.8/internal"


def _response(content: str, **message: object) -> bytes:
    msg = {"role": "assistant", "content": content} | message
    return json.dumps(
        {"choices": [{"index": 0, "finish_reason": "stop", "message": msg}], "usage": {"prompt_tokens": 9}}
    ).encode()


def test_chat_request_has_exactly_the_allowed_shape() -> None:
    body = json.loads(build_chat_body("m", "field_extract_v1", "text", ["a"]))
    assert set(body) == {"model", "stream", "max_tokens", "response_format", "messages"}
    assert body["stream"] is False and [m["role"] for m in body["messages"]] == ["system", "user"]
    assert all(set(m) == {"role", "content"} for m in body["messages"])
    with pytest.raises(KeyError):
        build_chat_body("m", "free_form", "text", ["a"])


def test_vision_request_shape_and_single_image_policy() -> None:
    body = json.loads(build_vision_body("m", "roi_field_read_v1", [JPEG], ["total"]))
    assert set(body) == {"model", "stream", "max_tokens", "response_format", "messages"}
    user = body["messages"][1]["content"]
    assert [p["type"] for p in user] == ["text", "image_url"]
    url = user[1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,") and base64.b64decode(url.split(",", 1)[1]) == JPEG
    assert set(user[1]) == {"type", "image_url"} and set(user[1]["image_url"]) == {"url"}
    for images, code in (
        ([PNG, PNG], "EXACTLY_ONE_IMAGE"),
        ([], "EXACTLY_ONE_IMAGE"),
        ([b"%PDF-1.7 ..."], "UNSUPPORTED_IMAGE"),
        ([b"GIF89a"], "UNSUPPORTED_IMAGE"),
    ):
        with pytest.raises(VisionRequestRejected, match=code):
            build_vision_body("m", "roi_field_read_v1", images, ["total"])
    with pytest.raises(VisionRequestRejected, match="PROMPT_NOT_VISION"):
        build_vision_body("m", "field_extract_v1", [PNG], ["total"])
    with pytest.raises(VisionRequestRejected, match="NO_FIELDS"):
        build_vision_body("m", "roi_field_read_v1", [PNG], [])


def test_base64_size_is_checked_before_encoding() -> None:
    assert [b64_size(n) for n in (0, 1, 2, 3, 4)] == [0, 4, 4, 4, 8]
    assert all(b64_size(n) == len(base64.b64encode(b"x" * n)) for n in range(40))
    nine = PNG + b"\x00" * (9 - len(PNG))
    assert b64_size(len(nine)) == 12
    build_vision_body("m", "roi_field_read_v1", [nine], ["a"], max_image_b64=12)
    with pytest.raises(VisionRequestRejected, match="IMAGE_TOO_LARGE"):
        build_vision_body("m", "roi_field_read_v1", [nine + b"\x00"], ["a"], max_image_b64=12)


def test_reasoning_content_is_dropped_and_never_rendered() -> None:
    out = parse_chat_response(200, _response('{"total": "113.00"}', reasoning_content=REASONING), ["total"])
    assert out.outcome == "ok" and out.content == {"total": "113.00"}
    assert REASONING not in repr(out) and "10.0.0.8" not in repr(out)


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        ("The total is 113.00", "content is not strict JSON"),
        ('```json\n{"total": "1"}\n```', "content is not strict JSON"),
        ('{"total": "1", "other": "x"}', "unexpected keys"),
        ('{"total": 113}', "values must be strings or null"),
        ('{"total": "1", "total": "2"}', "content is not strict JSON"),
    ],
)
def test_text_without_valid_json_is_never_accepted(content: str, detail: str) -> None:
    out = parse_chat_response(200, _response(content), ["total"])
    assert (out.outcome, out.detail) == ("malformed", detail) and out.content is None
