# 0089 · 跨文件按单元格核对 / Table cells across files

批量 Excel 的「跨格原文」沿用单份导出的行和相交格，不将一行原文复制到多个单元格。每份文件沿用清单顺序、任务 ID 和固定版本。只要汇总表中有跨格原文，则单独列出，用户可单独关闭占用更多空间的单元格明细。权限沿用批次导出的敏感证据、任务读取、导出与审核读取检查。

启用明细后，按当前有效的物理表和单元格生成行，合并格仅记录左上角位置和占用范围。只对完整、无冲突、在行列上限内的网格推导表头路径和单位。原文与推导提示分栏，保留空白、未读和冲突。工作簿共享总单元格数和文本预算，超限明确失败，可减少文件或取消明细。清单校验涵盖整份汇总表。

In Jobs, the bulk action selects up to 20 loaded current results and requires a latest-version check at export. Individual selection still supports historical revisions. The optional table sheet preserves physical cell addresses, spans and literal readings. Derived labels are for review only.
