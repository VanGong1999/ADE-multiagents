"""HTTPS transport for approved egress: no redirects, bounded response, no proxies from the environment.

The destination is resolved at connect time and every resolved address must be public (no loopback,
private, link-local/metadata, CGNAT, multicast, reserved or IPv4-mapped internal addresses); the socket
connects to the address that was checked, while TLS still verifies the original host name, so a DNS
answer cannot be swapped between the check and the connection."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

Resolver = Callable[..., list[tuple[Any, ...]]]
Connector = Callable[..., socket.socket]
CGNAT = ipaddress.ip_network("100.64.0.0/10")


class TransportTimeout(RuntimeError):
    pass


class TransportError(RuntimeError):
    pass


@dataclass(frozen=True)
class TransportResponse:
    status: int
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)


class Transport(Protocol):
    def send(self, url: str, headers: dict[str, str], body: bytes, timeout_s: float) -> TransportResponse: ...


def public_address(addr: str) -> bool:
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT:
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


def _guarded_create(resolver: Resolver, connector: Connector) -> Callable[..., socket.socket]:
    def create(address: tuple[str, int], timeout: Any = None, source_address: Any = None) -> socket.socket:
        host, port = address
        try:
            infos = resolver(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise TransportError("DNS_FAILED") from exc
        addrs = [info[4][0] for info in infos]
        if not addrs or not all(public_address(a) for a in addrs):
            raise TransportError("DESTINATION_NOT_PUBLIC")
        return connector((addrs[0], port), timeout, source_address)

    return create


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        raise TransportError("redirects are refused")


class _GuardedHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, resolver: Resolver, connector: Connector) -> None:
        super().__init__()
        self._create = _guarded_create(resolver, connector)

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        create = self._create

        class Conn(http.client.HTTPSConnection):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                self._create_connection = create

        return self.do_open(Conn, req, context=self._context)  # type: ignore[attr-defined]


class UrllibTransport:
    def __init__(
        self,
        max_response_bytes: int = 8 * 1024 * 1024,
        resolver: Resolver = socket.getaddrinfo,
        connector: Connector = socket.create_connection,
    ) -> None:
        self.max_response_bytes = max_response_bytes
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect(), _GuardedHTTPS(resolver, connector)
        )

    def send(
        self, url: str, headers: dict[str, str], body: bytes, timeout_s: float, method: str = "POST"
    ) -> TransportResponse:
        if urlsplit(url).scheme != "https":
            raise TransportError("https only")
        if method not in ("GET", "POST"):
            raise TransportError("method not allowed")
        req = urllib.request.Request(  # noqa: S310
            url, data=body if method == "POST" else None, headers=headers, method=method
        )
        try:
            with self._opener.open(req, timeout=timeout_s) as resp:
                data = resp.read(self.max_response_bytes + 1)
                status = resp.status
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
        except urllib.error.HTTPError as exc:
            data = exc.read(self.max_response_bytes + 1)
            status, hdrs = exc.code, {k.lower(): v for k, v in exc.headers.items()}
        except TimeoutError as exc:
            raise TransportTimeout(str(exc)) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise TransportTimeout(str(exc.reason)) from exc
            if isinstance(exc.reason, TransportError):
                raise exc.reason from exc
            raise TransportError(type(exc.reason).__name__) from exc
        if len(data) > self.max_response_bytes:
            raise TransportError("response exceeds limit")
        return TransportResponse(status, data, hdrs)


class RefuseTransport:
    """Default transport when egress is not approved: any call is a programming error."""

    def send(self, url: str, headers: dict[str, str], body: bytes, timeout_s: float) -> TransportResponse:
        raise TransportError("egress transport is not configured")
