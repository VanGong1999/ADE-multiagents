# Phase 113 · 多 OCR 数字定位与回归

[安装包核验](evidence/phase-113/package.json) · [命令和结果](phase-113.json) · [设计决定](../adr/0072-visual-crosscheck.md)

## 问题复现与修复

- 一个引擎把多行合并为一个段落时，计算差异位置忽略换行，定位时却计入换行，可能选中上一个块。现在按同一口径计数，返回原始摘录。
- 两侧标题和数字长度都不同时，数字较少的一侧可能跳到标题。现在显示该侧最后一个可用的数字上下文。页面级定位仍不能证明两个数属于同一业务字段。
- 两个新增测试修复前都失败，修复后与评分单测合计 10 项通过。复算 [Phase 112 三份合成文件](evidence/phase-112/paired.json)，输出逐字节相同。两路各匹配 40 项。没有新增独立人工标注。
- 模拟登录测试在收集时确定时间，若轮候超过 1 小时，“未来签发”的样例可能已经生效。将样例时间前移 65 分钟复现失败。改为在模拟签发时计算相对时间，复测通过。生产验证逻辑和拒绝断言未改。

## 本机验证

Chrome 单工作进程覆盖多文件导入、混合批次重试与查证、部分解析状态、跨页图文定位、数字差异跳转、表格缺格后单位列保持。6 项通过。浏览器测试启动早于最后两项定位修复，新增边界由后端单测验证。

本机 CPU 重跑原件换引擎测试，4 项通过。新版 wheel 在隔离环境安装，核对包内 Python 文件与工作台构建产物。工作台返回 HTTP 200，默认引擎 PP-OCRv5 Mobile，可选 MinerU Basic 4.4.6 与 Tesseract。工作区没有排队任务，验证后关闭本次进程。

## 验证边界

较早工作树上运行 `pytest -q -m 'not live and not pg and not performance' -p no:cacheprovider --cov=omniocr`，2,429 项通过、11 项跳过、114 项未选中，唯一失败为上述登录时间用例。修复后安全套件 196 项通过，Darwin 跳过 1 项。配置本机模型后，另跑 11 个改动过的测试文件，结果为 73 passed, 3 deselected, 1 warning in 103.39s (0:01:43)。各次运行有重叠，不能相加。尚未在最终提交从头再跑一遍整套。

可在已配置本机模型、字体和 Tesseract 的环境复跑补测，使用仓库虚拟环境执行下列命令。阶段脚本仅留在本机。

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider -m 'not pg and not live' tests/unit/test_{service_clause,ade_roundtrip,crosscheck,retrieve,contract_holdout,score_ocr_pair,compare_pdf_text}.py tests/security/test_oidc_sso.py tests/integration/test_{local_reread,mineru4_cpu}.py tests/test_mineru4.py
```

未执行外部服务、PostgreSQL 或性能测试。保留本地预览状态，真实独立标注、许可核定和最终版本整套验证仍待完成。
