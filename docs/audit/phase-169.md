# Phase 169 · 保留跨格原文 / Unassigned table readings

原先 Excel 仅列出冲突格的位置。现在「表格 → 跨格原文」可从同一行分别跳转到文字框和相交格，单份 Excel 提供 unassigned_lines 工作表，JSONL 表格块提供行和单元格引用。[使用方法](../../WORKBENCH.md) · [关联限制和缓存](../adr/0088-unassigned-table-lines.md)

本机核对 SSD 原件与已有解析结果的摘要，去重后 11 份开发合同共 81 页。7 份文档有表格，共 7 张、224 个单元格。其中两张表记录 1 行和 10 行跨格文字。逐份重新打开 Excel 和 JSONL，11 行均保留原文、页码和标识，共 23 处相交关系。只验证可追溯性，不将重叠解释为归属，未对原文识别准确率作人工评分。Chrome 在隔离副本核对 10 行，逐一点击首末行及其相交格，均能定位原图。未重新提交 OCR 任务。

运行 `pytest -q tests/unit/test_table_word_split.py tests/unit/test_export_formats.py tests/unit/test_ade_roundtrip.py tests/contract/test_operations.py tests/contract/test_api.py`，70 项通过，未配置 PostgreSQL 跳过 6 项。追加的旧缓存与新下载共存测试单独通过。前端 107 项通过，类型检查、生产构建、Ruff、mypy 与[隔离安装](evidence/phase-169/package.json)通过。外部模型调用 NOT_RUN。正式发布仍受依赖审计、许可和独立人工评测限制。

另使用隔离安装包读取同一份含 10 行跨格原文的本地副本。通过 HTTP 测试客户端调用结果、创建导出及下载接口，核验 Excel 和 JSONL 的 SHA-256、行引用和工作表内容，退出 0。
