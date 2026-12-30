"""Server-only GLM cross-check for individually pinned PDF pages on loopback."""

import asyncio
import fcntl
import hashlib
import os
import re
import struct
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omniocr.domain.regional import MAX_BAND_HEIGHT, MAX_BAND_PIXELS
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
from omniocr.engines.glm import MAX_BYTES, GLMProvider, parse_transcription, request_body
from omniocr.engines.paired_local import _memory_available
from omniocr.intake.sandbox import SandboxError, run_worker

# Full page PNGs are local-only in band mode. The renderer also enforces
# 25 MP. The outbound image and response retain GLM's smaller byte ceiling.
MAX_LOCAL_RENDER_BYTES = 100 * 1024 * 1024


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    scope: Literal["internal:glm-ocr:single-raster-v1", "internal:glm-ocr:mixed-raster-v2"]
    dpi: Literal[200, 250, 300] = 200
    price_bands: bool = False
    date_bands: bool = False
    # A mixed grant must enumerate the pages allowed to leave as whole images.
    # The remainder may only be used by the two bounded regional policies.
    whole_pages: dict[str, list[str]] = Field(default_factory=dict)
    port: int = Field(ge=1024, le=65535)
    starts: int
    expires: int
    pages: dict[str, dict[str, str]] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_scope(self) -> "Grant":
        if not 0 < self.expires - self.starts <= 7200 or self.limit > 200:
            raise ValueError("invalid scope")
        if self.scope == "internal:glm-ocr:mixed-raster-v2":
            if not (self.price_bands and self.date_bands and self.whole_pages):
                raise ValueError("invalid mixed scope")
            if sum(map(len, self.whole_pages.values())) >= self.limit:
                raise ValueError("mixed scope requires a regional page")
            for source, allowed in self.whole_pages.items():
                if (
                    not allowed
                    or len(set(allowed)) != len(allowed)
                    or not set(allowed) <= self.pages.get(source, {}).keys()
                ):
                    raise ValueError("unknown or duplicated full page")
        elif self.whole_pages:
            raise ValueError("unexpected full page list")
        for source, rows in self.pages.items():
            if not rows or not re.fullmatch("[a-f0-9]{64}", source):
                raise ValueError("invalid source")
            for index, digest in rows.items():
                if not re.fullmatch(r"0|[1-9][0-9]?|1[0-9]{2}", index) or not re.fullmatch(
                    "[a-f0-9]{64}", digest
                ):
                    raise ValueError("invalid page binding")
        return self

    @property
    def limit(self) -> int:
        return sum(len(rows) for rows in self.pages.values())


def create_scope(
    folder: Path,
    files: list[Path],
    port: int,
    indices: list[int],
    minutes: int,
    *,
    price_bands: bool = False,
    date_bands: bool = False,
    oversize_bands: bool = False,
    dpi: Literal[200, 250, 300] = 200,
) -> Grant:
    """Only a local server operator can create the scope. Never accept paths from a job."""
    if type(dpi) is not int or dpi not in (200, 250, 300):
        raise ValueError("invalid raster resolution")
    if not 1 <= len(files) <= 20 or not 1 <= minutes <= 120 or not 1024 <= port <= 65535:
        raise ValueError("invalid limits")
    if len(set(indices)) != len(indices) or any(i < 0 or i >= 200 for i in indices):
        raise ValueError("invalid page selection")
    if oversize_bands and (price_bands or date_bands):
        raise ValueError("oversize policy cannot widen a regional-only grant")
    regional = price_bands or date_bands
    whole: dict[str, list[str]] = {}
    oversized = 0
    pages: dict[str, dict[str, str]] = {}
    with tempfile.TemporaryDirectory() as work:
        pdf, png = Path(work) / "source.pdf", Path(work) / "render.png"
        for path in files:
            if not path.is_file() or path.stat().st_size > 104857600:
                raise ValueError("expected a PDF")
            with path.open("rb") as stream:
                data = stream.read(104857601)
            if len(data) > 104857600 or not data.startswith(b"%PDF-"):
                raise ValueError("expected a PDF")
            source = hashlib.sha256(data).hexdigest()
            if source in pages:
                continue
            pdf.write_bytes(data)
            count = len(run_worker(["inspect", str(pdf), "application/pdf"])["pages"])
            selected = indices or list(range(count))
            if (
                count > 200
                or not selected
                or max(selected) >= count
                or sum(map(len, pages.values())) + len(selected) > 200
            ):
                raise ValueError("invalid PDF page scope")
            pages[source] = {}
            for index in selected:
                run_worker(
                    ["render", str(pdf), "application/pdf", str(index), str(dpi), "25000000", str(png)]
                )
                size = png.stat().st_size
                if size > MAX_LOCAL_RENDER_BYTES:
                    raise ValueError("render exceeds local limit")
                if oversize_bands:
                    if size > MAX_BYTES:
                        oversized += 1
                    else:
                        whole.setdefault(source, []).append(str(index))
                elif size > MAX_BYTES and not regional:
                    raise ValueError("render exceeds GLM input limit")
                with png.open("rb") as image:
                    pages[source][str(index)] = hashlib.file_digest(image, "sha256").hexdigest()
    now = datetime.now(UTC)
    mixed = bool(oversized and whole)
    grant = Grant(
        scope="internal:glm-ocr:mixed-raster-v2" if mixed else "internal:glm-ocr:single-raster-v1",
        whole_pages=whole if mixed else {},
        price_bands=price_bands or bool(oversized),
        date_bands=date_bands or bool(oversized),
        dpi=dpi,
        port=port,
        starts=int(now.timestamp()),
        expires=int((now + timedelta(minutes=minutes)).timestamp()),
        pages=pages,
    )
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Keep single-policy grants readable by strict v1 workers.
    payload = grant.model_dump_json(exclude=None if mixed else {"whole_pages"})
    (folder / "permit.json").write_text(payload)
    return grant


