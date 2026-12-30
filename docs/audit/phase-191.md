# Phase 191 · 从源码包批量导出合同

前一版源码包缺少 README 和 WORKBENCH 直接链接的 143 个本地文件，包括 SDK 示例。补齐这些文件和两份 MLX 资源，保留明确的打包清单。新[打包报告](evidence/phase-191/package.json)记录 220 份文件的核验结果和归档摘要。范围见[决策](../adr/0109-sdk-distribution.md)。

## 离线本机实操

在有空格的新目录解压源码包，uv 使用已有缓存，PATH 不含 npm 或 Node。用 tools/workbench.py 指向外置盘 PP-OCRv5 Mobile，启动器复用已校验的前端，校验四个模型资源。以默认工作区密钥文件登录本机 CPU 服务。

用 synth-2-mac 种子 12 生成 PDF，种子 13 首页以两倍比例渲染为 PNG。预放同名 Excel，按 README 命令从包内运行示例。两项任务均成功，原文件字节未变，新增两份权限为 0600 的工作簿。ZIP 校验通过，openpyxl 重新打开 fields，分别核对合同编号、甲方、乙方、金额、日期、签署人。参考金额移除千位逗号后，规范值 12/12 相符。编号和金额仍标 needs_review。合成样例只用于功能验收。

## 回归

- `.venv/bin/pytest -q tests/e2e/test_fresh_client.py tests/unit/test_sdk_transport.py tests/unit/test_workbench_launcher.py` 退出 0，8 项通过，包含缺失中间文件、同名导出和两种登录方式。
- `.venv/bin/python tools/check_preview_package.py --out-dir var/phase191-preview --report docs/audit/evidence/phase-191/package.json` 退出 0。直接构建与源码包构建的 wheel 一致。
- Ruff 与 mypy 通过。外部调用、Linux、真实合同盲评未运行。仍为本地预览。
