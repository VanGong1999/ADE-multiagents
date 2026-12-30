import errno
import hashlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from omniocr.cli import models

URL = "https://example.invalid/asset"
DATA = b"x" * 65536 + b"rest"
DIGEST = hashlib.sha256(DATA).hexdigest()


def fetch(root: Path, client: httpx.Client) -> None:
    models._asset(root / "model", client, URL, len(DATA), DIGEST)


class Interrupted(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield DATA[:65536]
        raise httpx.ReadTimeout("interrupted")


@pytest.mark.parametrize("supports_range", [True, False])
def test_resume(tmp_path: Path, supports_range: bool) -> None:
    requests = []

    def route(request: httpx.Request) -> httpx.Response:
        requests.append(request.headers.get("Range"))
        assert request.headers["accept-encoding"] == "identity"
        if len(requests) == 1:
            return httpx.Response(200, stream=Interrupted())
        if supports_range:
            return httpx.Response(206, headers={"Content-Range": "bytes 65536-65539/65540"}, content=b"rest")
        return httpx.Response(200, content=DATA)

    with httpx.Client(transport=httpx.MockTransport(route)) as client:
        with pytest.raises(httpx.ReadTimeout):
            fetch(tmp_path, client)
        assert not (tmp_path / "model").exists()
        assert next(tmp_path.glob("*.part")).read_bytes() == DATA[:65536]
        fetch(tmp_path, client)
        fetch(tmp_path, client)
    assert requests == [None, "bytes=65536-"]
    assert list(tmp_path.iterdir()) == [tmp_path / "model"]
    assert (tmp_path / "model").read_bytes() == DATA


def test_reject_wrong_range_and_changed_payload(tmp_path: Path) -> None:
    part = tmp_path / f".model.{DIGEST[:16]}.part"
    part.write_bytes(DATA[:65536])
    for start, reason in [(0, "range"), (65536, "checksum")]:
        reply = httpx.Response(206, headers={"Content-Range": f"bytes {start}-65539/65540"}, content=b"fail")
        with (
            httpx.Client(transport=httpx.MockTransport(lambda _: reply)) as client,
            pytest.raises(ValueError, match=reason),
        ):
            fetch(tmp_path, client)
        assert not (tmp_path / "model").exists()
        assert part.exists() == (start == 0)


def test_completed_partial_on_drive_without_hardlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*args: object) -> None:
        raise OSError(errno.ENOTSUP, "no links")

    monkeypatch.setattr(os, "link", unavailable)
    part = tmp_path / f".model.{DIGEST[:16]}.part"
    part.write_bytes(DATA)
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("already downloaded"))) as client:
        fetch(tmp_path, client)
        assert not part.exists()
        assert (tmp_path / "model").read_bytes() == DATA
        (tmp_path / "model").write_bytes(b"unrelated")
        with pytest.raises(ValueError, match="model"):
            fetch(tmp_path, client)
        assert (tmp_path / "model").read_bytes() == b"unrelated"


@pytest.mark.parametrize("link", ["symbolic", "hard"])
def test_partial_cannot_overwrite_other_file(tmp_path: Path, link: str) -> None:
    part = tmp_path / f".model.{DIGEST[:16]}.part"
    existing = tmp_path / "original"
    existing.write_bytes(b"preserve")
    if link == "symbolic":
        part.symlink_to(existing)
    else:
        part.hardlink_to(existing)
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("unsafe"))) as client,
        pytest.raises((ValueError, OSError)),
    ):
        fetch(tmp_path, client)
    assert existing.read_bytes() == b"preserve"


@pytest.mark.parametrize("extra", [[], ["--mineru4"]])
def test_check_never_creates_or_connects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    missing = tmp_path / "missing"
    monkeypatch.setattr(sys, "argv", ["omniocr-models", str(missing), "--check", *extra])
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("unexpected network client"))
    with pytest.raises(SystemExit) as err:
        models.main()
    assert err.value.code == 2
    assert not missing.exists()


def test_full_drive_publish_failure_can_retry_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_space(*args: object) -> None:
        raise OSError(errno.ENOSPC, "disk full")

    with (
        monkeypatch.context() as patch,
        httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=DATA))) as client,
    ):
        patch.setattr(os, "link", no_space)
        with pytest.raises(OSError, match="disk full"):
            fetch(tmp_path, client)
    assert not (tmp_path / "model").exists()
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("already verified"))) as client:
        fetch(tmp_path, client)
    assert (tmp_path / "model").read_bytes() == DATA


def test_reject_stream_beyond_pinned_size(tmp_path: Path) -> None:
    class Oversized(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield DATA
            yield b"!"

    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Oversized()))
        ) as client,
        pytest.raises(ValueError, match="Oversize"),
    ):
        fetch(tmp_path, client)
    assert not list(tmp_path.iterdir())


def test_progress_includes_resume_offset_and_completion(tmp_path, capsys):
    data = b"x" * 1048576
    digest = hashlib.sha256(data).hexdigest()
    (tmp_path / f".model.{digest[:16]}.part").write_bytes(data[:524288])
    reply = httpx.Response(
        206, headers={"Content-Range": "bytes 524288-1048575/1048576"}, content=data[524288:]
    )
    with httpx.Client(transport=httpx.MockTransport(lambda _: reply)) as client:
        for _ in range(2):
            models._asset(tmp_path / "model", client, URL, len(data), digest)
    log = capsys.readouterr().err.splitlines()
    assert log[0].startswith("model · 50%")
    assert 4 < len(log) < 24
    assert log[-3:] == [
        "model · 100% · 1,048,576/1,048,576 bytes",
        "Verified · model",
        "Verified locally · model",
    ]
