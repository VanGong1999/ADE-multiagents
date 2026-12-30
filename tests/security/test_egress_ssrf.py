"""NFR-03 egress transport: https only, no redirects, environment proxies ignored, and every resolved
destination must be public; the socket connects to the checked address (no DNS rebinding window).
Offline: the resolver and connector are injected, no packet leaves the host."""

from __future__ import annotations

import socket
from typing import Any

import pytest

from omniocr.egress.transport import TransportError, UrllibTransport, _NoRedirect, public_address

pytestmark = pytest.mark.security


class _Net:
    def __init__(self, *answers: list[str]) -> None:
        self.answers = list(answers)
        self.resolved: list[str] = []
        self.connected: list[tuple[str, int]] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        self.resolved.append(host)
        ips = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        fam = socket.AF_INET6
        return [(fam if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]

    def connect(self, address: tuple[str, int], *_: Any) -> socket.socket:
        self.connected.append(address)
        raise ConnectionRefusedError("offline test")


def _send(net: _Net, url: str = "https://api.example.com/v1/x") -> TransportError:
    t = UrllibTransport(resolver=net.resolve, connector=net.connect)
    with pytest.raises(TransportError) as exc:
        t.send(url, {}, b"{}", 2.0)
    return exc.value


@pytest.mark.parametrize(
    "ips",
    [
        ["169.254.169.254"],
        ["127.0.0.1"],
        ["10.1.2.3"],
        ["172.16.5.4"],
        ["192.168.0.10"],
        ["100.64.0.1"],
        ["0.0.0.0"],
        ["::1"],
        ["fd00::1"],
        ["fe80::1%eth0"],
        ["::ffff:10.0.0.1"],
        ["224.0.0.1"],
        ["93.184.216.34", "10.0.0.5"],
    ],
)
def test_non_public_destinations_are_refused_before_connecting(ips: list[str]) -> None:
    net = _Net(ips)
    assert str(_send(net)) == "DESTINATION_NOT_PUBLIC"
    assert net.connected == []


def test_public_destination_connects_to_the_checked_address_once() -> None:
    net = _Net(["93.184.216.34"], ["169.254.169.254"])
    err = _send(net)
    assert str(err) == "ConnectionRefusedError"
    assert net.resolved == ["api.example.com"]
    assert net.connected == [("93.184.216.34", 443)]


def test_environment_proxy_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://10.9.9.9:3128")
    monkeypatch.setenv("https_proxy", "http://10.9.9.9:3128")
    net = _Net(["93.184.216.34"])
    _send(net)
    assert net.resolved == ["api.example.com"] and net.connected == [("93.184.216.34", 443)]


def test_plain_http_and_other_methods_are_refused() -> None:
    net = _Net(["93.184.216.34"])
    assert str(_send(net, "http://api.example.com/v1/x")) == "https only"
    t = UrllibTransport(resolver=net.resolve, connector=net.connect)
    with pytest.raises(TransportError, match="method"):
        t.send("https://api.example.com/v1/x", {}, b"", 1.0, method="PUT")
    assert net.resolved == []


def test_redirects_are_refused() -> None:
    with pytest.raises(TransportError, match="redirect"):
        _NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://169.254.169.254/")


def test_public_address_classification() -> None:
    assert public_address("8.8.8.8") and public_address("2606:4700:4700::1111")
    assert not public_address("::ffff:127.0.0.1") and not public_address("100.127.255.255")
