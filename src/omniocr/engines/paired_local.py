"""Metered, loopback-only A1 transport shared by two pinned synthetic test providers."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from omniocr.config import REPO_ROOT, Approval, active_approval
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
from omniocr.engines.glm import CONTRACT as GLM_CONTRACT
from omniocr.engines.glm import GLMProvider
from omniocr.engines.local_mineru import CONTRACT as MINERU_CONTRACT
from omniocr.engines.mineru import MinerUProvider
from omniocr.engines.mineru_output import require_safe_output

CONTRACTS = {"E01": MINERU_CONTRACT, "E02": GLM_CONTRACT}


def _disabled() -> EngineError:
    return EngineError(EngineErrorCode.DISABLED, "pair not authorized for this source or window")


def _endpoint(port: str, path: str) -> str:
    if not re.fullmatch("[0-9]{4,5}", port) or not 1024 <= int(port) <= 65535:
        raise _disabled()
    return f"http://127.0.0.1:{int(port)}{path}"


class _Pair:
    def __init__(self, root: Path, permit: Approval, room: Callable[[], bool]):
        self.root, self.permit, self.room = root, permit, room
        self.urls = {
            "E01": _endpoint(os.getenv("OMNIOCR_MINERU_PORT", ""), "/file_parse"),
            "E02": _endpoint(os.getenv("OMNIOCR_GLM_PORT", ""), "/v1/chat/completions"),
        }
        hashes = {e: hashlib.sha256(s.encode()).hexdigest() for e, s in self.urls.items()}
        pairs = getattr(permit, "synthetic_pairs", None)
        cap = permit.budget.get("max_inferences_per_service", 0.0)
        total = permit.budget.get("max_calls", 0.0)
        if not (
            permit.id == "A1"
            and permit.scope == "existing_local_ocr_synthetic_only"
            and getattr(permit, "engines", []) == ["E01", "E02"]
            and getattr(permit, "contracts", None) == CONTRACTS
            and getattr(permit, "endpoint_sha256", None) == hashes
            and str(getattr(permit, "dataset_lineage", "")).startswith("synthetic:")
            and isinstance(getattr(permit, "operations", None), list)
            and "infer_single_synthetic_page" in getattr(permit, "operations", [])
            and permit.kill_switch
            and re.fullmatch(r"configs/approvals/A1[.a-zA-Z0-9_-]*\.disabled", permit.kill_switch)
            and permit.budget.get("max_concurrency") == 1
            and permit.budget.get("max_cost_cny") == 0
            and 0 < permit.budget.get("timeout_s", 0) <= 90
            and 1 <= cap <= 300
            and cap.is_integer()
            and 1 <= total <= 600
            and total.is_integer()
            and isinstance(pairs, dict)
            and 1 <= len(pairs) <= 300
            and all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in [*pairs, *pairs.values()])
        ):
            raise _disabled()
        self.pairs = dict(pairs)
        self.directory = root / "var" / "local-inference"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        require_safe_output(permit, self.urls["E01"], self.directory)
        self.stop = root / permit.kill_switch
        self.meter = self.directory / f"A1-pair-{int(permit.window['start'].timestamp())}.usage"

    def active(self, eid: str) -> bool:
        if self.stop.exists() or active_approval("A1", self.root) != self.permit:
            return False
        ledger = self.meter.read_bytes() if self.meter.exists() else b""
        return (
            set(ledger) <= set(b"12")
            and len(ledger) < self.permit.budget["max_calls"]
            and ledger.count(eid[-1:].encode()) < self.permit.budget["max_inferences_per_service"]
        )

    async def _post(self, eid: str, seconds: float, **kwargs: Any) -> bytes:
        raw = bytearray()
        async with (
            asyncio.timeout(seconds),
            httpx.AsyncClient(timeout=seconds, trust_env=False, follow_redirects=False) as client,
            client.stream("POST", self.urls[eid], **kwargs) as response,
        ):
            if response.status_code != 200:
                raise EngineError(
                    EngineErrorCode.RATE_LIMITED if response.status_code == 429 else EngineErrorCode.BUSINESS
                )
            async for chunk in response.aiter_bytes(65536):
                if len(raw) + len(chunk) > 8 * 1024 * 1024:
                    raise EngineError(EngineErrorCode.TRUNCATED)
                raw.extend(chunk)
        return bytes(raw)

    def recognize(self, eid: str, page: PageInput, timeout: float) -> EngineResult:
        if (
            not 0 < page.width_px * page.height_px <= 2_000_000
            or page.image_path.stat().st_size > 4 * 1024 * 1024
        ):
            raise _disabled()
        seconds = min(timeout, self.permit.budget["timeout_s"])
        with (self.directory / "A1-pair.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise EngineError(EngineErrorCode.UNAVAILABLE, "another paired call is active") from exc

            def active() -> bool:
                return (
                    self.active(eid)
                    and 0 < seconds < (self.permit.window["end"] - datetime.now(UTC)).total_seconds()
                )

            if not active():
                raise _disabled()

            def send(body: bytes | dict[str, object], _: float) -> bytes:
                if eid == "E01":
                    require_safe_output(self.permit, self.urls[eid], self.directory)
                if not self.room() or not active():
                    raise _disabled()
                with self.meter.open("ab") as file:
                    file.write(b"?")
                    file.flush()
                    os.fsync(file.fileno())
                if self.stop.exists() or active_approval("A1", self.root) != self.permit:
                    raise _disabled()
                try:
                    if isinstance(body, bytes):
                        with tempfile.TemporaryDirectory(dir=self.directory) as folder:
                            require_safe_output(self.permit, self.urls[eid], Path(folder))
                            data = {
                                "output_dir": folder,
                                "return_middle_json": "true",
                                "return_content_list": "true",
                                "return_images": "false",
                                "start_page_id": "0",
                                "end_page_id": "0",
                            }
                            return asyncio.run(
                                self._post(
                                    eid,
                                    seconds,
                                    data=data,
                                    files={"files": ("sample.pdf", body, "application/pdf")},
                                )
                            )
                    return asyncio.run(self._post(eid, seconds, json=body))
                except (TimeoutError, httpx.TimeoutException):
                    raise EngineError(EngineErrorCode.TIMEOUT) from None
                except (httpx.HTTPError, OSError):
                    raise EngineError(EngineErrorCode.UNAVAILABLE) from None

            provider: MinerUProvider | GLMProvider
            if eid == "E01":
                provider = MinerUProvider(send, self.pairs, active, live=True, approval_root=self.root)
            else:
                provider = GLMProvider(send, self.pairs, active, live=True, approval_root=self.root)
            try:
                result = provider.recognize(page, seconds)
            except BaseException:
                if self.meter.exists() and self.meter.read_bytes().endswith(b"?"):
                    self.stop.touch()
                raise
            with self.meter.open("r+b") as file:
                file.seek(-1, os.SEEK_END)
                file.write(eid[-1:].encode())
                file.flush()
                os.fsync(file.fileno())
            return result


class _PairedMinerU(MinerUProvider):
    def __init__(self, pair: _Pair):
        self._pair = pair
        self.live = True
        self.allowed = pair.pairs.copy()
        self.active = lambda: pair.active("E01")

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        return self._pair.recognize("E01", page, timeout_s)


class _PairedGLM(GLMProvider):
    def __init__(self, pair: _Pair):
        self._pair = pair
        self.live = True
        self.allowed = pair.pairs.copy()

    def active(self) -> bool:
        return self._pair.active("E02")

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        return self._pair.recognize("E02", page, timeout_s)


def _memory_available() -> bool:
    """Read only the approved aggregate free-memory counters. No job or process inspection."""
    try:
        available = next(
            int(line.split()[1])
            for line in Path("/proc/meminfo").read_text().splitlines()
            if line.startswith("MemAvailable:")
        )
        if available < 8 * 1024**2:
            return False
        result = subprocess.run(
            ["/usr/bin/nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
            env={"LC_ALL": "C"},
        )
        return min(int(v) for v in result.stdout.splitlines()) >= 3072
    except (StopIteration, OSError, ValueError, IndexError, subprocess.SubprocessError):
        return False


def approved_pair(
    root: Path = REPO_ROOT, *, room: Callable[[], bool] | None = None
) -> tuple[MinerUProvider, GLMProvider]:
    permit = active_approval("A1", root)
    if not permit:
        raise _disabled()
    if room is None:
        if "read_device_memory" not in getattr(permit, "operations", []):
            raise _disabled()
        room = _memory_available
    pair = _Pair(root, permit, room)
    if not all(pair.active(e) for e in CONTRACTS):
        raise _disabled()
    return _PairedMinerU(pair), _PairedGLM(pair)
