# 0053 · 普通表格和多份单据

上传普通表格时，即使没有匹配到字段模板，识别结果仍然可用。打开任务，点击「查看表格原文」，可以跳转到指定页和表格。工作台显示有值、空白、待核对的单元格数量。点击单元格查看原图，选择「查看下一处待核对单元格」会跨页定位未读和冲突项。

![表格和单元格状态](../audit/evidence/phase-83/table.png)

有导出和原文权限时可直接下载 Excel。每张表格独立成页，p2_t1 表示原文第 2 页的第 1 张表。没有字段时首张表格排在 fields 页之前。存在未读或冲突单元格时，cell_review 页记录工作表名、单元格地址、状态和原文标识。已确认空白的单元格保持空白。网格分配按整个工作簿累计，最多一百万个位置。工作簿最多 200 个工作表，含复核页。超出时应分份导出或选择 JSON。

![两页 TIFF 分段预览](../audit/evidence/phase-83/split.png)

多页 PDF 或 TIFF 中有不同类别或重复的单据时，「字段」下会自动展开「单据分段」。点击预览行查看该段首张原图，核对页码和模板。需要把续页合入上一份时，取消该页的起始勾选。按分段提取后生成新版本，保留初次结果。跳过页和无法判断的内容仍需核对。

## Tables and records

Open the Tables tab to inspect cells even without a matching extraction schema. The workbook uses page and table indices in its sheet names. If present, cell_review lists unread or conflicting cells. A confirmed blank is distinct from an unread cell. On documents containing several records, verify the suggested page ranges and template names in Fields. Confirming the split creates a revision using existing OCR results.

## Phase 120 · 续表与文档边界

跨页表格有关联建议时，仍需独立检查是否为同一份发票。自动模板的新规则使用完整序列证据，目录摘要随之更新。表格界面按当前文档修订读取 graph 的 tables 投影，不返回完整关系图。若存在隐藏原子，不提供表头摘要。自动分析的关联保留初始特征，展示状态取当前关系修订；待复核不等于人工确认。参见[复测与限制](../audit/phase-120.md)。
