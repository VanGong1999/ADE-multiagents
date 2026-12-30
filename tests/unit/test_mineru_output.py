import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from omniocr.engines import mineru_output as output

ENDPOINT = "http://127.0.0.1:19101/file_parse"


@pytest.mark.parametrize("declared", [None, "1000", 0, True, -1])
def test_no_implicit_permission(tmp_path, monkeypatch, declared):
    monkeypatch.setattr(output, "_listener_owners", lambda _: pytest.fail("unverified writer"))
    with pytest.raises(output.UnsafeMinerUOutput):
        output.require_safe_output(SimpleNamespace(mineru_direct_writer_uid=declared), ENDPOINT, tmp_path)


@pytest.mark.parametrize(
    "scenario", ["safe", "wildcard", "symlink", "shared", "denied", "missing", "malformed"]
)
def test_direct_private_output_only(tmp_path, monkeypatch, scenario):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    uid = os.geteuid()
    permit = SimpleNamespace(mineru_direct_writer_uid=uid)
    host = "0100007F" if sys.byteorder == "little" else "7F000001"
    if scenario == "wildcard":
        host = "00000000"
    if scenario == "shared":
        private.chmod(0o755)
    if scenario == "symlink":
        (tmp_path / "link").symlink_to(private)
        private = tmp_path / "link"

    def table(self, **kwargs):
        assert str(self) == "/proc/net/tcp"
        if scenario == "denied":
            raise PermissionError()
        owner = "?" if scenario == "malformed" else uid
        return io.StringIO(
            "" if scenario == "missing" else f"0: {host}:{19101:04X} remote 0A x x x {owner} 0 123\n"
        )

    monkeypatch.setattr(Path, "open", table)
    if scenario == "safe" and uid:
        output.require_safe_output(permit, ENDPOINT, private)
    else:
        with pytest.raises(output.UnsafeMinerUOutput):
            output.require_safe_output(permit, ENDPOINT, private)
