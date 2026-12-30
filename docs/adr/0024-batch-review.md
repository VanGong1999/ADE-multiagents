# 0024 · 跨文件审核与原页核验 / Batch review and page evidence

批量上传后，审核人常要先检查整批的金额，再看各份文件漏读了哪些位置。重复打开单个工作台容易丢失当前进度。参考 [LandingAI 抽取结果的来源引用](https://docs.landing.ai/ade/ade-extract-response)和[解析结果的页面与区块](https://docs.landing.ai/ade/ade-json-response)，本地队列保留字段到原页的路径。系统自行控制审核权限和版本，不向该服务传送文件。

## 如何复核一批合同

1. 从导入结果或「任务 → 查看同批文件」进入「批次审核」。选择「我可处理 → 总金额」，包括金额缺失、未识别或冲突。再选「金额异常」可收窄到数字位数、币种前缀和大小写等专项警报。左侧可按文件收窄范围，顶部统计仍覆盖整批。队列示例
2. 认领后点击「查看证据」。核对原图、首次结果和局部重读。假如原图是 145,080.32，首次少了一位，可以将重读结果填入更正草稿。提交前确认币种、金额归属和小数点。切换审核项或筛选时，系统会询问是否舍弃未提交草稿。金额核对
3. 需要双人确认时，另一名有权审核的人员打开「待二审」，独立核对证据。意见不一致时由第三人仲裁。提交文件的人不能审批自己的任务。只有最终生效的更正才进入复核结果和默认 JSON 导出。
4. 筛选「页面与漏识别」，逐个点击原图区域检查。框内可能没有机器文字。多组区域需依次加载。审核收据只能证明系统向该账号返回了哪些证据，仍需人工阅读。
5. 完成一项后可以转到下一项。重跑产生新版本时刷新队列，每份文件展示最新已发布且未清除版本的审核项。解析失败的文件请回批次任务列表查看。没有待审项不能证明全批解析成功。

## API and evidence boundaries

Open `#/reviews/batch/{batch_id}` or call `GET /api/v1/batches/{batch_id}/reviews` with the batch ID returned by the job. The SDK accepts the same filters. Listing does not claim work.

```python
batch_id = client.job(job_id)["batch_id"]
result = client.batch_reviews(batch_id, queue="available", focus="amount", limit=30)
print(result["matched"], result["counts"]["files"])
if result["next_cursor"]:
    following = client.batch_reviews(
        batch_id, queue="available", focus="amount", limit=30, cursor=result["next_cursor"]
    )
```

- Optional `focus` accepts `amount`, `contract_no`, `sign_date`, `parties`, `signer` or `field_conflict`. Amount matches the scalar amount and total fields, including split records. Individual line items are excluded. Field conflicts include any field carrying FIELD_CONFLICT and may overlap the other filters. The `focuses` counts use the selected queue and file, before filtering by focus or category. Switching focus in the UI clears the category and pagination while preserving the queue and file. For example, use `focus="amount", kind="missing"` to locate missing totals.
- Queues are pending, available, mine, second, arbitration and resolved. Their counts overlap. The files count covers distinct documents with pending work. The category counts use the queue, optional document and focus filters before the category filter. Each row belongs to one category, in precedence order amount, conflict, missing, page, field and other.
- The list requires jobs and reviews read access, carries no OCR values or review notes and returns up to 100 items per request. Aggregate counts and the page share one SQL snapshot. Refresh after changes by another reviewer. Each write checks current permission, scope, claim and version again.
- A coverage issue binds to its page. The server resolves the original render and region coordinates. When a response is partial, pass the preceding receipt ID as `previous_receipt_id` to load more. A different reviewer, version or source must restart. Coordinates provided by the browser cannot serve as proof. Missing fields and cross-engine differences keep their own evidence rules.
- Compare `GET /api/v1/jobs/{job_id}/result?view=extracted` with `?view=reviewed`. Proposals do not overwrite extraction history. This preview validates human handoff using synthetic documents. It does not measure real-world recognition rates.

## Amount review

The amount filter includes totals already located but still pending verification. The missing category selects only missing items within that group. Reviewers can compare numeric and uppercase amounts with tax and installment terms. Literal highlighting preserves OCR offsets and the entire source text. A keyword can overlap a currency prefix. It takes precedence only for those characters. No highlight supplies a normalized value or a decision. A tax rate following a possible price no longer lowers the page rank by itself. A preceding payment or tax qualifier still lowers the rank.

A split price clue can include the label's context_atom for a missing field with evidence access. Opening it fetches at most two preceding and two following lines on the current page. A separate selection and receipt remain mandatory. The return action searches for the keyword across that page.
