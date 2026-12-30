# Phase 133 · 数字一致时检查单位、项目和表头

原先两路读数相同的数字容易被略过，按单元格拆开的短语又可能被错误地拿去和整行比较。现在先验证同次识别的完整词区间和位置，再列出受上下文差异影响的值。见[决策与边界](../adr/0072-visual-crosscheck.md)。

## 本地 CPU 实测

用同一批三份合成 PDF，分别执行 `python tools/check_table_context.py --second E01` 和 `python tools/check_table_context.py --second E09`，均退出 0。按原格定位且文字完全相同计分，每份 16 格。两组 E04 使用相同样张，不重复计数。

| 文件 | E04 PP-OCRv5 Mobile | E01 MinerU Basic | E09 Tesseract | 观察 |
| --- | ---: | ---: | ---: | --- |
| 库存 | 15 | 16 | 11 | g 与 9 的分歧影响数量和价格。E09 这份没有可用的整表比较 |
| 物资 | 16 | 16 | 14 | 千克与干克影响两格 |
| 检测 | 16 | 16 | 14 | 表头缺字和单位差异影响四格 |
| 合计 | 47 | 48 | 39 | 仅限这三张固定表格，不能推断合同准确率 |

两组检查了 34 个来源链接。逐份计数见 [E01](evidence/phase-133/E01.json) 和 [E09](evidence/phase-133/E09.json)。没有凭一致结果自动通过关键字段。

## 回归

新增测试先复现上下文遗漏、词区间校验和括号误报。执行 `python -m pytest -q tests/unit/test_crosscheck.py tests/unit/test_table_context_eval.py` 61 项通过，退出 0。前端构建、81 项单测和 4 项 Chrome 定向测试退出 0。[安装包](evidence/phase-133/package.json)在本机合成物资表上从 E09 切换到 E04，两个数字和两个标签均能定位到当前版本。调整文案后的安装包复验见 [Phase 134](phase-134.md)。外部调用 NOT_RUN。
