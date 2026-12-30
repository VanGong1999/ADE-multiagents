"""Resource metrics (FR-20.6): per-document wall time, CPU seconds of this process and of the engine
subprocesses it waited for, the process RSS high-water mark, and token counts from the invocation
ledger. Anything this host cannot observe is ``None`` with a reason, never 0."""

from __future__ import annotations

import resource
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from omniocr.evaluation.stats import percentiles

UNOBSERVABLE = {
    "gpu_seconds": "no GPU is used or metered by offline CPU runs",
    "energy_joules": "no power meter is readable on this host",
}


def _rss_bytes(ru: resource.struct_rusage) -> int:
    return int(ru.ru_maxrss) * (1 if sys.platform == "darwin" else 1024)


@dataclass
class Sample:
    wall_s: float
    cpu_self_s: float
    cpu_children_s: float
    rss_high_water_bytes: int
    tokens: int | None


@dataclass
class ResourceMeter:
    """``with meter.measure() as m: ...; m.tokens = n`` records one document."""

    samples: list[Sample] = field(default_factory=list)

    class _Probe:
        def __init__(self, meter: ResourceMeter) -> None:
            self.meter = meter
            self.tokens: int | None = None

        def __enter__(self) -> ResourceMeter._Probe:
            self.t0 = time.perf_counter()
            self.self0 = resource.getrusage(resource.RUSAGE_SELF)
            self.kids0 = resource.getrusage(resource.RUSAGE_CHILDREN)
            return self

        def __exit__(self, *exc: object) -> None:
            me = resource.getrusage(resource.RUSAGE_SELF)
            kids = resource.getrusage(resource.RUSAGE_CHILDREN)
            self.meter.samples.append(
                Sample(
                    time.perf_counter() - self.t0,
                    (me.ru_utime + me.ru_stime) - (self.self0.ru_utime + self.self0.ru_stime),
                    (kids.ru_utime + kids.ru_stime) - (self.kids0.ru_utime + self.kids0.ru_stime),
                    _rss_bytes(me),
                    self.tokens,
                )
            )

    def measure(self) -> ResourceMeter._Probe:
        return ResourceMeter._Probe(self)

    def report(self, pages: int | None = None) -> dict[str, Any]:
        s = self.samples
        tokens = [x.tokens for x in s if x.tokens is not None]
        wall = sum(x.wall_s for x in s)
        return {
            "documents": len(s),
            "wall_seconds": percentiles([x.wall_s for x in s]) | {"total": wall},
            "cpu_seconds_self": percentiles([x.cpu_self_s for x in s]),
            "cpu_seconds_engines": percentiles([x.cpu_children_s for x in s]),
            "rss_high_water_bytes": max((x.rss_high_water_bytes for x in s), default=None),
            "rss_note": "process high-water mark across the whole run, not per document",
            "tokens": {"total": sum(tokens), "documents_with_tokens": len(tokens)}
            if tokens
            else {"total": None, "reason": "no metered model calls in this condition"},
            "pages_per_minute": pages / wall * 60 if pages and wall > 0 else None,
            "unobservable": {k: None for k in UNOBSERVABLE} | {"reasons": UNOBSERVABLE},
        }
