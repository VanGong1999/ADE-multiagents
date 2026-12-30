# Phase 196 · macOS 解压启动

[决策](../adr/0114-mac-preview.md) · [安装校验](evidence/phase-196/package.json)

## 打包

- `zsh -n` 分别检查两个入口。按仓库离线环境运行 `pytest -q tests/unit/test_mac_distribution.py tests/unit/test_workbench_launcher.py tests/unit/test_cli.py`，26 项通过。Ruff 检查及格式检查、mypy、`uv lock --check --offline` 退出 0。
- `tools/check_preview_package.py --cpu-batch` 首次拒绝重复归档条目。移除已被目录覆盖的单文件声明后重跑退出 0。保留冲突和越界路径的拒绝测试。校验 ZIP 内脚本内容和执行位，检查全部成员 CRC。隔离安装后运行 E09 合成批次，核对分件、引用和导出。安装环境 39 个包兼容，`shasum -a 256 -c SHA256SUMS` 四项通过。

## 本机运行

- 用系统 ditto 解压到中文和空格路径，从另一目录运行启动脚本。仅使用 uv 离线缓存和已校验的 SSD 上的 PP-OCRv5 Mobile。确认登录文件未生成时助手返回 1，生成后仅所有者可读写，日志未出现密钥。
- CPU 工作台经 SDK 提交合成采购合同，重读 Excel，合同号和金额均与生成值一致。关闭后用 `--offline` 再启，原密钥可登录，保留一项成功任务。单份合同不代表真实准确率。
- 另用 mock 服务替代系统打开动作，首次等待 15 秒超时，延长观察时间后启动回调返回的端口可访问，`/app/` 返回 200。未操作 Finder、浏览器或文本编辑器，未验收无缓存联网安装、签名和公证。在线推理 NOT_RUN。正式发布仍受[发布检查](release.md)约束。
