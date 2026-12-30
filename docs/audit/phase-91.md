# Phase 91 · 跨平台离线回归

2026-12-20，macOS arm64，未部署。使用本地隔离的 Tesseract 和合成样本。全部测试均保留原先断言。性能、外部服务和 PostgreSQL 不在本轮选择集，数据库专项见 [Phase 87](phase-87.md)。

## 金额样本

历史用例中的字体、OCR 库和运行平台会影响原始识别。将标准值与生成器的真值逐一比较，同时核对异常原文、审核处置。7 个输入包含 9 磅小字合同、编号种子 60443 的 PDF、种子 674025 的倾斜 JPEG、印章组 0-clear 与 2-tilted、行修复组 1-clear 与 4-clear。三组总计 21 次执行，素材来自既有回归，不能当作 21 份独立文档。

| OCR 版本 | 合成字体 | 标准值正确 | 标准值为空 | 非空错误 | 待审核 |
|---|---|---|---|---|---|
| 5.5.5 | Arial、华文黑体 | 7 | 0 | 0 | 7 |
| 5.5.5 | DejaVu Sans、Droid Sans Fallback | 2 | 5 | 0 | 7 |
| 5.3.0 | DejaVu Sans、Droid Sans Fallback | 4 | 3 | 0 | 7 |

[合成样本的实际读数、标准值和审核原因](evidence/phase-91/amounts.json)。例如 135788.40 漏掉首位时触发数字位数不符，标准值为空。失去数字或前缀可疑时仍需核对原文。该项验证不替代对局部重读、候选撤销、权限及回放的完整检查。

## 复现

将隔离环境的 tesseract 加到 PATH。要重跑参考字体，按 [本机扫描方案](../adr/0054-local-scan.md) 指定 OMNIOCR_SYNTH_FONT_DIR。工作台仍使用 5.5.5，5.3.0 只做离线对照。PP-OCRv5 和 MinerU 的测试单独配置，见 [Phase 90](phase-90.md)。

```sh
pytest -q -m "not live and not pg and not performance"
pytest -q tests/integration/test_amount_digit_alert.py tests/integration/test_contract_line.py
```

## 首轮结果和修复

运行上述离线选择集时使用系统字体，2307 项通过，19 项失败，9 项跳过，113 项未选。长测启动后继续修复，不能把这次结果当作最终安装包的全量测试。失败项单独重跑见 [Phase 92](phase-92.md)。另行加载 SSD 模型后，两组各 3 项通过，包括切换引擎重读。

PDF 的单个窄数字与同页 OCR 行逐字相符时，字形边缘曾触发两次多余重读。现在仅用已对齐、大小受限且完全包住原窄框的光学框计算覆盖，不改原文、字段定位或归属。原先 3 次调用回到预期的 1 次，覆盖与文字层专项 27 项通过。

[执行记录](phase-91.json) · [安装包](evidence/phase-91/package.json) · [混合批次](evidence/phase-91/mixed.json) · [发票](evidence/phase-91/invoice.json)
