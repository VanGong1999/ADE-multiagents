"""Deterministic multi-page join workload. No OCR calls or timing-dependent pass thresholds."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from omniocr.pipeline.runner import reconcile


def workload(count: int = 48) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    if not 1 <= count <= 200:
        raise ValueError("page count out of range")
    pages = []
    engines = {}
    candidates = []
    for page in range(count):
        pages.append(
            dict(
                index=page,
                width_px=1600,
                height_px=2200,
                dpi=200,
                artifact_id=f"art-{page}",
                sha256=f"{page:064x}",
                content_class="content",
            )
        )
        engines[str(page)] = {
            "E09": {"status": "ok", "lineage": "test-cpu"},
            "E02": {"status": "ok", "lineage": "test-vlm"},
        }
        for i in range(24):
            y = 30 + i * 55
            words = ["Item", str(page + 1), "Line", str(i + 1), "USD", f"{i * 273 + page}.00"]
            for engine in ("E09", "E02"):
                key = f"p{page}-{engine}-l{i}"
                located = engine == "E09"
                base = dict(
                    engine_id=engine,
                    engine_version="mock",
                    attempt_id=f"attempt-{page}-{engine}",
                    page_index=page,
                    localization="native" if located else "unavailable",
                )
                candidates.append(
                    dict(
                        **base,
                        candidate_id=key,
                        granularity="line",
                        text=" ".join(words),
                        polygon=[[10, y], [900, y], [900, y + 41], [10, y + 41]] if located else None,
                    )
                )
                if located:
                    for k, word in enumerate(words):
                        x = 10 + k * 145
                        candidates.append(
                            dict(
                                **base,
                                candidate_id=f"{key}-w{k}",
                                granularity="word",
                                parent_candidate_id=key,
                                text=word,
                                polygon=[[x, y], [x + 120, y], [x + 120, y + 41], [x, y + 41]],
                            )
                        )
    return dict(pages=pages, source_sha256="b" * 64), dict(engines=engines), candidates


def main() -> None:
    render, recog, candidates = workload()
    report: list[dict[str, Any]] = []
    start = time.perf_counter()
    rev = reconcile("benchmark", render, recog, candidates, ["E09", "E02"], report=report)
    seconds = time.perf_counter() - start
    dataset = [rev.model_dump(mode="json"), report]
    signature = hashlib.sha256(json.dumps(dataset, sort_keys=True).encode()).hexdigest()
    print(
        json.dumps(
            dict(
                pages=len(rev.pages),
                rows=len(candidates),
                seconds=seconds,
                sha256=signature,
                words=sum(a.kind == "word" for p in rev.pages for a in p.atoms),
            )
        )
    )


if __name__ == "__main__":
    main()
