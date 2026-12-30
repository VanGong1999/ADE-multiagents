# Phase 138 · 防止批量下载使用过期的审核预览

预览时有 8 项待审核，同事认领或提出金额更正后仍可能是 8 项。原先只核对任务是否最新以及打包中的有效决议，无法发现预览到点击下载这段时间里的变化。现在工作台在提交时附上每份文件的审核版本，打包前后均核对。收到冲突后保留选择，用户可以刷新、核对再下载。

![已安装工作台拦截旧预览](evidence/phase-138/stale.png)

[实现与限制](../adr/0072-visual-crosscheck.md) · [工作台和 SDK 用法](../../WORKBENCH.md)

## 实测

- 安装[验证后的包](evidence/phase-138/package.json)，工作台 HTTP 200。通过 Chrome 在独立 CPU 工作区串行上传合成合同 PDF、表格 PDF 和库存 PNG。3 份均成功。预览后用另一请求认领待审项成功，旧预览下载返回 409，没有生成下载回执。刷新并手动下载中英文两份 ZIP，均通过摘要核验。
- 独立读取工作簿 XML 与工作区记录，按任务、版本和页码核对来源，并逐项核对待审 ID。[两份导出](evidence/phase-138/downloads.json)均为 3 份文件、5 页、8 个待审项，其中 3 页有双 OCR 读数。该结果衡量导出一致性，不推算识别准确率。
- 本机 Tesseract 合成小额合同测试中，在单文件生成后认领任务，批量打包被拦截。第一位和第二位审核员提交更正后旧预览均失效。初次测试先看证据后认领，旧凭据被正确拒绝。调整为认领后查看原图再更正，未改变凭据校验。
- 最终执行 `python -m pytest -q tests/contract/test_api.py tests/integration/test_amount_digit_alert.py -k 'batch or workbook or amount_digit'` 退出 0，13 项通过，未配置 PostgreSQL 跳过 2 项。覆盖显式历史版、缺失及多余标识和旧客户端。
- Ruff 检查和格式核对覆盖 src、tests、tools，mypy 323 个源文件通过。前端构建通过，83 项单测、4 项目标 Chrome 流程通过。外部推理 NOT_RUN。
- [当前代码的供应链检查](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51283368256/job/158416223594)报告 Pillow 13.0.0 的 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)。核对时未列修补版本。未豁免此项，完整 CI、独立质量评估和许可核定仍待完成。
