# Phase 82 · 同批多引擎与发票明细

在 Mac 本地 CPU 上用合成文件复验，禁用 PDF 文字层。以下是开发回归样本，已用于定位问题，不代表新发票的准确率。没有向外部服务发送原件或 OCR 内容。

## 上传到下载

[浏览器实测](evidence/phase-82/mixed.png)和[数值与失败字段](evidence/phase-82/mixed-engines.json)。从导入页一次提交合同、收据、发票，分别选本地 MinerU 4 Basic、PP-OCRv5 Mobile、Tesseract，核对导出结果里的实际候选引擎，校验下载 ZIP 的 CRC、文件名和每份 JSON 的 SHA-256。两次均成功提交、解析和打包。第一轮有原文位置且标准值相同的字段为 6/6、19/19、10/15。第二轮将发票单独指定为增值税模板、简体中文、200 DPI，得到 6/6、19/19、15/15。

同一张发票上，仅把自动模式分辨率提高到 300 DPI，虽然 15 个标准值都相同，但总价来自加法，只有 14 个有原文依据。保留人工复核，支持[按文件调整](../adr/0052-mixed-engines.md)。

## 四张新发票

用 generate_invoice 的 820–823 四个种子依次生成一至四行明细。第三张故意在票面总价加一分钱，第四张包含竖排双方信息。计入模板覆盖的 36 个主字段及 30 个行字段。单行税额不在模板中，不计入分母。匹配要求标准值相同、证据有多边形，且原文区间逐字等于抽取原值。未量化框与人工框的重合率。

| 本地路径 | 可定位且标准值相同 | 观察 |
| --- | ---: | --- |
| Tesseract 自动模板，250 DPI | 64/66 | 一项总价、一项销售方未匹配 |
| Tesseract 简体中文发票，200 DPI | 52/66 → 54/66 | 竖排样本漏读前两行，修复后第 3、4 行金额保持原位，仍有 12 项未匹配 |
| PP-OCRv5 Mobile，200 DPI | 63/66 → 66/66 | 一张票的完整品名表头漏顿号。仅在表头比较时兼容，原文不变 |
| MinerU 4 Basic，200 DPI | 51/66 → 64/66 → 66/66 | 单元格内部墨迹排除错误空白判断。随后核对同一行中紧邻的竖排角色，分开名称与税号 |

保留批次默认值和候选记录。只有表格结构和边界匹配，才允许用独立网格定位模型单元格，定位仍为估算。空白、冲突或缺乏角色证据时不能凭计算值补全。两种模型均保留印刷总价，第三张保留 DERIVATION_MISMATCH。

## 复验

配置本地引擎后执行以下命令。程序在临时工作区生成四份 PDF，走真实批量 CLI，逐份调用 verify-export，并检查标准值、定位和总价冲突。任何遗漏、多余字段或错误的冲突标记都返回非零退出码。

```bash
.venv/bin/python tools/check_invoice_batch.py --engine E04 --cli "$PWD/.venv/bin/omniocr"
.venv/bin/python tools/check_invoice_batch.py --engine E01 --cli "$PWD/.venv/bin/omniocr"
```

[六种格式混合批次](evidence/phase-82/mixed-files.json)在最终安装包复验，九份文件十二页，逐份 ZIP 验证通过。多记录 TIFF 和无匹配模板的通用表格保留部分完成状态，另验证 TIFF 拆分后导出。

独立安装后复验通过，查看 [PP-OCRv5 报告](evidence/phase-82/E04.json)和 [MinerU 报告](evidence/phase-82/E01.json)。

[测试命令和范围](phase-82.json) · [预览包](evidence/phase-82/package.json)。未验证 PostgreSQL、线上服务、云端模型及并发压力，未公开发布。
