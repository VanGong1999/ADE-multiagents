# Phase 253 · 发票明细和价税合计

[判定与风险](../adr/0170-overlapping-readings.md) · [固定批次](evidence/phase-253/score.json) · [新种子批次](evidence/phase-253/fresh.json) · [Mac 包核验](evidence/phase-253/package.json)

macOS 安装版，离线 CPU，E04 与 E09。每批包含 4 份采购合同、4 张发票和 4 张收据，混用 JPEG、PNG、TIFF 与 PDF。采用真实 OCR 读取合成文件，关闭原生文本与修复。复现时用安装后的 omniocr 路径替换下方参数，另一次种子改为 25300。

```sh
.venv/bin/python -m tools.check_document_batch --mixed-scans --seed 25100 --engine E04 --cross-check E09 --cli /path/to/bin/omniocr
```

固定批次值和原文定位均正确的字段由 159/166 提升至 166/166，找回 5 个明细字段、2 个总额。另存输出与 Phase 251 逐文件比较，输入摘要和 1,141 条原始候选的引擎、文本、位置、粒度及页码一致。检查 30 个发票明细字段与 48 个收据明细字段，行列均正确。6 个去重格子都保留两条独立来源的子行，原文切片一致。4 个总额与计算值相符，仍需复核。

旧实现定向复现 3 项失败，修复后 7 项通过。相关回归 502 项通过，1 条 Starlette 弃用警告。Ruff、mypy、39 项依赖检查、制品摘要验证通过。未运行 Linux 或在线推理。新种子沿用同一生成器，不代表真实合同准确率。[正式发布限制](release.md)继续保留。

新种子批次 166/166 个字段值及引用通过。两个批次均为 12/12 路由正确，严格评测退出码均为 0。上述逐格核对只针对固定批次。
