# Phase 168 · 表格金额与两级表头 / Grouped table readings

在「版本 → OCR 交叉验证」展开「数字相同，需核对含义」。点击本版表头中的年份、部门或子标题，可分别定位原图。两层同时读错时保留两处差异。仅在当前版本有对应原文时提供定位。

## 同一批结果的前后对照

本机 CPU 对六份合成 PDF 关闭文字层，分别使用 E04 和 E09 在 200 DPI 读取。按原件摘要校验两个版本，从相同转录分别运行 [旧版](evidence/phase-168/before.json) 与 [新安装包](evidence/phase-168/after.json)。每份 4 列、2 个横跨两列的分组，下面为预算与实付，再下两行金额。

| 样本 | 原行为 | 本次结果 |
|---|---|---|
| years、teams | 年份表无表头，部门表只读一层 | 两版都保留两层，各 16 条表头关系。全半角括号差异未引发金额提醒 |
| budget、paid | 千元与干元读数不同，两表 8 个预算金额仍计为相同 | 8 个预算金额转为待核对，8 个实付金额不受影响。逐一核对两个版本的金额、分组和子标题，共 48 个链接 |
| fiscal、dept | 小字号下 E09 各有跨格文字 | 两份均保持不可对齐，未将数字计为匹配 |

这些结果衡量分组和差异提示。未改动原文，未验证无框表或真实合同表格的总体准确率。[算法和边界](../adr/0087-grouped-headings.md)

新增回归先复现 5 项失败。修复后执行 `pytest -q tests/relations/ tests/unit/test_crosscheck.py tests/unit/test_table_context_eval.py tests/unit/test_table_word_split.py` 118 项通过，前端单测 106 项通过。Chrome 使用实际单元格和模拟比较响应验证多层独立定位。Ruff、mypy、前端构建和[隔离安装](evidence/phase-168/package.json)通过。外部模型调用 NOT_RUN。正式发布仍需许可、依赖审计和独立人工评测。
