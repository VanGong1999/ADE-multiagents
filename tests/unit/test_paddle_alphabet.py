import hashlib

import pytest
import yaml

from omniocr.engines import paddle_mobile


@pytest.mark.parametrize("use_c", [False, True])
def test_mobile_dictionary_preserves_ctc_indices_and_verifies_first(tmp_path, monkeypatch, use_c):
    if not use_c:
        monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    elif not hasattr(yaml, "CSafeLoader"):
        pytest.skip("PyYAML built without libyaml")
    path = tmp_path / "rec.yml"
    data = "PostProcess:\n  character_dict: ['收', '款', '0', ':', '，', '0']\n".encode()
    path.write_bytes(data)
    monkeypatch.setitem(paddle_mobile.FILES, "rec.yml", hashlib.sha256(data).hexdigest())
    expected = ["", "收", "款", "0", ":", "，", "0", " "]
    assert paddle_mobile._alphabet(tmp_path) == expected
    path.write_bytes(b"PostProcess: {}")
    with pytest.raises(ValueError, match="Invalid PP-OCRv5"):
        paddle_mobile._alphabet(tmp_path)


def test_mobile_dictionary_rejects_nonstandard_tags(tmp_path, monkeypatch):
    data = b"PostProcess: {character_dict: !!python/tuple [one, two]}"
    (tmp_path / "rec.yml").write_bytes(data)
    monkeypatch.setitem(paddle_mobile.FILES, "rec.yml", hashlib.sha256(data).hexdigest())
    with pytest.raises(yaml.YAMLError):
        paddle_mobile._alphabet(tmp_path)


def test_pinned_index_preserves_spaces_quotes_and_multi_codepoint_symbols(tmp_path, monkeypatch):
    import json
    from unittest.mock import Mock

    data = "PostProcess:\n  character_dict:\n  - 　\n  - '0'\n  - ''''\n  - 🇨🇳\n  - '0'\n".encode()
    items = yaml.safe_load(data)["PostProcess"]["character_dict"]
    canonical = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()
    (tmp_path / "rec.yml").write_bytes(data)
    monkeypatch.setitem(paddle_mobile.FILES, "rec.yml", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(paddle_mobile, "_INDEX_SHA256", hashlib.sha256(canonical).hexdigest())
    loader = Mock(wraps=yaml.load)
    monkeypatch.setattr(yaml, "load", loader)
    assert paddle_mobile._alphabet(tmp_path) == ["", "　", "0", "'", "🇨🇳", "0", " "]
    loader.assert_not_called()
    # A new file hash alone cannot opt a different index into the fast path.
    monkeypatch.setattr(paddle_mobile, "_INDEX_SHA256", "0" * 64)
    assert paddle_mobile._alphabet(tmp_path) == ["", *items, " "]
    loader.assert_called_once()
