# Phase 247 · macOS 解析进程启动与混合文件对照

[决策](../adr/0164-mac-worker-limits.md) · [包检查](evidence/phase-247/package.json) · [批处理](evidence/phase-247/dual.json)

移除 Mac 子进程启动时的 Python 回调。两个新增测试先失败再通过。首版独立模块被信任边界测试拒绝，最终保留原解析入口，未改动该测试。定向回归 99 项通过，3 项跳过，其中两项设置本机 Tesseract 后单独通过，剩余一项不适用 Mac。未运行两个 3 GiB 分配用例。保留 RSS 超限、超时和 CPU 限制测试。一条 Starlette 弃用警告。Ruff、mypy、39 项安装依赖和制品摘要检查通过。

按 tools/check_document_batch.py 种子 24700，使用合同 0、2，发票 1、3，收据 2、3。两份 PDF、两份 JPEG、PNG 和 TIFF。200 DPI，JPEG 质量 92。首轮测试环境 PYTHONPATH 混入新源码，旧版子进程拒绝新参数。修正为每版使用自身 Python -I 执行安装的 CLI。

分别批量运行两版 E04 和 E09，CPU audit，自动模板，文字层和修复关闭，中英双语。每版六份成功，导出均通过校验，573 条候选按来源、页、文本和框逐条一致。两版各 83/86 个预期字段值与引用通过。末份 JPEG 发票首行重复，名称、数量与金额缺失。单次耗时 9.246 和 21.401 秒，包含首次加载，不据此推断加速。

## Mac 本机 E09 时延

tools/perf_bench.py 单页合成 PDF，单位毫秒。每轮采用同一组种子。短测有异常慢样本，保留结果。

|运行|热身后样本 / 冷启动|单路 p95|快速 p95|均衡 p95|
|---|---:|---:|---:|---:|
|[旧版](evidence/phase-247/before.json)|5 / 1|314.7|672.3|670.5|
|[新版](evidence/phase-247/final.json)|5 / 1|326.6|672.6|1166.2|
|[新版复测](evidence/phase-247/steady.json)|20 / 3|299.4|700.4|716.2|

复测快速模式额外开销 133.9%，均衡 2.392 倍。G5 未通过。未运行 Linux、GPU 或在线推理。[发布限制](release.md)继续有效。
