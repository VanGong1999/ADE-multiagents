# 0046 · 按文件审核 / Review by file

## 使用

进入「批次审核」，选择待核、可处理、已领取、二审、仲裁或已处理队列。点「按文件查看」浏览当前队列，覆盖整批文件，不沿用先前的单文件、字段或类型筛选。

- 「按问题」划分缺失、金额异常、OCR 分歧、页面、其他字段和其他问题。每条审核项只计入一个问题类别。
- 「按字段」显示当前页涉及的常用业务字段，另列冲突与格式异常。冲突、格式和业务字段可指向同一条记录。合计包含未单列的字段与页面审核项。
- 点文件名看该文件全部审核项。点非零数字定位到该文件和对应筛选，再点「查看证据」核对有来源的原图区域。未找到字段时按原图线索查找。更换文件前沿用草稿确认。

表中数字表示审核工作量，不能用于计算识别准确率。表格只列当前队列中有审核项的文件。没有审核项、失败或仍在处理的任务请在批次任务页查看。

## API

`GET /api/v1/batches/{batch_id}/reviews/files` 支持 `queue`、`limit`（默认 20，最多 100）、`after_document`。按文档 ID 翻页，同名文件分开显示。当前页为空且提供游标时汇总可能为空。分页期间审核状态可能变化。汇总与点击后的明细各自实时查询，写操作重新鉴权。

```python
page = client.batch_review_files(batch_id, queue="pending")
for file in page["files"]:
    if file["focuses"]["format_issue"]:
        review = client.batch_reviews(
            batch_id, document_id=file["document_id"], focus="format_issue"
        )
```

The file summary groups the latest visible reviews in the selected queue before pagination. It requires both job and review read access. It returns filenames, document IDs, revisions and counts without field values, raw OCR, reviewer notes or decision payloads. The established evidence and decision paths remain mandatory.

The review interaction follows the [LandingAI grounding guide](https://docs.landing.ai/dpt3/ground) for navigation from extracted fields to page evidence. No remote API is needed.
