"""Offline controlled field checks on fixed text. No OCR, private documents, or model downloads."""

from __future__ import annotations

import json
from collections import Counter

from omniocr.domain.ids import TenantScope
from omniocr.extraction.engine import ExtractionEngine
from omniocr.extraction.providers import ProposeEnv, RulesProvider
from omniocr.extraction.synthetic import Builder, page_artifacts
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES


def evaluate() -> dict[str, int]:
    env = ProposeEnv(TenantScope("ten_x", "ws_x", "pr_x", frozenset({"operator"})), lambda b: "art_ctx")
    schema = compile_schema(TEMPLATES["purchase_contract"])
    stats: Counter[str] = Counter()

    def inspect(name: str, lines: list[str], expected: str | None) -> None:
        rev = Builder([[*lines]]).build()
        f = next(
            f
            for f in ExtractionEngine(schema, [RulesProvider()]).run(rev, page_artifacts(rev), env).fields
            if f["name"] == name
        )
        stats[name + "_positive" if expected else name + "_negative"] += 1
        stats[name + "_match"] += int(bool(expected and f["normalized"] == expected))
        stats[name + "_spurious"] += int(bool(f["normalized"] and f["normalized"] != expected))
        stats[name + "_review"] += int(
            bool(expected and f["normalized"] == expected and f["disposition"] == "needs_review")
        )
        stats[name + "_auto"] += int(f["disposition"] == "accepted")

    for v in [
        "陆万玖千壹佰肆拾贰元整",
        "陸万玖仟壹佰肆拾贰元整",
        "陆万玖仟壹佰肆拾二元整",
        "陆万玖仟壹佰肆拾贰圓整",
        "陆万九仟壹佰肆拾贰元整",
    ]:
        for cut in range(2, len(v)):
            for key in ["合同价格", "本合同价格"]:
                for n in ["69,142", "69142", "69,143"]:
                    inspect(
                        "amount",
                        [
                            "9.7 " + key + "为人民币（大写）" + v[:cut],
                            v[cut:] + "（￥" + n + ".00元）（含税）",
                        ],
                        None if n.endswith("3") else "69142.00",
                    )
    for m in range(1, 13):
        for label in ["本合同签约时间：", "签署日期：", "原协议签订日期：", "计划签署日期："]:
            for raw in [f"2038{m:02}.09", f"2038.{m:02}09", f"2038.{m:02}32"]:
                inspect(
                    "sign_date",
                    [label + raw],
                    f"2038-{m:02}-09" if label.startswith(("本", "签")) and raw.endswith("09") else None,
                )

    return dict(stats)


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2, sort_keys=True))
