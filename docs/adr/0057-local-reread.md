# 0057 · 从原件换引擎重读

当合同中的一行漏字、发票总额可疑，或想检查 PDF 文字层和实际图像是否一致时，可以在工作台用另一种本地引擎读取同一原件。已上传的文件无需再次选择。

1. 在最新结果顶部点「换引擎重读」。只有未分段、单本地引擎的 CPU 任务支持此操作。列表里只出现其他已加载且支持当前页面尺寸的本地引擎。先处理未提交的手动旋转。没有其他可用引擎时，检查 SSD、模型配置和页面大小。
2. 选引擎，确认「重读全部页面」。当前版本仍可打开。完成后新结果成为当前版本，原版和审核历史保留，新版需要重新审核。批次仍引用同一文档。
3. 转到「版本」，选择要对照的版本。面板显示实际返回读数的引擎和 PDF 文字层。点击变化字段回到当前版本的原文。要查看另一版的字段可打开对应的历史任务。

![选择另一种引擎](../audit/evidence/phase-88/reread.png)

重读会逐页处理原件，关闭 PDF 文字层，沿用原来的模板策略、分辨率、旋转和扫描修复。自动模板可能选择不同的模板。语言重新设为自动，不使用原先的逐页语言覆盖或高分辨率局部重读。重读过程中可以在「处理过程」查看实际步骤。

![同一张小票的两个版本](../audit/evidence/phase-88/versions.png)

比较以提取时的标准值为准，不混入后续人工决定。两版都有值时统计相同或不同，另列只有一版有值和两版均为空。分段文档比较以实际页范围和模板对齐。两版相同不能证明读数准确。金额、编号等仍应核对原文。

## API 和 Python SDK

查询完整任务结果的 `local_ocr.targets` 获取可用目标。使用 `POST /api/v1/jobs/{job_id}/local-ocr`，传入 `{"engine":"E01"}` 和唯一的 `Idempotency-Key`。首次成功返回 202，响应丢失后使用同一请求和同一键重试返回 200。任务进行中或已有新版时，新请求会被拒绝。需要读取任务、查看跟踪、读取敏感证据和创建任务权限。

```python
result = client.result(job_id)
targets = result.get("local_ocr", {}).get("targets", [])
if any(target["id"] == "E01" for target in targets):
    new = client.reread_local(job_id, "E01", idempotency_key=f"ocr-{job_id}-E01")
    print(new["job_id"])
```

## Reprocess with a different local engine

Open the latest unsplit CPU result, choose **Try another OCR engine**, and confirm the full-document run. The new revision reads the page images even for PDFs with selectable text. The Revisions tab compares extracted normalized values and reports the actual reading sources. Empty pairs do not count as matches. Previous decisions remain attached to their original revision.
