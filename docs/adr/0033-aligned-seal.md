# ADR 0033 · 盖章和运动模糊后整页倾斜 / Motion on a rotated, stamped page

适用于本机 CPU、显式启用扫描修复的任务。新版任务固定 `scan-recovery-v5`，原任务按保存的 v1–v4 规则回放。工作台可从原件新建版本。仅处理透明红印与匀速直线拖影，保留原件和同坐标的带章对照图。

## 处理顺序

1. 先尝试已有的扫描方向恢复路径。未生成变体且原因为颜色时，复用单个红色环、印色一致性、背景锚点和黑字重叠检查。其他颜色笔迹、彩纸与多个章保留原样。
2. 在去除单一印色影响的灰度副本上测量倾角并纠偏，重新沿纸面水平与垂直轴测量拖影。沿用尺寸限制、边缘一致性、9–35 像素奇数长度、振铃、回投误差和纠偏残差检查。任何无法通过的检查均放弃对应的候选。
3. 对带章原图施加同一几何变换。用同方向、同长度的核估计章区墨色覆盖，再模拟一次拖影。只在平均残差不超过 5 灰度级且字迹、墨色均有支撑时恢复局部对比度。部分覆盖需通过该检查才可提交。记录的章区来自旋转前的色差包围框，用于导航。白底和字迹均不补绘。
4. 引擎输入与原件分开存放，按实际调用登记。名称进入复核，不将图像质量指标作为识别概率。

## 合同名称复核

`repair-rules-v12` 使用同一 E09 对低分中文名称行执行一次有预算的重采样。只在 v5、采购合同、中文、本机单引擎、已有唯一完整引文且无其他诊断占用时触发。签字人增加低于 70 的原生词分提示，公司名仍由低于 40 的词分触发。词分仅用于定位。重读比例为 3/5，边长对齐到 5 像素，保留逆映射。要求双向覆盖至少 85%，标签完全一致、名称等长且仅在原低分区域相差一字。

两次识别来自相同引擎。建议只出现在有权限的对应复核项，保留初读，收据绑定候选，决定前再次核验。没有改写原值、投票或放宽自动放行条件。缺字、多处差异、角色不符和不完整证据不提供建议。

## 复现 / Reproduction

```bash
python tools/evaluate_aligned_seals.py holdout /tmp/old.json --prior
python tools/evaluate_aligned_seals.py holdout /tmp/new.json
python tools/evaluate_aligned_seals.py names /tmp/names.json
python tools/build_combined_study.py --check
```

The first pair compares v4 and v5 on the same eight synthetic pages with two deliberately empty roles. A field must match its reference and be located in the document. The separate name regression uses previously seen controls. Drafts are excluded from automatic scores. No estimates of production risk are inferred. See [Phase 61](../benchmarks/README.md).

## 真实版式反馈 / Contract layout

`rules/5` 支持明确写出甲乙方的委托、承包与服务角色。角色在括号内外均可识别，须与甲乙方相符并找到完整机构名称。额外的角色标签在规则抽取和模型证据验证中共享同一边界，新增结果必须核对。单独一个“委托方”或“服务商”不能确定甲乙方。编号和签订日期冲突时，仅对有原文区间的候选展示差异区间。竖线标明该读数在此处缺少字符。未补字或合成标识符。

冻结对照数据使用 `rules/4`。后续真实版式调整单列，原有评测仍按采集时的规则显示。真实合同未经逐项人工标注，证据覆盖率不能用于推算抽取准确率。