def _deny(*args: Any) -> bytes:
    raise EngineError(EngineErrorCode.DISABLED)


class ContractGLM(GLMProvider):
    """One serialized slot per authorized page. Never replay uncertain delivery."""

    def __init__(self, folder: Path):
        self.folder = folder.resolve(strict=True)
        if self.folder.stat().st_mode & 0o077 or self.folder.stat().st_uid != os.getuid():
            raise ValueError("private server directory required")
        self.path = self.folder / "permit.json"
        self.grant = Grant.model_validate_json(self.path.read_bytes())
        self.stop = self.folder / "disabled"
        self.ledger = self.folder / "calls"
        super().__init__(_deny, {source: "scoped" for source in self.grant.pages}, self.active, live=True)

    def active(self) -> bool:
        now = datetime.now(UTC).timestamp()
        try:
            return (
                not self.stop.exists()
                and self.grant.starts <= now < self.grant.expires
                and Grant.model_validate_json(self.path.read_bytes()) == self.grant
                and (not self.ledger.exists() or self.ledger.stat().st_size < 65 * self.grant.limit)
            )
        except (OSError, ValueError):
            return False

    def _whole_page(self, index: int, source: str) -> bool:
        if self.grant.scope == "internal:glm-ocr:mixed-raster-v2":
            return str(index) in self.grant.whole_pages.get(source, [])
        return not (self.grant.price_bands or self.grant.date_bands)

    def permits_input(self, index: int, source: str, raster: str) -> bool:
        return self._whole_page(index, source) and self._has_raster(index, source, raster)

    def _has_raster(self, index: int, source: str, raster: str) -> bool:
        return self.active() and self.grant.pages.get(source, {}).get(str(index)) == raster

    def permits_band(self, index: int, source: str, raster: str) -> bool:
        return (
            self.grant.price_bands
            and not self._whole_page(index, source)
            and self._has_raster(index, source, raster)
        )

    def permits_date_band(self, index: int, source: str, raster: str) -> bool:
        return (
            self.grant.date_bands
            and not self._whole_page(index, source)
            and self._has_raster(index, source, raster)
        )

    def regional_blocker(self, page: PageInput, raster: str, size: int, *, signing: bool) -> str | None:
        permits = self.permits_date_band if signing else self.permits_band
        if not permits(page.page_index, page.source_sha256, raster):
            return "ENGINE_DISABLED"
        if (
            page.width_px * page.height_px > MAX_BAND_PIXELS
            or page.height_px > MAX_BAND_HEIGHT
            or size > MAX_BYTES
        ):
            return "region_size"
        if not _memory_available():
            return "region_memory"
        return None

    def recognize_date_band(self, page: PageInput, source_png: bytes, timeout_s: float) -> EngineResult:
        return self._recognize_band(page, source_png, timeout_s, signing=True)

    def recognize_band(self, page: PageInput, source_png: bytes, timeout_s: float) -> EngineResult:
        return self._recognize_band(page, source_png, timeout_s, signing=False)

    def _recognize_band(
        self, page: PageInput, source_png: bytes, timeout_s: float, *, signing: bool
    ) -> EngineResult:
        """Reproduce the crop from the pinned original, never trust caller-supplied pixels."""
        if len(source_png) > MAX_LOCAL_RENDER_BYTES:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        digest = hashlib.sha256(source_png).hexdigest()
        permits = self.permits_date_band if signing else self.permits_band
        if (
            not permits(page.page_index, page.source_sha256, digest)
            or not page.roi
            or not page.page_size
            or page.layout != "page"
            or page.input_variant != "original"
            or page.dpi != self.grant.dpi
            or not timeout_s > 0
        ):
            raise EngineError(EngineErrorCode.DISABLED)
        left, top, right, bottom = page.roi
        if (
            len(source_png) < 24
            or struct.unpack(">II", source_png[16:24]) != page.page_size
            or left != 0
            or right != page.page_size[0]
            or not 0 <= top < bottom <= page.page_size[1]
            or bottom - top > MAX_BAND_HEIGHT
            or right * (bottom - top) > MAX_BAND_PIXELS
            or bottom - top >= page.page_size[1]
            or (page.width_px, page.height_px) != (right, bottom - top)
        ):
            raise EngineError(EngineErrorCode.DISABLED)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "p.png"
                dst = Path(tmp) / "r.png"
                src.write_bytes(source_png)
                run_worker(["crop", str(src), *(str(v) for v in page.roi), "none", "25000000", str(dst)])
                with dst.open("rb") as image:
                    png = image.read(MAX_BYTES + 1)
                with page.image_path.open("rb") as f:
                    if len(png) > MAX_BYTES or f.read(MAX_BYTES + 1) != png:
                        raise EngineError(EngineErrorCode.DISABLED)
        except (SandboxError, OSError) as exc:
            raise EngineError(EngineErrorCode.DISABLED) from exc
        return self._send(page, png, digest, timeout_s)

    async def _post(self, png: bytes, seconds: float) -> bytes:
        endpoint = f"http://127.0.0.1:{self.grant.port}/v1/chat/completions"
        async with (
            asyncio.timeout(seconds),
            httpx.AsyncClient(timeout=seconds, trust_env=False, follow_redirects=False) as client,
            client.stream("POST", endpoint, json=request_body(png)) as response,
        ):
            if response.status_code != 200:
                raise EngineError(
                    EngineErrorCode.RATE_LIMITED if response.status_code == 429 else EngineErrorCode.BUSINESS
                )
            data = bytearray()
            async for block in response.aiter_bytes(65536):
                if len(data) + len(block) > MAX_BYTES:
                    raise EngineError(EngineErrorCode.TRUNCATED)
                data.extend(block)
            return bytes(data)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if (
            page.dpi != self.grant.dpi
            or page.roi
            or page.layout != "page"
            or page.input_variant != "original"
            or not timeout_s > 0
            or not self.active()
        ):
            raise EngineError(EngineErrorCode.DISABLED)
        with page.image_path.open("rb") as f:
            png = f.read(MAX_BYTES + 1)
        if len(png) > MAX_BYTES:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        digest = hashlib.sha256(png).hexdigest()
        if not self.permits_input(page.page_index, page.source_sha256, digest):
            raise EngineError(EngineErrorCode.DISABLED)
        return self._send(page, png, digest, timeout_s)

    def _send(self, page: PageInput, png: bytes, digest: str, timeout_s: float) -> EngineResult:
        slot = hashlib.sha256(f"{page.source_sha256}/{page.page_index}/{digest}".encode()).hexdigest()
        with self.ledger.open("a+") as log:
            try:
                fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise EngineError(EngineErrorCode.UNAVAILABLE) from None
            log.seek(0)
            used = log.read()
            if not re.fullmatch(r"(?:[a-f0-9]{64}\n)*", used) or slot in used or not _memory_available():
                raise EngineError(EngineErrorCode.DISABLED)
            seconds = min(90.0, timeout_s, self.grant.expires - datetime.now(UTC).timestamp() - 1)
            if seconds <= 0 or not self._has_raster(page.page_index, page.source_sha256, digest):
                raise EngineError(EngineErrorCode.DISABLED)
            log.write(slot + "\n")
            log.flush()
            os.fsync(log.fileno())
            if self.stop.exists():
                raise EngineError(EngineErrorCode.DISABLED)
            try:
                return parse_transcription(asyncio.run(self._post(png, seconds)), scope="authorized_live")
            except (TimeoutError, httpx.TimeoutException):
                self.stop.touch()
                raise EngineError(EngineErrorCode.TIMEOUT) from None
            except (OSError, httpx.HTTPError):
                self.stop.touch()
                raise EngineError(EngineErrorCode.UNAVAILABLE) from None
            except EngineError:
                self.stop.touch()
                raise
