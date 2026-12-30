# Phase 88 · 同一原件换引擎重读

2026-12-20，macOS arm64，离线 CPU，合成数据。[使用方法及界面](../adr/0057-local-reread.md)介绍了浏览器、SDK 和 API 的操作步骤。

在 Chrome 中上传倾斜的小票 JPEG，先用 PP-OCRv5 Mobile，再从最新结果切换到 MinerU 4.4.6 Basic。[两版读数](evidence/phase-88/browser.json)分别核对了 19 个标准值、文字切片和坐标，全部匹配，原件摘要一致，纠偏角度均为 3.5°。这些样本用于开发，不能估算真实票据的准确率。版本比较只统计提取结果，不会代替人工审核。

在 SQLite 上重读有文字层的 PDF，检查新版实际执行了 MinerU。另用 SQLite 和隔离 PostgreSQL 验证从 PP-OCRv5 切换到 Tesseract。覆盖来源、版本、重复提交、并行中的任务、旧版和权限限制。干净环境下 Tesseract 无法读 macOS 的 /tmp 符号链接路径，同一文件用实际路径可读。修正后重新在 TMPDIR=/tmp 下跑了提供方和路径回归。

在新环境安装[预览包](evidence/phase-88/package.json)，核对 wheel 摘要和前端入口，检查依赖，启动工作台，首页返回 200，三种本地引擎已加载，默认 E04。检查后关闭本次启动的进程。配置本地 E04 后用以下命令复验。

```sh
python -m tools.check_mixed_batch --cli var/phase88-env/bin/omniocr
```

[混合批次](evidence/phase-88/mixed.json)含 9 份文件共 12 页，覆盖 PDF、PNG、JPEG、WebP、BMP 和 TIFF。7 份直接成功，多记录 TIFF 分段后两份合同编号正确，通用表格没有匹配模板，保留部分完成状态。所有导出均通过校验。详见[命令记录](phase-88.json)。未测试真实在线服务，未对外发布。
