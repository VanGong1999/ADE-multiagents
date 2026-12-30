"""DeepSeek standalone OCR adapter (FR-33.4/33.5). Contract: UNVERIFIED.

The response shape follows the public guide - ``page_count``, zero-based ``pages[].index``,
``pages[].finish_reason`` and optional rich-layout blocks in 0-1000 coordinates - but no real response has
been observed with the user's account, so every field is checked and anything unexpected degrades instead
of being trusted:

* keepalive newlines before the body are stripped; an error envelope inside HTTP 200 is a failure;
* page count, duplicate, missing and extra indices are checked against the local page manifest;
* ``finish_reason=length`` keeps the page as partial; any other unknown reason is malformed;
* boxes are converted with the manifest's pixel size only when every box is in range, well-formed and the
  block texts reproduce the page text; otherwise the page keeps its text with page-level localization;
* usage tokens are observed, not billed - billing units are the adapter's own call count.

Sending goes through the egress gateway (policy, lineage, kill switch, quota) and the invocation ledger:
a timeout or lost response is ``unknown_delivery`` and is never resent; 401/402 disable the route for the
account; every non-success falls back to the local engine with an explicit reason.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from omniocr.engines.base import EngineError, EngineProvider, EngineResult, PageInput, RawObservation

if TYPE_CHECKING:
    from omniocr.app_context import AppContext
    from omniocr.egress.gateway import EgressGateway
    from omniocr.pipeline.queue import Lease

CONTRACT = "UNVERIFIED"
PROVIDER_ID = "DS-OCR"
PATH_ID = "ocr"
PROMPT_ID = "ocr_page_v1"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
COORD_MAX = 1000.0
_MAGIC = {b"\x89PNG\r\n\x1a\n": ("image/png", "page.png"), b"\xff\xd8\xff": ("image/jpeg", "page.jpg")}

Outcome = Literal["ok", "partial", "provider_error", "malformed", "http_error", "page_mismatch", "too_large"]


class OcrRequestRejected(ValueError):
    pass


@dataclass(frozen=True)
class PageManifest:
    """The local page a provider page index must map to; coordinates convert with its pixel size."""

    index: int
    width_px: int
    height_px: int
    sha256: str


@dataclass
class OcrPage:
    index: int
    text: str
    finish_reason: str
    partial: bool
    localization: Literal["box", "page"]
    observations: list[RawObservation]
    issues: list[str] = field(default_factory=list)


@dataclass
class OcrOutcome:
    outcome: Outcome
    pages: list[OcrPage]
    usage_observed: dict[str, int] | None
    detail: str | None = None


def build_ocr_multipart(inputs: list[bytes], params: dict[str, Any]) -> tuple[bytes, str]:
    """One re-encoded PNG/JPEG page per request; nothing else is accepted, whatever the provider takes."""
    if len(inputs) != 1:
        raise OcrRequestRejected("exactly one page image per request")
    data = inputs[0]
    kind = next((v for magic, v in _MAGIC.items() if data.startswith(magic)), None)
    if kind is None:
        raise OcrRequestRejected("only re-encoded PNG or JPEG pages are sent")
    media, filename = kind
    purpose = params.get("purpose", "ocr")
    if purpose != "ocr":
        raise OcrRequestRejected("purpose")
    boundary = "omniocr-" + secrets.token_hex(12)
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\n{purpose}\r\n'.encode(),
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {media}\r\n\r\n"
        ).encode()
        + data
        + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _strict(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k}")
        out[k] = v
    return out


def _norm(text: str) -> str:
    return "".join(text.split())


def _boxes(page: dict[str, Any], text: str, m: PageManifest) -> tuple[list[RawObservation] | None, list[str]]:
    blocks = page.get("blocks")
    if blocks is None:
        return None, []
    if not isinstance(blocks, list) or not blocks:
        return None, ["blocks_malformed"]
    obs: list[RawObservation] = []
    for b in blocks:
        if not isinstance(b, dict) or not isinstance(b.get("text"), str):
            return None, ["block_malformed"]
        box = b.get("bbox")
        if (
            not isinstance(box, list)
            or len(box) != 4
            or not all(isinstance(v, int | float) and not isinstance(v, bool) for v in box)
        ):
            return None, ["box_shape"]
        x0, y0, x1, y1 = (float(v) for v in box)
        if not all(0.0 <= v <= COORD_MAX for v in (x0, y0, x1, y1)):
            return None, ["box_out_of_range"]
        if not (x0 < x1 and y0 < y1):
            return None, ["box_degenerate"]
        sx, sy = m.width_px / COORD_MAX, m.height_px / COORD_MAX
        poly = [(x0 * sx, y0 * sy), (x1 * sx, y0 * sy), (x1 * sx, y1 * sy), (x0 * sx, y1 * sy)]
        obs.append(RawObservation("block", b["text"], poly, [], None))
    if _norm("".join(o.text for o in obs)) != _norm(text):
        return None, ["box_text_misaligned"]
    return obs, []


def parse_ocr_response(
    status: int, body: bytes, manifests: list[PageManifest], max_bytes: int = MAX_RESPONSE_BYTES
) -> OcrOutcome:
    if len(body) > max_bytes:
        return OcrOutcome("too_large", [], None, "response exceeds limit")
    if status != 200:
        return OcrOutcome("http_error", [], None, f"status {status}")
    try:
        text = body.decode("utf-8").lstrip("\r\n \t")
        if not text:
            return OcrOutcome("malformed", [], None, "keepalive only")
        data = json.loads(text, object_pairs_hook=_strict)
    except (UnicodeDecodeError, ValueError):
        return OcrOutcome("malformed", [], None, "body is not strict JSON")
    if not isinstance(data, dict):
        return OcrOutcome("malformed", [], None, "body is not an object")
    if "error" in data:
        return OcrOutcome("provider_error", [], None, "error envelope in 200 response")
    raw_usage = data.get("usage")
    usage = (
        {k: int(v) for k, v in raw_usage.items() if isinstance(v, int) and not isinstance(v, bool)}
        if isinstance(raw_usage, dict)
        else None
    ) or None
    pages = data.get("pages")
    if not isinstance(pages, list) or not all(isinstance(p, dict) for p in pages):
        return OcrOutcome("malformed", [], usage, "pages missing")
    count = data.get("page_count")
    if not isinstance(count, int) or isinstance(count, bool) or count != len(pages):
        return OcrOutcome("page_mismatch", [], usage, "page_count disagrees with pages")
    idx = [p.get("index") for p in pages]
    if not all(isinstance(i, int) and not isinstance(i, bool) and i >= 0 for i in idx):
        return OcrOutcome("page_mismatch", [], usage, "indices must be zero-based integers")
    if len(set(idx)) != len(idx):
        return OcrOutcome("page_mismatch", [], usage, "duplicate page index")
    if set(idx) != set(range(len(manifests))):
        return OcrOutcome("page_mismatch", [], usage, "missing or extra pages")
    out: list[OcrPage] = []
    for p in sorted(pages, key=lambda p: int(p["index"])):
        m = manifests[int(p["index"])]
        ptext = p.get("text")
        finish = p.get("finish_reason")
        if not isinstance(ptext, str) or finish not in ("stop", "length"):
            return OcrOutcome("malformed", [], usage, f"page {p['index']} text or finish_reason")
        obs, issues = _boxes(p, ptext, m)
        loc: Literal["box", "page"] = "box" if obs else "page"
        if obs is None:
            obs = [RawObservation("page", ptext, None, [], None)] if ptext.strip() else []
        out.append(OcrPage(m.index, ptext, finish, finish == "length", loc, obs, issues))
    if [int(p["index"]) for p in pages] != sorted(idx):
        out[0].issues.append("pages_reordered")
    outcome: Outcome = "partial" if any(p.partial for p in out) else "ok"
    return OcrOutcome(outcome, out, usage)


@dataclass
class AdapterResult:
    source: Literal["deepseek_ocr", "fallback", "cancelled"]
    result: EngineResult | None
    outcome: str
    reason: str | None = None
    invocation_id: str | None = None
    usage_observed: dict[str, int] | None = None
    pages: list[OcrPage] = field(default_factory=list)


ROUTE_DISABLING = {401: "credential_rejected", 402: "insufficient_balance"}
CONTRACT_FAILURES = {400, 413, 422}
KNOWN_TRANSIENT = {429, 503}
NOT_SENT = {"egress transport is not configured", "https only"}
CONTRACT_PREFIXES = ("HTTP_400", "HTTP_413", "HTTP_422", "OCR_MALFORMED", "OCR_PAGE_MISMATCH")


class DeepSeekOcrAdapter:
    """Sends one page through the egress gateway under the invocation ledger; falls back locally."""

    engine_id = PROVIDER_ID

    def __init__(self, ctx: AppContext, gateway: EgressGateway, fallback: EngineProvider) -> None:
        from omniocr.pipeline.invocations import InvocationLedger
        from omniocr.pipeline.kill_switch import KillSwitches

        self.ctx = ctx
        self.gateway = gateway
        self.fallback = fallback
        self.ledger = InvocationLedger(ctx.db)
        self.kill = KillSwitches(ctx.db)

    def _fallback(self, page: PageInput, outcome: str, reason: str, inv: str | None) -> AdapterResult:
        try:
            res = self.fallback.recognize(page, 30.0)
        except EngineError as exc:
            return AdapterResult("fallback", None, outcome, f"{reason};fallback:{exc.code.value}", inv)
        return AdapterResult("fallback", res, outcome, reason, inv)

    def recognize(
        self, lease: Lease, artifact_id: str, manifest: PageManifest, page: PageInput
    ) -> AdapterResult:
        from omniocr.egress.gateway import EgressDenied, UnknownDelivery
        from omniocr.egress.policy import EgressRequest
        from omniocr.egress.transport import TransportError
        from omniocr.pipeline.invocations import request_fingerprint, work_key
        from omniocr.storage.repo import Repo

        key = work_key(
            lease.scope, lease.job_id, lease.node_id, f"ocr:{manifest.index}:{PROVIDER_ID}", manifest.sha256
        )
        fp = request_fingerprint("ocr.recognize", PROVIDER_ID, None, {"purpose": "ocr", "contract": CONTRACT})
        prior = [r for r in self.ledger.rows(lease.scope, lease.job_id) if r.work_key == key]
        if any(r.request_fp == fp and (r.reason or "").startswith(CONTRACT_PREFIXES) for r in prior):
            return self._fallback(page, "contract_failed", "CONTRACT_FAILED_NOT_RESENT", None)
        begin = self.ledger.begin(
            lease, key=key, request_fp=fp, tool="ocr.recognize", provider=PROVIDER_ID, delivery="remote"
        )
        inv = begin.invocation_id
        if begin.blocked == "CANCELLED_BEFORE_SEND":
            return AdapterResult("cancelled", None, "cancelled", begin.blocked, inv)
        if begin.blocked:
            reason = "UNKNOWN_DELIVERY_PENDING" if begin.blocked == "UNKNOWN_DELIVERY" else begin.blocked
            return self._fallback(page, "blocked", reason, inv)
        if begin.reuse_artifact_id:
            with self.ctx.db.tenant_session(lease.scope) as s:
                _, body = self.ctx.store.read(
                    Repo(s, lease.scope), begin.reuse_artifact_id, include_hidden=True
                )
            return self._accept(
                lease, inv, parse_ocr_response(200, body, [manifest]), body, reused=True, page=page
            )
        if self.ledger.fenced(lease):
            return AdapterResult("cancelled", None, "cancelled", "CANCELLED_BEFORE_SEND", inv)
        wire = hashlib.sha256(f"{manifest.sha256}|{fp}".encode()).hexdigest()
        self.ledger.sent(lease, inv, wire, [artifact_id])
        req = EgressRequest(PROVIDER_ID, PATH_ID, PROMPT_ID, (artifact_id,), {"purpose": "ocr"})
        try:
            resp = self.gateway.call(lease.scope, req, build_ocr_multipart)
        except UnknownDelivery:
            self.ledger.unknown(lease, inv, "UNKNOWN_DELIVERY:timeout", 1)
            return self._fallback(page, "unknown_delivery", "UNKNOWN_DELIVERY", inv)
        except EgressDenied as exc:
            self.ledger.failed(lease, inv, f"EGRESS_DENIED:{exc.reasons[0]}", 0)
            return self._fallback(page, "denied", f"EGRESS_DENIED:{exc.reasons[0]}", inv)
        except OcrRequestRejected as exc:
            self.ledger.failed(lease, inv, "REQUEST_REJECTED_LOCALLY", 0)
            return self._fallback(page, "rejected", f"REQUEST_REJECTED_LOCALLY:{exc}", inv)
        except TransportError as exc:
            if str(exc) in NOT_SENT:
                self.ledger.failed(lease, inv, "TRANSPORT_NOT_SENT", 0)
                return self._fallback(page, "not_sent", "TRANSPORT_NOT_SENT", inv)
            self.ledger.unknown(lease, inv, "UNKNOWN_DELIVERY:transport", 1)
            return self._fallback(page, "unknown_delivery", "UNKNOWN_DELIVERY", inv)
        if resp.status in ROUTE_DISABLING:
            why = ROUTE_DISABLING[resp.status]
            self.kill.engage("egress", PROVIDER_ID, why, "system:deepseek-ocr")
            self.ledger.failed(lease, inv, f"ROUTE_DISABLED:{why}", 0)
            return self._fallback(page, "route_disabled", f"ROUTE_DISABLED:{why}", inv)
        if resp.status >= 500 and resp.status not in KNOWN_TRANSIENT:
            self.ledger.unknown(lease, inv, f"UNKNOWN_DELIVERY:http_{resp.status}", 1)
            return self._fallback(page, "unknown_delivery", "UNKNOWN_DELIVERY", inv)
        if resp.status in CONTRACT_FAILURES or resp.status in KNOWN_TRANSIENT:
            self.ledger.failed(
                lease, inv, f"HTTP_{resp.status}", 1 if resp.status in CONTRACT_FAILURES else 0
            )
            return self._fallback(page, "http_error", f"HTTP_{resp.status}", inv)
        return self._accept(
            lease, inv, parse_ocr_response(resp.status, resp.body, [manifest]), resp.body, False, page
        )

    def _accept(
        self, lease: Lease, inv: str, out: OcrOutcome, body: bytes, reused: bool, page: PageInput
    ) -> AdapterResult:
        from omniocr.storage.repo import Repo

        if out.outcome not in ("ok", "partial"):
            if not reused:
                self.ledger.failed(lease, inv, f"OCR_{out.outcome.upper()}", 1)
            return self._fallback(page, out.outcome, f"OCR_{out.outcome.upper()}", inv)
        if not reused:
            with self.ctx.db.tenant_session(lease.scope) as s:
                art = self.ctx.store.put_bytes(
                    Repo(s, lease.scope),
                    body,
                    kind="engine_raw",
                    media_type="application/json",
                    job_id=lease.job_id,
                    visible=False,
                )
            self.ledger.succeeded(lease, inv, art.id, 1)
        obs = [o for p in out.pages for o in p.observations]
        result = EngineResult(
            PROVIDER_ID,
            None,
            obs,
            body,
            "application/json",
            "page",
            model=None,
            backend="deepseek_standalone_ocr",
            lineage="deepseek",
        )
        return AdapterResult("deepseek_ocr", result, out.outcome, None, inv, out.usage_observed, out.pages)
