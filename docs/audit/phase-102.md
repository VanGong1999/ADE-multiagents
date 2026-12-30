# Phase 102 · 混合批次复核与空白发票

2026-12-20，macOS arm64，本地预览。使用 TECLAST SSD 的模型和本地 CPU。未连接在线推理服务，未推送或发布。未做高并发与专门的窄屏测试。

## 从上传到下载

独立安装环境使用新构建的 [wheel](evidence/phase-102/package.json)。真实 Chrome 从[试用文件](phase-100.md)的第一组一次上传 9 份共 12 页，覆盖 PDF、PNG、JPEG、WebP、BMP 和 TIFF。默认 PP-OCRv5 Mobile，允许使用 PDF 文字层。切换语言前后均未提前提交，点击提交后收到 9 个不同的任务 ID 与幂等键，逐份比对输入 SHA-256 和结果文件。7 份直接完成，2 份需要人工确认。

![队列为两种不同情况提供分段检查和选择模板两种操作](evidence/phase-102/guidance.png)

多页 TIFF 打开分段预览，普通表格打开模板选择。分别验证两个链接和目标组件。保留原来的勾选重跑操作。实现与边界见 [ADR 0065](../adr/0065-batch-follow-up.md)。

浏览器选择附加 Excel 汇总，使用响应摘要和 verify-export 校验下载包，任务顺序与上传顺序一致。解压并读取工作簿，确认 9 个不同文件各占一行，字段明细 90 行，有证据定位，无公式单元格。检查结果与同一批次的离线解析一致，预设冲突的合同金额和收据总计仍为空。[核对结果](evidence/phase-102/mixed-browser.json)。记录数表示导出范围，不代表识别正确数。

## 公开空白票样

[广西税务局公开的增值税电子专用发票票样](https://guangxi.chinatax.gov.cn/xxgk/zfxxgk_22500/fdzdgknr/zcfg_22514/zcwj_22515/202012/P020240319563645968391.pdf)。单独下载，核对 SHA-256。指定发票模板，禁用文字层。对两个不同的引擎分别执行以下命令，使用各自的新目录。

```sh
omniocr parse --profile cpu --engine "$ENGINE" --var "$ENGINE/work" --out "$ENGINE/out" \
  --template vat_invoice --native-text off --languages auto --dpi 200 blank.pdf
omniocr verify-export "$ENGINE/out/export.zip"
```

E04 和 E01 均完成 9 步。核对输入摘要和实际引擎，确认存在发票文字及识别候选，9 个字段的原始值和标准值均为空。两个导出包都通过校验。[核对清单](evidence/phase-102/blank.json)。这项检验只针对单份空白票样的误填风险。

## 回归与限制

[执行记录](phase-102.json)。首轮前端构建遇到翻译键类型错误，修正后构建成功，65 项单元测试、63 项浏览器回归和 3 项 CPU 浏览器专项分别通过。中英文各 9 页的[无障碍自动检查](evidence/phase-102/a11y.json)未报告问题。自动检查不能代替人工可用性评估。

本机启动器 HTTP 200，默认 E04，可选 E01、E09。确认工作区任务数为零后关闭测试服务。应用包内 Python 文件和前一轮一致，所有 Python 源码和本次前端构建文件已逐个比对。[上一轮后端回归](phase-101.md)的 5 项 Tesseract 失败保留，未重新运行完整后端套件。未确认开源许可。

## SSD 模型专项与本地演示包

加载 PP-OCRv5 Mobile 和 MinerU Basic，串行运行换引擎重读、模糊扫描件新版本、真实批量解析、收据预览、文号括号与段落金额专项。30 项通过，1 项因没有 PostgreSQL DSN 跳过。上次未配置模型而跳过的 7 项均在本次 SQLite 或本地 CPU 配置下通过。专项包含和上轮重叠的测试，不与上轮总数相加。

本机演示包包含报告、合成输入包、Excel、使用说明与 SHA-256 清单。重新解压后核对 25 份合成输入，逐个打开 6 个页签，确认 9 张内嵌图片完整，浏览器下载的 ZIP 与 Excel 和源文件逐字节相同。模型、运行环境、公开合同原件和本机配置均未打入演示包。
