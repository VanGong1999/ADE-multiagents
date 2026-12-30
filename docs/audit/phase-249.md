# Phase 249 · 中文品名和独立数量列

[判定条件](../adr/0166-han-quantity-columns.md) · [安装包检查](evidence/phase-249/package.json)

Mac CPU 安装版 E04 与 E09 采用 audit，200 DPI，自动模板，关闭原生文字和修复，语言 chi_sim+eng。两版分别用对应环境的隔离 Python 运行 CLI。按 SHA-256 对照每份输入，核验所有导出 ZIP。

|开发样本|旧版值与引用|新版值与引用|
|---|---:|---:|
|[四张 JPEG 发票](evidence/phase-249/fresh.json)|58/66|66/66|
|[六份混合文件](evidence/phase-249/dual.json)，含 PDF、PNG、JPEG、TIFF|[86/86](evidence/phase-248/dual.json)|86/86|

四张发票 585 条原始候选的引擎、页、文字与框一致。修复的八处缺失位于两张发票，明细字段检查页码、行和列全部通过。读取持久化融合报告并校验摘要，14 个重叠列均一票并待审核，独立数量保留两票，没有自动放行。单次新安装包首批含加载时间 19.855 秒，上版已运行过的环境 6.256 秒，不作为性能通过依据。

## 复现

配置本地中文合成字体、E04 和 Tesseract 后，在项目开发环境运行下列命令。脚本仅生成测试数据。

```sh
python -m tools.check_jpeg_rows --cli omniocr
```

[五张 JPEG 合并回归](evidence/phase-249/jpeg.json)包含这四张及混合批次中一张发票的重新生成版本。共 14 行明细，87/87 个预期字段完全匹配且引用有效。与上述样本重叠，不能重复计数。样本均用于开发，无法推断独立真实合同的准确率。

新增回归先复现两项失败。修复后融合、定位和发票定向回归 254 项通过，一条 Starlette 弃用警告。Ruff、mypy、39 项安装依赖和四项制品摘要检查通过。未运行 Linux 或在线推理。[发布限制](release.md)仍有效。
