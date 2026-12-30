# 0026 · 扫描修复和原件对照 / Guarded scan recovery

本地 CPU E09 · `scan-recovery-v1` · 实验选项，默认关闭

## 怎么用

- **批量导入**。在 CPU 工作台选择 PDF 或图片，勾选「运动模糊与红章修复 · 实验」，同时启用小角度纠偏。只需纠偏时单独选「自动拉正倾斜扫描件」。批次列表会显示实际纠偏和使用修复图的页数，两者可能重叠。
- **已有文件**。打开最新 CPU 结果，在原图上方选择「扫描纠偏 → 试用扫描修复并重跑」。整份文件从原件重新处理，原版本和历史审核保留。新版本可关闭修复和纠偏后重跑。分段结果不能单独发起重跑。
- **核对证据**。在工作台或审核原图打开「扫描修复」，选择金额所在行并放大，查看运动模糊或红章干扰。左侧为纠偏和修复前的页面，若先应用了直角转向，则从转向后的页面开始对照。右侧为 OCR 输入。审核入口只读，不能在对照弹窗发起重跑。
- **实测范围**。评测擂台 → 抽取效果对照 → 修复前后。两批固定版式合成合同按同图配对，统计合同编号和金额。全部留空的遮挡金额单列。不能据此推算生产准确率。

## 调用

```bash
omniocr parse scan.png --profile cpu --template purchase_contract --scan-recovery --out var/scan-result
```

```python
job = client.submit("scan.png", options={
    "scan_recovery": True, "languages": "auto", "schema": {"template": "purchase_contract"}
})
# Existing completed CPU job, using the current original revision
rerun = client.set_deskew(previous_job_id, True, scan_recovery=True)
```

原始请求使用布尔值 `scan_recovery`，不能与显式 `deskew=false` 同用。重跑接口为 `POST /api/v1/jobs/{job_id}/deskew`，传入 `{"enabled":true,"scan_recovery":true}`。仅纠偏时省略第二个参数。关掉两项时传入 `{"enabled":false}`。提交前核对账号和最新版本。可从 `document.pages[].deskew.recovery` 查看决策，修复图的引用和摘要分别为 `recovery_artifact_id` 和 `ocr_sha256`。仅在修复实际生效且当前有证据权限时可调取。既有页面图像仍保留印章与原有笔画。

## 算法和权限边界

1. 使用 [CV02](0023-deskew.md) 的倾斜角、增益和残差检查，记录正逆映射。带文字层的 PDF 页、含透明通道的页面或已使用表格线变体时，跳过附加修复。附加修复要求短边至少 180、长边至多 6400、最多 1200 万像素。
2. 只对单个近圆红色轮廓、内部有红墨、色差稳定且纸张与暗字的红通道强度可分的区域做局部强度拉伸。检测前限制红色面积和像素跳变数。无法可靠区分的不透明印章、多个章和复杂颜色退回原视图。禁止补画文字或以处理图判断印章真伪。
3. 近灰度亮底页面通过方向梯度比和多行导数负相关估计匀速抖动长度，只处理水平或纵向、9–35 像素的奇数核。按条带做双倍宽度补边和带正则项的非生成式反卷积。过冲比为裁剪前低于 −45 或高于 300 的像素数与暗像素数之比，达到 3.5% 时弃用。相关强度与过冲比均不是 OCR 置信度。斜向手抖、失焦、强噪声和多种退化叠加未验证。通用 CV13 算子仍拒绝直接调用。
4. 修复图与页面同尺寸、同坐标。引擎只读取获准变体，记录实际输入、版本、摘要和父子关系，密钥、源文件与标注不传给修复算法。未过诊断门槛时放弃附加像素变换。启用修复后关键字段一律不自动放行。修复图没有独立投票权，无法从原图核验时应保持待审并索取更清晰的原件。

## Reproduction

Use the repository root, its Python environment, local fonts and Tesseract language packs. Supply unused output filenames. Development checks each input against the previous frozen report. Confirmation generates a new set of synthetic sources and runs both modes. Grading uses the normalized value, its raw text slice and page polygon. Human scoring and polygon IoU remain unmeasured.

```bash
OMP_THREAD_LIMIT=2 python -m tools.evaluate_scan_recovery development var/recovery-dev.json
OMP_THREAD_LIMIT=2 python -m tools.evaluate_scan_recovery confirmation var/recovery-check.json
python tools/build_extraction_study.py --check-deskew
```
