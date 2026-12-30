# Phase 93 · 采购合同与混合批次复验

2026-12-20，本地开发预览，macOS arm64，CPU。使用 TECLAST SSD 上的 PP-OCRv5 Mobile 和 MinerU 4.4.6 Basic，按批次串行执行。未调用 DeepSeek，未外发文件，未部署或发布。项目许可仍待确认。

## 从原始文件验证

在 [Phase 89](phase-89.md) 的同一批公开合同上比较。默认启用 PDF 文字层，并使用自动模板。对缺少连续页码的扫描件，另开工作目录指定采购合同模板。比较源文件摘要、合同编号、甲方、乙方、金额及其原文切片和多边形。金额按十进制数值比较，560860 和 560860.00 表示同一金额，保留原文精度。同时检查大写金额的证据和待审核状态。每个导出包执行 verify-export。

[提取规则及限制](../adr/0060-procurement-fields.md) · [安装包校验](evidence/phase-93/package.json) · [执行记录](phase-93.json)

深圳合同在指定模板时，原版仅匹配甲方和乙方。新版从相同的 7 页原文件读出 4 项，均在第 1 页。编号保留中文、两侧括号与末尾的「号」。总价 560860 元和另一行的大写金额相符，未把 280430 元预付款当作总价。两处金额证据分别核对。编号与金额均待审核，另有一条关于合同价款变动的正文片段作为备选保留。该样本曾用于开发，不能作为独立准确率估计。

## 本机复验方法

文件下载来源、命名和样本范围见 [Phase 89](phase-89.md)。将 CLI 指向安装后的可执行文件，配置好本地模型。命令使用彼此独立的新目录。

```sh
"$CLI" parse --profile cpu --engine E04 --var "$WORK/explicit" --out "$OUT/explicit" \
  --template purchase_contract --native-text auto --languages auto --dpi 200 sz.pdf
"$CLI" parse --profile cpu --engine E04 --var "$WORK/auto" --out "$OUT/auto" \
  --auto-template --native-text auto --languages auto --dpi 200 nm.pdf sh.pdf sz.pdf
python -m tools.check_mixed_batch --cli "$CLI"
python -m tools.check_invoice_batch --engine E04 --cli "$CLI"
python -m tools.check_form_batch --engine E04 --cli "$CLI"
python -m tools.check_form_batch --engine E01 --cli "$CLI"
```

## 质量检查

新增测试初次运行 5 项失败，包括编号截断和把另一句价格当作缺失的大写续行。另加只引用年份的反例，修复前仍会通过字段归属校验。修复后采购条款、合同、金额大小写和模板路由专项共 251 项通过。并行启动的单元和安全选择集共 1137 项通过，1 项因 Darwin 进程差异跳过，24 项未选。该选择集早于最后的年份反例与归属修复。两组测试有重叠，不相加统计。

安装包实物 SHA-256 及 404 个应用文件与安装目录逐一匹配。工作台启动检查返回 200，PP-OCRv5 Mobile 为默认引擎，MinerU 与 Tesseract 也已加载。确认工作区无任务后关闭本次验证进程。

[混合批次](evidence/phase-93/mixed.json)和[扫描发票](evidence/phase-93/invoice.json)的结果分别与上轮逐字节一致。9 份混合文件有 7 份直接完成，另 2 份需分段或选择模板，导出包均通过校验。4 份合成发票共 66 个字段与预期及原文定位相符，保留第 3 份的总额冲突提醒。

## 公开文件对照

[三份原始 PDF 的逐项核对和源文件摘要](evidence/phase-93/public.json)。同一来源的不同运行不作为不同样本。这里的手动操作仅指定模板，没有输入答案。

| 公开文件 | 页数 | 自动模板 | 指定采购合同模板 |
|---|---:|---|---|
| 内蒙古协议供货 | 4 | 4/4，文字层 | 未重复运行 |
| 上海办公家具 | 9 | 4/4，文字层 | 未重复运行 |
| 深圳办公家具 | 7 | 0/4，扫描件缺少可靠页序，保留空缺 | 4/4，PP-OCRv5 Mobile |

合计自动模式 8/12，与上一轮相同。此次改进体现在指定模板后可提取的字段，不代表扫描件自动路由已解决。未将人工结果加入自动得分。关闭文字层的对照见 [Phase 90](phase-90.md)。

## 两种引擎

[PP-OCRv5 Mobile](evidence/phase-93/E04.json) 与 [MinerU Basic](evidence/phase-93/E01.json) 在三张合成 JPEG 上分别为 16/17 和 17/17。PP-OCRv5 把文号六角括号读成方括号，严格检查退出 1。三份带文字层的 PDF 在两套配置下均为 17/17。两次结果与上一轮各自的 JSON 逐字节一致。未据此改变默认引擎或推断总体准确率。

本地实测报告使用本轮混合批次、公开合同、发票和表单记录，另列此前的关闭文字层对照和金额控制组。Chrome 检查了 5 个标签页、5 张内嵌截图，页面无异常。完整安装包没有重跑全部集成测试。[Phase 92](phase-92.md) 的 5 项 Tesseract 失败仍未解决。
