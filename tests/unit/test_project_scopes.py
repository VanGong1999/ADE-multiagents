import os
from pathlib import Path

import pytest
from tools.local_ocr import local_scope


@pytest.mark.parametrize("name", ["../grant", "other/path", "/tmp/other", "...", "hidden.key", "x" * 65])
def test_private_scope_rejects_path(tmp_path, name):
    with pytest.raises(SystemExit):
        local_scope(tmp_path, Path(name))


@pytest.mark.parametrize("kind", ["folder", "permit", "ledger", "hardlink"])
def test_scope_never_follows_external_entry(tmp_path, kind):
    local = local_scope(tmp_path, Path("review-01"))
    assert local == tmp_path / "scopes/review-01"
    other = tmp_path / "external"
    other.write_text("original")
    if kind == "folder":
        local.symlink_to(tmp_path)
    else:
        local.mkdir(mode=0o700)
        if kind == "hardlink":
            os.link(other, local / "calls")
        else:
            (local / ("permit.json" if kind == "permit" else "calls")).symlink_to(other)
    with pytest.raises(SystemExit):
        local_scope(tmp_path, Path("review-01"))
    assert other.read_text() == "original"
