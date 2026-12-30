# ADR 0023 · 扫描纠偏与原图定位 / Deskew with source evidence

本地 CPU E09 可选功能。既有任务与其他引擎保留原设置。

## 使用

1. 导入扫描件，勾选「自动拉正倾斜扫描件」。若有横置或倒置页，可同时开启方向校正。已确认的人工转向优先。带文字层的 PDF 页、透明图片均跳过小角度纠偏。
2. 从批次查看校正数。工作台点击字段，再点「扫描纠偏」，查看两侧位置与局部放大。有整行定位时也可在弹窗选行。未纠偏页展示原因。过程页列出实际执行的步骤和表格处理。
3. 无需重新上传。在最新未分段的 CPU 结果上，授权用户可开启或关闭纠偏并重跑整份原件。先处理尚未提交的转向。新版本独立审核，旧证据保留。服务端校验来源、权限、任务状态、版本、幂等键和预算。
4. 上传选项为 `{"deskew":true}`，CLI 解析参数为 `--deskew`。重跑调用 `POST /api/v1/jobs/{job_id}/deskew`，请求体为 `{"enabled":true}` 或 `{"enabled":false}`，携带 `Idempotency-Key`。SDK 使用 `client.set_deskew(job_id, True, idempotency_key=key)`。返回新任务，需等任务完成再读结果。

## 识别与证据

- 先完成 EXIF 与直角旋转。CV02 在缩小的诊断图上检查文本分布和投影，粗估后以 0.05° 步长细化。仅当角度绝对值在 0.6° 到 12°、投影增益至少 1.3、校正后残差不超过 0.45° 且像素预算允许时应用。诊断指标不代表模型置信度。原分辨率扩展画布，保留校正前栅格。
- `cv02-profile-v1` 记录宽高、角度、证据、原因和变换。正角为逆时针。矩阵使用像素边界坐标，渲染时换算到像素中心。方向处理后的纠偏前页是矩阵的源域，OCR 多边形位于纠偏后页。PDF 使用组合变换回到原页面。高清区域从原始 PDF 重渲染，按逆映射取带边距的窗口，不把低分辨率裁片放大充作高清证据。
- 仅对已纠偏且不超过 1200 万像素的规则网格使用 CV24。边界需横竖连续支撑，跳过不规则表格。去线副本只进入 OCR，单独记录摘要、缓存变体及上下文引用。工作台、原始图像和表格结构保留原线。压线字符仍有误伤风险。多列、手写、透视和弯曲页需人工核验。
- 服务端按页验证原图父子关系。纠偏前图仅在结果提交后向有敏感证据权限的用户开放。去线副本不对外提供。重放比较摘要和变换，排除新生成的工件标识。
- 追加失败分析后，`repair-rules-v9` 对特定合同金额前缀混淆开启现有局部复读。仅向对应审核项提供完整单次读数，要求定位与原数字后缀匹配。禁止剥除前缀直接入账、拼接缺位或在发票复算中使用这条扩展。该事后回归样本不再作为后续规则的独立验证集。

## 复现 / Reproduction

Install the CPU profile with Chinese and English Tesseract data. In the source checkout run each command separately. The second pair uses upright controls. Compare normalized fields with matching raw spans and same-page polygons. These fixed-layout synthetic controls do not estimate real-world accuracy.

```bash
python tools/evaluate_deskew.py confirmation baseline
python tools/evaluate_deskew.py confirmation deskew
python tools/evaluate_deskew.py confirmation baseline --upright
python tools/evaluate_deskew.py confirmation deskew --upright
python tools/build_extraction_study.py --check-deskew
```
