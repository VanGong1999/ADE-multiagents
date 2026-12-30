# Phase 223 · Mac 批量 OCR 来源与版本核验

[决策](../adr/0141-ocr-cache-identity.md) · [双引擎对照](evidence/phase-223/cache.json) · [安装包](evidence/phase-223/package.json)

## 本机对照

取 Phase 219 合成开发合同第一个单页样本 A，使用 PDFium 导入两次生成 B。分别在隔离工作区依次提交 A、B、B，使用不同提交键，同一进程缓存。双引擎 E04 和 E09，audit，200 DPI，chi_sim+eng，关闭原生文本和修复。全部页面的渲染摘要相同。表中数字为每个引擎的缓存命中页数。

|请求|Phase 222|本次修复|新版候选数|
|---|---:|---:|---:|
|A 首次|0/1|0/1|60|
|B 首次|2/2|0/2|120|
|B 重传|2/2|2/2|120|

两轮共六个任务成功。新版 B 重传的候选按引擎、页序、原文和多边形逐项匹配。原版仅核对重传页序和原文。实际引擎验证了复用范围，模拟引擎用来源和页序生成不同文本，复现了旧版跨页错配。本次没有测量字符准确率。双引擎对照完成后又修正了回放版本选择，最终包重新构建并单独验证。

## 回归与范围

- 缓存身份前三项用例修复前均失败。新增模型切换和诊断保留检查。三个区域识别测试的模拟提供者显式声明原有返回版本 fake，保留原断言。
- 首轮相关回归 120 通过，1 失败，3 跳过，8 未选。失败来自大写金额重读和整页引擎共用编号，回放偶尔先读到重读版本。新增两种顺序验证，按真实输入布局分开绑定。跳过项需要可选 PP-OCRv5、MinerU 环境，未计入通过。
- 本次仅覆盖 macOS。本地 CPU 使用合成输入。线上调用 NOT_RUN。独立合同盲评、质量门槛、项目许可与依赖公告见[发布检查](release.md)。
- 修复后执行 `pytest -m 'not pg and not live' tests/integration/test_{cny_comparison,trace_replay}.py tests/unit/test_raster_receipt.py`，17 通过。补充两种顺序后执行同一筛选的 `tests/unit/test_raster_receipt.py tests/integration/test_ocr_cache_identity.py`，9 通过。两组有重叠，未合计。Ruff 及 mypy 通过，后者覆盖 282 个源文件。
- 安装包执行 `tools/check_preview_package.py --cpu-batch`，检查隔离安装、前端资源、批次输出与校验和。
