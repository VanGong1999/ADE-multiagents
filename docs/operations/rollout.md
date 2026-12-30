# 受控发布与回退 / Controlled rollout and rollback (FR-31.4, FR-36.6)

实现：`omniocr.evaluation.rollout.RolloutLedger`（追加式 JSONL），`omniocr.calibration.upper_bound.acceptance_gate(active_refs=...)`，`omniocr.routing.drift`。测试：`tests/agent/test_rollout_controls.py`、`tests/integration/test_drift_fallback.py`。

## 两个循环 / Two loops

| 循环 | 触发 | 变更对象 | 固定不变 |
|---|---|---|---|
| 产品 / product | 已批准案例的坏样本（FR-30.4 `change_target=product`） | skill / schema / policy 新版本 | 评分器版本 |
| 评分器 / evaluator | 判分错误（`change_target=evaluator`） | rubric 新版本 | 产品输出（同一冻结数据集重新评分） |

一次 rollout 只改一侧（`ONE_SIDE_ONLY`）；两侧各有独立版本号与回退依据。A rollout changes exactly one side; the other side's ref is pinned in both arms.

## 步骤 / Steps

1. **预注册 / Preregister**：`register(RolloutPlan)` 写入主指标、`min_delta`、保护 slice、最大 slice 退化、基线 ref、提出人。计划摘要不可变（`PLAN_IMMUTABLE`）；基线必须是当前生效 ref。
2. **离线 / Offline**：`evaluate(stage="offline")` 比较两臂：ref 与计划一致、数据集摘要相同、分母相同（全分母）、主指标达标、保护 slice 不退化。否则 `fail` 并保留原因。
3. **影子/灰度 / Shadow, canary**：须先有离线通过（`OFFLINE_FIRST`），且必须提供获批数据与预算窗口引用；缺失时记录 `blocked: no_approved_window`。当前 A1、A3、A5–A8 未批准，因此本仓库只执行离线阶段。
4. **独立批准 / Independent approval**：批准人不能是提出人或运行人（`SELF_APPROVAL`）；任何失败结果都阻止批准（`GATE_FAILED`）。
5. **晋级 / Promote**：替换该侧生效 ref；与被替换 ref 绑定的校准记录（`CalibrationRecord.bound_to`）随即在 `acceptance_gate` 中报 `calibration_stale:<ref>`，自动接受关闭，直到在新 ref 下重新校准。
6. **回退 / Rollback**：需要原因与另一位批准人；恢复基线 ref，原校准记录重新适用。所有步骤追加到账本，不改写历史。

## 漂移安全默认 / Drift safe defaults

本地基线文件 `var/drift-baseline.json`（`DriftBaseline`，由 `build_baseline` 从获准开发集作业特征生成，人工放置；系统不会自动写入）记录来源类型、版式族、语言份额、模型 lineage@version 与策略版本。

- 作业特征超出基线支持、出现未见模型或策略版本变化，或最近窗口 TVD 超阈值：关闭自动接受**和**自动修复重读，诊断转人工（`drift_contracted`），原因写入 verify 输出。
- 无基线、窗口未测或样本不足：仅关闭自动接受（`no_drift_baseline` / `window_unknown`）。
- 漂移只会收缩行为；新模型只作为回退原因出现，不会被启用。评测运行不回写策略。

## 不做 / Not done here

不部署、不推送；影子与灰度需要获批窗口；生产 RPO/RTO 与发布审批由运维确定。
