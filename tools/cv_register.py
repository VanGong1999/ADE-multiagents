"""Render docs/algorithms/cv-register.md from omniocr.cv.registry (single source of truth).

Usage: python tools/cv_register.py [--check]
"""

from __future__ import annotations

import sys
from pathlib import Path

from omniocr.cv.registry import REGISTRY

OUT = Path(__file__).resolve().parents[1] / "docs" / "algorithms" / "cv-register.md"

HEADER = """# CV 算子登记 / CV operator register (CV01–42)

由 `tools/cv_register.py` 从 `src/omniocr/cv/registry.py` 生成，请勿手改。
Generated from `src/omniocr/cv/registry.py` by `tools/cv_register.py`; do not edit by hand.

- **implemented**: 有像素算子或解码/守卫实现 / a pixel operator or decode/guard implementation exists.
- **tested**: 列出的测试文件含该算子的触发/正/负/组合/不可恢复用例与回映（若为几何）
  / the listed test file holds its trigger, positive, negative, combined, unrecoverable
  and (geometric) back-mapping cases.
- **enabled**: 默认是否在主流程启用。增强类默认 disabled，直至 dev 切分消融显示识别收益；
  decode/guard/diagnostic 按合同运行，不改像素或只产生只读诊断 / enhancement operators stay disabled until a
  development-split ablation shows a recognition gain; decode/guard/diagnostic roles run by contract.
- **ablation**: 登记表记录的算子消融，单独的组合实验见相关 ADR
  / registry-level ablation only. Separate workflow studies are linked below.

| ID | name | priority | role | implemented | tested | enabled | ablation |
|---|---|---|---|---|---|---|---|
"""


def render() -> str:
    rows = []
    for e in REGISTRY.values():
        if e.role == "experimental":
            impl = "refused"
        else:
            impl = (
                "yes"
                if (e.operator is not None or e.role in ("decode", "guard")) and e.module != "-"
                else "no"
            )
        rows.append(
            f"| {e.cv_id} | {e.name} | {e.priority} | {e.role} | {impl} | `{e.tests}` | "
            f"{'yes' if e.enabled else 'no'} | {e.ablation or 'NOT_RUN'} |"
        )
    tail = (
        "\n\n通用 CV32 与 CV13 实验算子仍拒绝直接调用。CPU 的 [扫描修复](../adr/0026-scan-recovery.md)"
        "可单独启用受限匀速去模糊与红章分离，默认关闭。\n"
        "Direct generic CV32 and CV13 calls remain disabled. The opt-in CPU scan recovery "
        "experiment measures axis-aligned motion and translucent red seals.\n"
    )
    return HEADER + "\n".join(rows) + tail


def main() -> int:
    text = render()
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("cv-register.md is stale; run python tools/cv_register.py", file=sys.stderr)
            return 1
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
