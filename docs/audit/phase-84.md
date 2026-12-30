# Phase 84 · 旋转、倾斜与模糊的批量扫描件

2026-12-20，macOS arm64，离线 CPU。采用开发回归样本，无盲测、线上模型或人工评分。没有推送或发布。

## 结果

[测试工具](../../tools/check_scan_batch.py)从合成 PDF 渲染 PNG、JPEG、PDF。包括 90° 小票、180° 合同、270° 发票、两份倾斜图和一份轻度模糊小票。两份小票来自同一原件。开启自动模板，关闭原生文本，200 DPI。按模板比较 93 项，要求标准值一致、有多边形、文本切片与原始字段相同。此检查不衡量框与人工标注的重合度。

| 引擎与处理 | 匹配且可定位 | 说明 |
|---|---:|---|
| PP-OCRv5 Mobile [原图](evidence/phase-84/before.json) | 31/93 | 未启用方向和纠偏 |
| PP-OCRv5 Mobile [校正](evidence/phase-84/mobile-verified.json) | 93/93 | 六个 ZIP 均校验通过 |
| PP-OCRv5 Mobile [额外开启扫描修复](evidence/phase-84/enhanced.json) | 93/93 | 这组没有触发运动模糊或红章修复 |
| MinerU 4 Basic [校正并淡化表格线](evidence/phase-84/mineru.json) | 79/93 | 倾斜小票上的表格框与网格边界不一致 |
| MinerU 4 Basic [校正并保留表格线](evidence/phase-84/mineru-fixed.json) | 93/93 | 小票从 5/19 恢复到 19/19，六个 ZIP 均校验通过 |

另用种子 846 至 849 的合同、收据、发票各四页作[正向对照](evidence/phase-84/control.json)，方向和纠偏算法均未改变方向或角度。Chrome 实测 PP-OCRv5 同批提交两张图，检查[导入、方向依据和原图对照](../adr/0054-local-scan.md)。

## 复现与限制

两种本地模型分别提交横向运动模糊合同，保留旧版并生成修复版，检查原始渲染摘要、识别副本摘要、金额及编号证据。首次确定性回放未识别本地录制适配器。修复后录制适配器限同引擎标识、同一 CPU 配置，回放只读取已有记录。多引擎拒绝共用这个选项。

Tesseract 的两项旧测试在 macOS 字体下未触发预期的模糊分支，其中一项直接读对了金额 11318.76。采用原参考字体后原断言通过。字体取自 Debian 的 fonts-dejavu-core 2.37-6 和 fonts-droid-fallback 6.0.1r16-1.1，解压到项目忽略目录，未安装系统包或打包字体。详见[命令及范围](phase-84.json)。

[最终预览包](evidence/phase-84/final-package.json)加入合成字体目录选项和文档后，重新安装并[复查混合批次](evidence/phase-84/mixed.json)。9 份文件共 12 页，6 种格式，检查分段、空值和导出清单。工作台 HTTP 200，三种 CPU 引擎均可选，默认 PP-OCRv5 Mobile。测试工作台已停止。
