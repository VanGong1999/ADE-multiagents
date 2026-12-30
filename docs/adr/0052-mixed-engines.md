# 0052 · 混合批次逐份选择引擎与分辨率

合同、票据和图片可以一起上传。进入「导入」，选一组文件，设置批次模板「自动选模板 · 混合批次」。工作区启用多个本地引擎后，在文件名旁选择引擎。展开 PDF 下方的「调整分辨率」可单独设为 200、250、300 或 400 DPI。图片保留原始像素。

![逐文件设置示例](../audit/evidence/phase-82/mixed.png)

- 沿用批次的文件会随批次设置变化。显式选择的文件保留原选择。引擎不可用时，重新选择后再提交。下拉列表仅提供当前工作区已加载的本地引擎，受限的远程服务不能作为单份文件的覆盖项。
- [MinerU Basic](0051-mineru4.md) 读取渲染页，自动选择语言。PP-OCRv5 Mobile 支持中英文混排。Tesseract 可以手动指定语言。切换引擎时，用户原来选过的语言、文字层配置仍会保留，仅在受支持的路径中提交。
- 导入后查看每份的时间线，点开任务核对字段，勾选需要的结果打包下载。引擎名称表示请求设置，实际执行以时间线和结果中的候选记录为准。可信 PDF 文字层可能使页面跳过图像 OCR。
- 大幅面页面提高 DPI 会增加内存用量。仅在必要时逐份调整。表格行漏读时，如果所有提取项能唯一对应同一张逻辑表的不同数据行，字段路径保留源数据行序号，可能不连续。使用字段的 item.index 和 item.rows 核对行，不能按结果数量重新编号。SOURCE_ROW_GAP 提示检查前面可能遗漏的行。

## Per-file OCR

On Import, use automatic template selection for a mixed batch. Override the local engine or expand the resolution control for an individual PDF. Images keep their native resolution. Inspect the timeline for actual engine calls and compare fields to the page before downloading. Changing DPI can improve some readings and degrade others. For a single unambiguous logical table, preserve sparse item indices when earlier rows cannot be read.
