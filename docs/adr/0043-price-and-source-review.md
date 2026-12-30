# 0043 · 大小写同一行与整页数字核对

## 查看总价

在批次审核选择「总金额」，点击「查看证据」。采购合同出现「本合同总价为人民币（大写）伍万元整（￥60,000.00）」时，查看两个原文片段和大写换算结果。二者不一致时，标准值为空，必须对照原图更正或拒绝。换算值本身不能作为合同读数。

- 同一行可以承载两处不同引文。按 [LandingAI Ground Extracted Fields](https://docs.landing.ai/dpt3/ground) 的来源定位思路，保留原子、页号和实际可用的框。两个读数共用位置时，切换卡片只高亮唯一出现的文字，不拆分或伪造框。
- 仅在明确的合同总价标签后读取同一行内完整的一组人民币写法。检查括号、货币单位、数字分组和尾部，使用原始文本偏移。缺失、损坏或非标准大写不能通过数字反推。即使金额相符，也需要审核。
- 旧版本保留原提取结果。新规则只影响重新提取或新建的任务。

## 定位数字差异

在工作台「过程 → 整理版面与候选 → 整页数字比对」展开面板。按页筛选后，可查看多引擎中出现次数不同的数字。分别显示各引擎的计数和数字上下文。重复出现时可使用「上一处」「下一处」查看各次读数，跳转到对应原文行。同一行的多处读数共用该行定位框，在上下文中分别高亮。只有具备实际关联、原图和可用坐标的候选可以定位。逐行核对的文本搜索不改变整页计数。

对每张有可用原图的页面，按引擎分组可见行候选。同一候选 ID 仅计一次。保留前导零、常见分隔符、百分号和正负号。字词子节点不重复统计。相同数字可能属于不同字段，重读和格式也可能影响计数。数字面板不能改变全文合流、审核结论或置信度。

权限投影对隐藏区域采取保守策略。无法定位隐藏内容时移除该页的候选读数。具有边界时剔除无定位、退化框、重叠或直接关联的候选。可能减少可核对的候选。原始版本保持不变。

## English

Compare both printed CNY readings against the original document. A shared source box does not imply two independent readings. An inconsistent or unreadable pair stays on hold. In the process view, numeric differences compare occurrence counts by engine and page. Use Previous occurrence and Next occurrence to inspect repeated numbers. The highlight follows each token in its context. Image locations remain line-level. These counts are navigation hints only.
