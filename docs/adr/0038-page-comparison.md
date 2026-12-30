# 0038 · 批量核对 PDF 和图像读数

导入时可以为整批或单个文件选择「可信文字层 + 图像 OCR 核对」。普通电子 PDF 默认优先使用可信文字层。核对模式额外运行图像识别，会增加耗时和引擎预算。手动指定单页识别语言时，该页只走图像识别。没有可信文字层的页面不会因此增加一个来源。

API 任务选项使用 `native_text`，可选 `auto`、`verify`、`off`。命令行传 `--native-text verify`。在 CPU E09 模式下可加 `--scan-recovery`。核对模式搭配 v5 扫描修复时，工作进程使用 `recover5_hidden_v1` 检查隐藏文字扫描页。只有检测到字符和不可见文字对象、无可见文字对象、无矢量路径且估算图像覆盖率至少为 50% 的带文字页面，才可继续检测倾斜和修复条件。覆盖率按图像包围框面积求和，重叠可能高估。原图保留，纠偏沿用原有坐标变换和阈值，隐藏文字仍不可信。旧模式和旧修复策略保持原行为。

在「查看同批文件 → 处理步骤」按冲突、单来源等条件筛选当前列表，点击文件行的页数条打开合流节点。SDK 用 `jobs(batch_id=..., include_steps=True)` 读取 `progress.comparison`。无权限、没有合流记录或未请求步骤时，不把缺失统计当成零。

- `pages` 为已记录结果的页数。`agree`、`conflict`、`single_lineage`、`no_comparable_text`、`optional_missing` 按合流节点的最终分类互斥计数。
- `multiple_lineages` 单独统计至少两个独立来源的页面，和以上分类有重叠。同一来源重复读取只计一次，读数仍可能冲突。
- 来源一致不能证明正确。审核时可双击原图放大、拖动或用方向键平移，按 Home 复位。切换证据会重新定位。关键字段仍须按风险和证据规则审核。

Source diversity measures coverage. It does not measure accuracy. The optional PDF cross-check preserves trust gates, original artifacts and review requirements.
