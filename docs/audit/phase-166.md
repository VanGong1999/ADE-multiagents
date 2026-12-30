# Phase 166 · 本地工作台启动与恢复 / Local startup and recovery

从 Git 源码或解压的源码包运行 `python3 tools/workbench.py`。详见 [README](../../README.md#start) 和 [启动设计](../adr/0085-workbench-launcher.md)。

首次隔离构建暴露了前端引用的评测 JSON 缺失问题。构建时保留相对目录，缓存随引用的数据变化失效。macOS 自动创建的 Finder 文件曾中断临时目录清理，现使用隐藏临时目录并容忍清理失败。第一次打包检查发现源码包缺少类型检查输入，已补齐并增加打包断言。

- `pytest -q tests/unit/test_workbench_launcher.py` 通过，覆盖离线缓存、依赖、前端和评测数据变化。Ruff、mypy 和 [安装包复现](evidence/phase-166/package.json) 通过。
- macOS 干净源码目录和工作区路径均含空格。使用 SSD 上的固定权重，本机 Chrome 一次上传三页 TIFF、WebP 和透明 PNG。三项任务均成功。逐页比对 E04 原候选，五个预设编号和五行预设金额均有四点定位。这里只检查合成图像读数，不代表真实发票字段准确率。
- 同一工作区再次启动返回退出码 2。停止后追加 `--offline` 重启，登录凭据未变，原来的三项任务可查。未挂载的磁盘路径及损坏的权重均阻止启动，损坏文件未被覆盖。
- 从最终源码包解压，独立安装并构建，Chrome 登录并进入文件导入页。未在 Linux 或外部模型上运行。未重新下载已有权重。发布仍受许可、依赖审计及独立人工评测限制。
