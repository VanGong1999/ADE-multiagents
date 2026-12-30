# ADR 0093 · 批量导入保留不同解析设置

文件内容相同可能是用户在比较不同 OCR 读数。之前移除副本只按字节分组，会一起移除模板和纯图像 OCR 的对照项。

浏览器沿用分块比较，在内容完全相同的组内再按解析方案分组。分组包含模板、实际 OCR 参数与逐文件覆盖值。即使当前与批次默认值相同，手动指定的设置也应在用户更换批次默认值后继续生效。无法解析的方案不参与去重。已开始提交的队列和从草稿恢复的队列不显示整批移除操作。用户点击后才从队列移除多余行，不修改磁盘文件。

同名提示仅用于定位。显示时按 NFC 和不区分大小写的文件名分组，提交时保留原名。读取失败或比较未完成时不推测内容差异。按队列顺序显示同名序号，不将序号作为文档 ID。

Identical bytes may be intentional OCR comparisons. Keep the first occurrence per configuration, preserve explicit overrides, and never use filenames to infer byte equality.
