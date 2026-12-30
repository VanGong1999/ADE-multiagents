# 审批文件 / Approval files

真实动作仅在存在 `configs/approvals/<id>.yaml` 且未过期时启用（pytest `live` marker 同规则）。本目录默认只有本说明。

```yaml
id: A4
scope: deepseek_sample_verify
approved_by: <name>
window: {start: "<start-iso8601>", end: "<end-iso8601>"}
budget: {max_calls: 0, max_cost_cny: 0}
dataset_lineage: public:<dataset-id>
credential_ref: DEEPSEEK_API_KEY   # 变量名，不写值
kill_switch: configs/approvals/A4.disabled
```
