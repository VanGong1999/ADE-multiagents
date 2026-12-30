# 更新记录 / Changelog

## 0.1.0.dev0 · 源码预览 / Source preview

### 文档处理 / Document processing

- 按页区分 PDF 文字层与扫描页，保留原始图像、候选和证据引用。Page-level PDF text and image routing with original images, candidate readings and evidence references.
- 支持本地 Tesseract、选装 PP-OCRv5 Mobile 及受控服务适配器。Local Tesseract, optional PP-OCRv5 Mobile and gated service adapters.
- 提供纠偏、局部高分辨率重读、实验性运动模糊和红章处理。Deskew, high-resolution region rereads and experimental motion and red-stamp recovery.

### 工作流 / Workflow

- 批量换引擎复读可恢复队列、重开历史对照并按数字、金额、表格和证据缺口筛选。重读保留原件与旧版本。
- 在原页定位数字差异、表格冲突及印章区域。MinerU 的印章候选可单独检索，正文与签署人判定保持独立。
- [快速入门](WORKBENCH-START.md)包含两份可生成的合成 PDF，完整操作说明移至[工作台手册](WORKBENCH.md)。
- Reopen batch comparisons, inspect numeric and table disagreements, and review MinerU stamp readings separately from body text. The [quick start](WORKBENCH-START.md#english) includes two synthetic PDFs.

- 合同金额审核展示未税价加税额的核算过程。明细冲突时关闭相关草稿，即使两路 OCR 数字一致也需要复核。

- ADE 执行计划、权限和预算检查、持久化交接与中断恢复。Versioned ADE plans, authorization and budget checks, persistent handoffs and recovery.
- 双语工作台支持批量导入、证据定位、人工复核、合同独立标注和版本导出。Bilingual workbench for batch import, evidence navigation, review, independent contract labels and revision exports.
- 提供命令行、Python SDK、HTTP API 和合成评测工具。CLI, Python SDK, HTTP API and synthetic evaluation tools.

### 分发 / Distribution

本预览包含项目源码、测试、示例、合成对照与第三方许可说明。使用者需自行准备工作区、模型、凭据和有效授权。详见[中文说明](README.md)和[安全说明](SECURITY.md)。

This preview includes source, tests, examples, synthetic comparisons and license notices. Supply your own workspace, models, credentials and service grants. See the [English guide](README.en.md) and [security guidance](SECURITY.md).
