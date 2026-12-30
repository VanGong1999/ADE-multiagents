# 0088 · 跨格原文单列 / Unassigned table lines

既有工作区记录了跨格行数和冲突单元格，但没有直接关联行与格子。使用当前版本经过权限过滤的可见原子，排除已替换子树和已归入单元格的行。仅处理记录过跨格文字的有线表格，在同一物理页复用网格检测的相交阈值，检查未分配的行框与冲突格。相交仅是核对线索，保留原文和行框，不修改表格内容、单元格状态或人工结论。候选行数与记录不符、位置缺失或达到比较上限时提示核对原页。

完整结果的 table_crossings 只返回行与格子的 ID，界面从本版取原文。JSONL 表格块以 unassigned_lines 关联相应行块。Excel 保留原有表结构，增加 unassigned_lines 工作表，文本继续使用带引号前缀的内联字符串。为两种格式区分旧缓存与新渲染，外部格式名和旧下载地址不变。

Use the same authorized revision for every line and cell. Box overlap suggests where to inspect the source. It grants no cell assignment. Missing or incomplete links require page review. Existing exports stay available under their original identifiers.
