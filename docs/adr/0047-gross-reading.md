# 0047 · 含税金额核对 / Tax-inclusive contract prices

## 适用范围

采购合同新增合同价格、技术服务报酬总额、技术咨询报酬总额、技术服务费总额四种条款。要求有完整的人民币大写、小写金额与含税标记。支持条款号、横线、同一行和相邻两行。数字必须完整落在同一行，跨行时沿用原页、同栏、同一块和行距限制。标题、分期和暂定价格不能单独提供总价依据。

大小写不一致或大写无法解析时，金额标准值留空。有明确不含税价和税额时额外检查两项之和。即使大小写一致，税额加总不符时也要复核。不得从税额倒算缺失总价。

## 操作

启用[合同金额局部核对](0044-regional-price.md)，在批次审核中选择总金额，再打开 GLM-OCR 线索。局部图可能同时包含含税价和不含税价，审核卡片优先显示满足严格条款格式的含税读数。

若已查看的首读文字中有对应小写，且其位置能在局部图中核实，审核卡片会列出 Tesseract 原文。点击首读数字定位行，点击放大按钮返回局部原图。局部大小写相符和两个引擎读数相符分别展示。发现数字冲突时不提供该对比中的一键草稿。审核人仍需选择原图证据，金额仍按关键字段流程处理。

## Evidence boundaries

Only a literal pair in a complete, attributed price clause may supply the field. A local GLM crop can expose a review lead when the main extraction is missing or unsupported. Its box describes the input region. It cannot assign character-level geometry, fill a total or approve the field. An independent figure requires a visible, native Tesseract line inside the crop and the same price role. The review receipt binds the comparison and its source handles.
