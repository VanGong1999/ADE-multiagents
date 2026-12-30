# 0048 · 含税金额核算 / Gross price reconciliation

采购合同中，只有明确的含税总价、未税价和税额才可用来核算。明细须完整标明人民币元。允许金额前后有空格，保留原始数字和标点，不拼接断开的数字。只出现税率或截断的明细时不显示算式。金额使用十进制定点计算。

审核面板分别显示区域内大小写、整页与局部数字、未税价加税额三种核对结果。即使两路数字相同，明细冲突时仍禁用该线索的一键草稿。局部结果不能直接更正原文。审核提交时重新读取候选并核对回执。主流程完整条款若加总不一致则保留证据、清空标准值并标记人工核查。

The review panel compares three independent conditions. Words and figures, readings across engines, and net plus tax may disagree. Only complete labelled amounts in yuan qualify. A discrepancy prevents draft reuse. A crop cannot replace a field citation or authorize acceptance.

## Phase 157 · 同时保留两项核对结论

在清空标准金额前，保存本轮提取的小写读数，分别与大写金额、明确标注的未税价及税额之和比较。任一冲突仍禁止直接接受。税额不符不能把可换算的大写标成疑字，大小写不一致也不能跳过税额核算。普通总价后紧跟的税额明细若数字内部有空格，不合并数字来支持该总价。

批次预览保留旧版首条提示 alert，同时返回白名单内的去重列表 alerts。隐藏字段和已有审核决定的字段均不返回原始警告。表内筛选按本页同一字段的警告数计数，不把不同字段的单条警告累加。审核队列 Excel 同列给出具体原因，完整代码另列。历史修订不重写。
