# 0041 · 批量核对格式异常与候选冲突

在「任务」打开同批文件，进入「批次审核」，选择「格式异常」。列表按审核项统计，同一项也可能属于「字段冲突」。这个视图按当前版本已有的审核原因筛选。旧版本未记录的原因不会被回填。

1. 查看左侧文件名和具体问题。切换文件前保存或放弃未提交的更正。
2. 选择「查看证据」。对照原件里的编号前缀、分隔符、易混淆的数字和字母。日期只有年月时，保留年月精度。
3. 候选没有标准值时，工作台仍展示 OCR 原文。点击候选定位来源。出现多个格式正确的编号时，核对标签及正文归属。候选截断时检查全文。
4. 按原有审核权限提出更正或驳回。关键字段仍需独立复核。

SDK 可调用 `client.batch_reviews(batch_id, focus="format_issue", queue="available")`。以返回的 `next_cursor` 继续翻页。行项目只含审核元数据，取证操作仍单独授权。Excel 的待审页提供常见格式异常的处理提示，保留原始原因代码。

## 选择规则

采购合同编号和签订日期有冲突时，优先展示证据完整、符合模板且没有异常提示的候选。同等条件沿用原来的来源及出现次数排序。发生冲突仍标记 FIELD_CONFLICT。无效候选和月份精度的日期均保留原始引用。候选列表最多十项，超出时优先保留不同读数，再补重复位置。完整 OCR 原文可在工作台查阅。

参考 [LandingAI ADE Extract](https://docs.landing.ai/ade/ade-extract) 保留解析阶段的元素标识和元数据。本项目使用自身的原文区间、页面、定位框和取证回执。候选排序不改写原始读数，也不提供准确率保证。

For a batch of jobs, select **Format issues** in Batch review. Open the evidence and check the original before correcting a field. A valid format does not resolve conflicting evidence.
