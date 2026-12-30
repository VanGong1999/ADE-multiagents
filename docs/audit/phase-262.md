# Phase 262 · 发票数量的批次审核与更正

[操作手册](../../WORKBENCH.md) · [适用范围](../adr/0179-quantity-review.md) · [Mac 包核验](evidence/phase-262/package.json)

![两条数量审核任务和第二行的两路原图定位](evidence/phase-262/quantity.png)

## 浏览器验收

[Chrome 用例](../../web/e2e/quantity.cpu.ts)使用合成发票 26013，共四行，150 DPI、JPEG 质量 75，与 Phase 261 中 invoice-3.jpg 的 SHA-256 一致。macOS arm64，CPU PP-OCRv5 Mobile、Tesseract 5.5.5，audit，关闭原生文字和修复。通过上传接口新建批次，使用另一名审核者登录。

1. 数量重叠筛选只显示两个明细项。打开第二行，查看同格的「1d)」和「1」。
2. 单独请求提取值的词框，尝试用这份回执接受，返回 409 EVIDENCE_NOT_OBSERVED。
3. 用完整证据在两个引擎间来回切换，三次校对实际 SVG 高亮多边形和接口返回的框。更正值保持空白。切换中文并检查提示。
4. 在隔离测试库故意将数量改为 8，核对 reviewed 视图为 8，extracted 视图仍为 1。这一步只检查版本隔离，8 不是原图真值。

复现时在已配置模型与字体的 Mac 上设置 OMNIOCR_E2E_PADDLE_DIR 和 OMNIOCR_E2E_TESS_BIN，构建 web 后从 web 目录运行 `OMNIOCR_E2E_CPU=1 OMNIOCR_E2E_CHROME=1 npx playwright test quantity.cpu.ts`。未符合本机模型条件时此例跳过。

本轮仅核验复核与更正，不调整 OCR 算法或准确率指标。未运行 Linux、外部模型或真实合同在线调用。[正式发布检查](release.md)继续保留。

## 回归

旧版本请求数量筛选返回 422。修复后，批次过滤、分文件统计、审核交接等集成测试 51 项通过。另有来源边界和 SDK 单元测试 12 项通过，前端 154 项通过，Chrome 实测 1 项通过。Ruff、mypy、前端构建、39 项安装依赖及 4 项摘要检查均通过。

按本机配置过滤 18 项，保留 1 条 Starlette 弃用警告。
