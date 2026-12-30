# Phase 264 · 扫描合同包干价漏提

## 原因

本机真实开发合同有一处跨行大写包含疑似错字和下划线。200、250 DPI 的局部重读都不足以确认字形，保留原文和复核状态，没有把疑字换成与小写金额相符的字。

复查 [Phase 190](phase-190.md) 的合成扫描页发现另一类问题。数字保留时，“费用总额”“包干价”“人民币”“大写”仍可能同时漏字。单纯横向放大对 180 DPI 样本无效，改为[限定结构的整行二值化重读](../adr/0181-lump-label.md)。保留实测候选和原行坐标。

## Mac 离线开发对照

同一套 8 条首行在三个渲染条件下重用。200 DPI 无需触发。按逐字一致计分，另把识别到的每对相邻行送入合同规则核对。原始行框和所有续行未变化。

| DPI / JPEG 质量 | 旧版首行正确 | 新版首行正确 | 新版大小写一致 | 冲突 | 不可读 | 未配对 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 180 / 80 | 0 | 8 | 6 | 1 | 1 | 0 |
| 200 / 90 | 8 | 8 | 6 | 1 | 1 | 0 |
| 250 / 75 | 0 | 7 | 5 | 1 | 1 | 1 |

## 安装版 CLI

另生成四份合同，其中一份小写与大写相差 100 元。使用同一套字体和 PP-OCRv5 Mobile 权重，关闭 PDF 文字层。先对四份 PDF 批量解析，再对同内容的四张 JPEG 批量解析。按文件摘要匹配结果，检查数字、大写首行、续行三处的原文跨度和坐标。

旧版 local-10 的 PDF 四份均能核对，JPEG 四份均未能核对。初版 local-11 的 JPEG 找回两份，另两份在标签后的下划线上有分歧。local-12 允许另一视图缺少这两处排版下划线，要求选中观测完整保留原符号。具体案例用于调整规则，属于开发回归。

最终安装版 local-12 对 PDF、JPEG 各 4 份全部取得金额及跨行证据。每组 3 份金额与大写一致且需人工复核，另 1 份明确报告冲突，标准金额为空。逐一读取 JPEG 原始引擎记录，4 处选中行均来自真实重读候选，原始行框未变。

在已安装开发依赖、中文合成字体和 E04 权重的环境运行以下命令。每次使用新的目录。inspect 会核对来源和结果，未配对时单独列为 unresolved，并以非零状态退出。仅在测量旧版基线时可加 `--allow-unresolved`。

```bash
python tools/check_lump_batch.py generate var/lump-pdf
omniocr parse var/lump-pdf/*.pdf --profile cpu --template purchase_contract --native-text off --dpi 180 --var var/lump-pdf/work --out var/lump-pdf/out
python tools/check_lump_batch.py inspect var/lump-pdf
python tools/check_lump_batch.py generate var/lump-scan --scan
omniocr parse var/lump-scan/*.jpg --profile cpu --template purchase_contract --native-text off --dpi 180 --var var/lump-scan/work --out var/lump-scan/out
python tools/check_lump_batch.py inspect var/lump-scan --scan
```

Mock 与单元检查共 213 项通过，Ruff、mypy 和 Mac 安装包校验通过。离线结果仅反映上述测试条件，无法推算真实合同准确率。在线调用和 Linux 未执行，整体[发布状态](release.md)不变。

[逐项数据](evidence/phase-264/amounts.json) · [安装包验证](evidence/phase-264/package.json) · [阶段记录](phase-264.json)
