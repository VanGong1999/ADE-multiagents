# Phase 254 · 相同金额能否定位到不同明细行

[评分与选择规则](../adr/0171-repeated-items.md) · [旧版](evidence/phase-254/score.json) · [新版](evidence/phase-254/fixed.json) · [安装包核验](evidence/phase-254/package.json)

在 macOS 上用两版安装后的 CLI 执行相同命令。离线 CPU、双 OCR，关闭 PDF 文字层与修复。生成 4 份合同、4 份发票和 4 份中英文收据，覆盖 PDF、JPEG、PNG 和 TIFF。每份收据最后一行重复首行，两份收据还交换了单价和金额列。

```sh
python -m tools.check_document_batch --mixed-scans --repeat-items --seed 25400 --engine E04 --cross-check E09 --cli omniocr
```

|检查|Phase 253|Phase 254|
|---|---:|---:|
|模板路由|12/12|12/12|
|明细原文及行列|94/94|94/94|
|全部字段含明细，值及引用均通过|180/182|182/182|
|严格评测退出码|1|0|

旧版遗漏一处签署人、一处收据税率。新版使用实际存在的完整签字人原行并保留复核，收据模板接受连写的 TaxRate。新增错行反例在数值相同、引用原文也匹配时仍能拒绝错误位置。每轮均核验来源摘要及导出档案。

先复现签署人与税率相关 6 项失败，修复后定向 18 项通过。综合回归 552 项通过，过滤 1 项，1 条 Starlette 弃用警告。Ruff、mypy、39 项依赖及 4 项制品校验通过。此次为同一合成开发批次修复前后对照，不代表真实合同准确率。未运行 Linux 和在线推理。[发布限制](release.md)仍有效。
