# ADR 0076 · 按服务器回执恢复上传 / Upload recovery

## 为什么需要回执

上传过程中浏览器收到超时、用户误刷新、标签页内重新登录，都可能发生在服务器已保存某个文件之后。根据最后一个浏览器提示判断哪些文件该重传，可能重复建任务。请求失败也可能意味着文件根本没有送达。

## 用户操作

提交至少两份通过文件检查的原件。看到进度已记录后，如果刷新中断，在同一标签页、同一工作台地址，用原账号登录并进入「导入」。点击「核对上传回执」，可以查看服务器已收到的文件，或者直接打开原批次。

可以从不同文件夹分次选择待补交文件，也可以整批重选，顺序不限。工作台核对文件名和内容，恢复原提交顺序、逐份设置及串行选项。核对后点击提交。完全相同的多份原件会按选择份数匹配。已提交文件不会再次发送。所有文件均已收到时直接回到原任务列表。

每次补选前刷新服务器回执。此前匹配的文件只保留在标签页内存中，遇到错误文件时保留之前的选择，不合并出错的这一组。通过回执新确认的提交只更新恢复记录中的确认标记，不延长有效期。重复刷新后，如果已确认的回执消失，暂停恢复。

如果工作区模型、模板或文件已变化，请先在任务中心核对。选择「放弃恢复」只删除本标签页的记录，服务器上的任务保留。浏览器关闭、服务地址变化、存储不可用或超过 24 小时后，需从任务中心核对已提交文件。未点击提交的选择、未通过本地检查的文件以及提交后尚未再次提交的新设置不包含在记录内。

## 数据边界

- 每个账号和工作区在当前标签页保留一个批次的恢复信息。只写入提交选项、随机请求键、批次键、确认状态、时间及带批次随机值的文件摘要。摘要包含文件名、大小和按顺序计算的每 1 MiB 分块摘要。无需把大文件一次性加载进内存。摘要只用于浏览器内比对，不代替服务端原件摘要。
- 标签页存储不保存文件内容、文件名、OCR 文本或 API 密钥。下次读取时拒绝过期及格式非法的记录。浏览器缺少 Web Crypto 或禁用存储时，明确提示恢复不可用，仍可正常提交。
- `POST /api/v1/uploads/receipts` 是只读查询。请求体包含 `batch_key` 和 1 至 20 个互异的网页提交键 `keys`。同时要求任务创建、读取权限。按当前租户、工作区、提交者、原批次及原件有效状态查询。返回 `batch_id` 和按请求顺序排列的 `items`。每一项为任务 ID、文档 ID、文件名和字节数，或空值。查询不新建任务，不返回原件摘要。
- 已确认的文件如果无法再核实，停止恢复。漏收响应时重新核对，最终提交仍使用原幂等键。服务端文件内容和选项校验继续生效。恢复单位为单份文件，未完成的单个文件仍需完整传输。

## English

After a reload, sign back in to the same workspace in the same browser tab. Open Import and check upload receipts. Select the remaining originals in one or more steps, or select the whole batch in any order. Review the settings and submit. Previously received files are skipped. The tab keeps a 24-hour hint for the last submitted batch, without file bytes, filenames or credentials. Closing the tab or changing the server address can make recovery unavailable. Check the Job center in that case.
