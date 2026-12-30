# Phase 167 · 模型下载恢复 / Resumable downloads

[安装步骤](../../WORKBENCH.md#在-mac-上批量识别--local-ocr-on-macos) · [MinerU 路径及配置](../adr/0051-mineru4.md) · [文件保护和边界](../adr/0086-resumable-models.md)

- 运行 `pytest -q tests/unit/test_model_install.py tests/test_paddle_mobile.py tests/test_mineru4.py tests/unit/test_workbench_launcher.py`，45 项通过。覆盖断线、服务器忽略 Range、错位响应、摘要错误、超长流、磁盘写入失败、移动盘回退、已有文件和只读检查。Ruff 和 mypy 通过。
- SSD 临时目录使用真实 MinerU 公式模型，HTTP 传输在本机模拟。在 256 MiB 处注入读取超时，确认没有正式文件。恢复请求从 268435456 开始。两次合计读取 591263297 字节，与清单长度一致。校验后文件编号与临时文件一致。macOS 进程峰值常驻内存 47661056 字节，仅测安装阶段。
- Hugging Face 实际请求公开 PP-OCRv5 检测配置。保留前 400 字节，经 307 重定向收到 206，范围为 400–902，共 503 字节。拼接结果与固定摘要和本地文件逐字节一致。未上传用户文档或调用云推理。
- [包复现与隔离安装](evidence/phase-167/package.json)通过。使用安装后的 `omniocr-models --check` 和 `--check --mineru4` 分别通过 SSD 上 4 个和 13 个文件的验证。未更改 OCR 推理算法。正式发布仍需解决依赖审计、项目许可与独立人工评测。
