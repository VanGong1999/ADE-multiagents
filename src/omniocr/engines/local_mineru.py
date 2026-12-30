"""Opt-in worker transport for the single-page MinerU contract.

A fresh approval must pin the loopback endpoint digest and each synthetic source/render pair.
Never accept endpoint, path, output directory or credential parameters from an upload.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from omniocr.config import REPO_ROOT, Approval, active_approval
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
from omniocr.engines.mineru import MAX_BYTES, MinerUProvider
from omniocr.engines.mineru_output import require_safe_output

CONTRACT = "pipeline-2.6.4/single-raster-pdf"


def _reject() -> EngineError:
    return EngineError(EngineErrorCode.DISABLED, "local synthetic transport not authorized")


class ScopedMinerU(MinerUProvider):
    """The on-disk reservation is global to the approval, independent of workspace or restart."""

    def __init__(self, permit: Approval, port: int, root: Path):
        endpoint = f"http://127.0.0.1:{port}/file_parse"
        pairs = getattr(permit, "synthetic_pairs", None)
        limit = permit.budget.get("max_inferences_per_service", 0)
        seconds = permit.budget.get("timeout_s", 0)
        if not (
            1024 <= port <= 65535
            and permit.id == "A1"
            and permit.scope == "existing_local_ocr_synthetic_only"
            and getattr(permit, "engines", []) == ["E01"]
            and getattr(permit, "contract", None) == CONTRACT
            and getattr(permit, "endpoint_sha256", None) == hashlib.sha256(endpoint.encode()).hexdigest()
            and str(getattr(permit, "dataset_lineage", "")).startswith("synthetic:")
            and "infer_single_synthetic_page" in getattr(permit, "operations", [])
            and permit.budget.get("max_concurrency") == 1
            and permit.budget.get("max_cost_cny") == 0
            and 1 <= limit <= 5
            and limit.is_integer()
            and limit <= permit.budget.get("max_calls", 0)
            and 1 <= seconds <= 90
            and permit.kill_switch
            and re.fullmatch(r"configs/approvals/A1[.a-zA-Z0-9_-]*\.disabled", permit.kill_switch)
            and isinstance(pairs, dict)
            and 0 < len(pairs) <= 5
            and all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in [*pairs, *pairs.values()])
        ):
            raise _reject()
        self.permit = permit
        self.endpoint = endpoint
        self.limit = int(limit)
        self.stop = root / permit.kill_switch
        self.private = root / "var" / "local-inference"
        self.private.mkdir(mode=0o700, parents=True, exist_ok=True)
        require_safe_output(permit, endpoint, self.private)
        epoch = int(permit.window["start"].timestamp())
        self.meter = self.private / f"A1-E01-{epoch}.usage"
        super().__init__(self._send, pairs, self._active, live=True)

    def _active(self) -> bool:
        return (
            active_approval("A1") == self.permit
            and not self.stop.exists()
            and (not self.meter.exists() or self.meter.stat().st_size < self.limit)
        )

    async def _post(self, body: bytes, timeout: float, folder: str) -> bytes:
        fields = {
            "output_dir": folder,
            "return_middle_json": "true",
            "return_content_list": "true",
            "return_images": "false",
            "start_page_id": "0",
            "end_page_id": "0",
        }
        data = bytearray()
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client,
            client.stream(
                "POST",
                self.endpoint,
                data=fields,
                files={"files": ("sample.pdf", body, "application/pdf")},
            ) as response,
        ):
            if response.status_code != 200:
                raise EngineError(
                    EngineErrorCode.RATE_LIMITED if response.status_code == 429 else EngineErrorCode.BUSINESS
                )
            async for block in response.aiter_bytes(chunk_size=65536):
                if len(data) + len(block) > MAX_BYTES:
                    raise EngineError(EngineErrorCode.TRUNCATED)
                data.extend(block)
        return bytes(data)

    def _send(self, body: bytes, timeout_s: float) -> bytes:
        seconds = min(timeout_s, self.permit.budget["timeout_s"])
        if not self._active() or (self.permit.window["end"] - datetime.now(UTC)).total_seconds() <= seconds:
            raise _reject()
        require_safe_output(self.permit, self.endpoint, self.private)
        # Lock is held by recognize through validation. Reserve before the first possible effect.
        with self.meter.open("ab") as f:
            f.write(b"1")
            f.flush()
            os.fsync(f.fileno())
        try:
            with tempfile.TemporaryDirectory(dir=self.private) as tmp:
                if active_approval("A1") != self.permit or self.stop.exists():
                    raise _reject()
                require_safe_output(self.permit, self.endpoint, Path(tmp))
                return asyncio.run(self._post(body, seconds, tmp))
        except (TimeoutError, httpx.TimeoutException):
            raise EngineError(EngineErrorCode.TIMEOUT) from None
        except (OSError, httpx.HTTPError):
            raise EngineError(EngineErrorCode.UNAVAILABLE) from None

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        with (self.private / "E01.lock").open("ab") as lock:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise _reject() from None
            if self.meter.exists() and self.meter.read_bytes().endswith(b"1"):
                # Unsettled prior delivery. No automatic resend, including after process death.
                self.stop.touch()
                raise _reject()
            try:
                result = super().recognize(page, timeout_s)
            except BaseException:
                if self.meter.exists() and self.meter.read_bytes().endswith(b"1"):
                    self.stop.touch()
                raise
            with self.meter.open("r+b") as f:
                f.seek(-1, os.SEEK_END)
                f.write(b"0")
                f.flush()
                os.fsync(f.fileno())
            if self.meter.stat().st_size >= self.limit:
                self.stop.touch()
            return result


def approved_mineru() -> ScopedMinerU:
    permit = active_approval("A1")
    port = os.environ.get("OMNIOCR_MINERU_PORT", "")
    if permit is None or not re.fullmatch(r"[0-9]{4,5}", port):
        raise _reject()
    provider = ScopedMinerU(permit, int(port), REPO_ROOT)
    if not provider.active():
        raise _reject()
    return provider
