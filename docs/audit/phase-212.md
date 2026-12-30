# Phase 212 · Mac 批量 PDF 预检

[设计决定](../adr/0130-pdf-metadata.md) · [汇总](phase-212.json) · [作业基准](evidence/phase-212/performance.json) · [安装检查](evidence/phase-212/package.json)

## 合同对照

从获准的本地开发集按内容去重并校验原件摘要。使用 Phase 211 和 212 两个独立安装包逐份交替先后顺序。计时覆盖 run_worker 的进程启动、完整 PDF 预检及结果返回。对返回字典按键排序序列化后比较摘要。仅记录汇总。

11 份合同共 81 页，11 份结果一致且本轮均提速。按文件计时的中位数从 74.98 ms 降至 51.22 ms，降低 31.7%。此项只验证预检等价性，未测量 OCR 字段准确率。

## 完整任务与发布

执行 tools/perf_bench.py --warm 5 --cold 1。E09 单页基线 p95 为 313.59 ms，fast 为 731.93 ms，balanced 为 707.63 ms。两模式预检中位数分别为 58、60 ms，渲染为 222、227 ms，识别为 308、312 ms。相对上轮 fast 的 p95 上升，balanced 下降。样本有限，无法确认整体提速。G5 仍未通过。

两项新增测试在修改前均失败，修改后通过。运行 test_fr02_inputs、test_render_budget、test_sandbox_limits、test_sandbox_sidecar 和 test_schema_registry，排除 pg 和 live，99 通过、1 跳过、3 未选。Ruff 检查与格式、mypy、安装包 CPU 批处理及四项 SHA-256 校验通过。线上调用与 Linux 未运行。保留关键字段复核和发布限制。
