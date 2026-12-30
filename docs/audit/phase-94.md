# Phase 94 · 文号识别

2026-12-20，macOS arm64，CPU。使用公开权重与合成文件。未调用外部推理服务。

上一版在 JPEG 通知中把文号「〔2026〕」读成「[2026]」。单纯调整二值化或缩放无法稳定解决。初版复读策略还会在普通方括号上花掉重读机会。现在先检查上下端的斜角，再进入有限次的模型复读。[规则与边界](../adr/0061-notice-brackets.md)。

- [安装包表单实测](evidence/phase-94/E04.json) 3 张 JPEG 由 16/17 改善至 17/17。另 3 份带文字层 PDF 为 17/17。两组分开统计。
- [标点扩展样本](evidence/phase-94/brackets.json) 使用 8 行、4 类括号和 3 组 DPI 与 JPEG 质量设置，共 24 次行读取。逐字正确由 18 提升至 21。剩余 3 次均含六角括号，145 DPI 两次还丢失标签首字，210 DPI 一次保留初读。其他三类括号共 18 次均正确。该组在开发中用于调整判定逻辑，不能作为独立测试集。
- [混合文件](evidence/phase-94/mixed.json)和[发票](evidence/phase-94/invoice.json)的结果均与上轮相同。9 份混合文件全部可导出，4 份扫描发票共 66 项匹配。

[安装包](evidence/phase-94/package.json) · [命令与退出码](phase-94.json)。在模型环境中执行 `pytest -q tests/integration/test_notice_brackets.py` 可重现 180 DPI 组。该项经独立 OCR 工作进程执行，检查原文件未变化及每次替换的两次模型读数。
