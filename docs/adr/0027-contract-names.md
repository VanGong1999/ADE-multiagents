# ADR 0027 · 采购合同的名称归属 / Contract name attribution

## 问题

“甲方联系人”和“甲方（采购人）”都包含“甲方”。按标签子串取值会把联系人或括号里的角色当成公司名称。空白签字栏也可能把后续行的电话和盖章说明带进结果。

## 决定

- 采购合同的抽取规则升级到 `rules/4`。甲方、乙方和签字人共享一套标签和值的边界检查，兼容角色前置、后置、并排、上下行及 OCR 产生的重复左括号。仅在标签匹配时折叠括号，证据保留原文字符和位置。单独的“采购方”不能证明它是甲方。角色冲突、缺少明示标签及只有条款正文时保留空值。
- 规则与模型都必须引用完整的名称和正确的标签，跨行时还须属于同页同父块的相邻行，表格可以引用所在列的表头。原始字段、历史版本和人工复核路径保留。
- 模板的签字人字段仍为单值。多人签字时保留不同候选和 `FIELD_CONFLICT`，当前提取值仅供复核。工作台根据字符区间高亮原文，按已有证据粒度在图上定位。如果文本、页或区间无法对应，就隐藏该摘录。点击候选只改变查看位置。
- 可能漏掉无标签公司、非标准角色和多行折行名称。标签无法保证 OCR 字符无误。扫描修复仍为 CPU 实验选项，关键字段继续人工复核。

## 离线复现

在已配置 E09 中英文语言数据的开发环境执行。三份额外合成合同各生成 250 DPI 清晰图、17 像素水平运动模糊、半透明红章和倾斜图。每次仅改变修复开关。每张图按合同编号、金额、日期、甲方、乙方、签字人分别计分，有值须与真值一致、无冲突、原文切片匹配且有图框和已验证页，空值另列。历史 `rules/3` 仅保留[基线](../audit/evidence/phase-55/before.json)。

```bash
OMP_THREAD_LIMIT=2 python tools/evaluate_contract_layouts.py --out layouts.json
OMP_THREAD_LIMIT=2 python tools/evaluate_contract_layouts.py --mode off --out off.json
OMP_THREAD_LIMIT=2 python tools/evaluate_contract_layouts.py --mode on --out on.json
```

8 份开发合同的有值命中由 30/39 提至 39/39，9 个空值由全部误填变为全部留空。[关闭修复](../audit/evidence/phase-55/confirmation-off.json)和[开启修复](../audit/evidence/phase-55/confirmation-on.json)均使用新规则，额外 12 张合成图的有值命中由 39/60 提至 60/60，12 个空值在两次运行都留空。变体共享来源，不能据此估算生产准确率或风险上界。

## English

Rules and model proposals for purchase contracts require a complete literal name under the matching role. The workbench links conflicting names back to source lines without changing the review decision. Single-value signatures with different readings remain flagged for review. The paired CPU results cover synthetic scans only. Unlabelled or wrapped names may be missed.
