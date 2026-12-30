import json
from types import SimpleNamespace as Obj

import pytest

from omniocr.extraction.providers import DeepSeekChatExtractor


@pytest.mark.parametrize(
    "change,error",
    [
        ({}, None),
        ({"model": "not-approved"}, "MODEL_IDENTITY_MISMATCH"),
        ({"model": None}, "MODEL_IDENTITY_MISMATCH"),
        ({"usage": {"prompt_tokens": -20}}, "INVALID_USAGE"),
        ({"usage": {"prompt_tokens": True}}, "INVALID_USAGE"),
        ({"usage": {}}, "INVALID_USAGE"),
        ({"choices": [None]}, "RESPONSE_SHAPE_UNEXPECTED"),
        ({"choices": [{"message": "oops"}]}, "RESPONSE_SHAPE_UNEXPECTED"),
        ({"choices": [{"message": {"content": "{}"}, "finish_reason": "length"}]}, "TRUNCATED"),
        (
            {"choices": [{"message": {"content": "{}"}, "finish_reason": "content_filter"}]},
            "UNEXPECTED_FINISH",
        ),
    ],
)
def test_chat_response_contract(change, error):
    provider = Obj(
        approval_id="A4", effective_model_identity="approved", rate_profile=Obj(max_request_bytes=32000)
    )
    ledger = []
    gateway = Obj(
        policy=Obj(providers={"DS-CHAT": provider}), record_usage=lambda _, i, o: ledger.append((i, o))
    )
    payload = {
        "model": "approved",
        "usage": {"prompt_tokens": 12, "completion_tokens": 18, "unknown": 99},
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
        **change,
    }
    reply = DeepSeekChatExtractor(gateway)._read(
        Obj(status=200, body=json.dumps(payload), decision=Obj(provider=provider))
    )
    assert reply.error == error
    assert reply.raw == (None if error else b"{}")
    assert "unknown" not in reply.usage
    if "usage" not in change:
        assert ledger == [(12, 18)]
