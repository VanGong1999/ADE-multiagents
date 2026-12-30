# Phase 165 · 跨文件条款问答 / Contract clause lookup

批次中打开「按字段对照」和「跨文件查证」，勾选需要比较的版本，选择「条款问答」。可点击主题示例或输入中英文问题。每份文件分别展示来源，点击原文返回相应版本的物理页。可在两份文件中分别点「核对原图」并排查看。

| 主题 | 示例 |
|---|---|
| 付款、交付 | 什么时候付款？ / When is delivery due? |
| 保修、违约 | 质保期多长？ / What happens after a breach? |
| 续约、解除 | 是否自动续签？ / How can I terminate? |
| 争议、保密 | 争议由哪个法院管辖？ / What must stay confidential? |

## 回答范围

本机按主题词查找同义表达。例如问付款也会检索支付、尾款和结清。只选择一个主题，不识别限定的当事人、具体时间条件或跨文件的优先关系。多主题或不支持的问题提示缩小范围。默认的「识别正文」仍逐字查找。

后端仅在当前任务、固定修订和授权可见的转录中查询。按语气词、句尾标点和长度优先展示不超过 240 个字符的原文。标题、长段、缺少结尾或条件不完整的文字可能仅作线索。不能确认答案时明确提示。逐条保留不同说法，不拼接相邻行、不判断哪份约定生效。一个主题下的引文可能没有回答全部细节，需核对前后文。既有文字来自 OCR，带有定位框也可能误读。

The local question mode retrieves source quotes for eight topics in English and Chinese. It uses term matching and ranks sentence-like units ahead of leads. It does not determine which terms control. Search one topic at a time. Use the original image to check the wording and context.

## 接口

向原有 `POST /api/v1/jobs/{job_id}/source-search` 传入如下请求。省略 mode 时保持原行为。每次最多返回 12 条，offset 为已读取条数。question 模式另返回 topic、statements 和逐条 lead。topic 为空表示未识别出单一支持主题。statements 是优先展示的原文总数，包含尚未翻到的页。未获授权、文件版本不匹配或请求失败均不能作为没有相关约定的证明。

```json
{"revision": 1, "query": "什么时候付款？", "mode": "question", "offset": 0}
```

## 离线验证

使用本机 SSD 11 份去重开发合同的现有结果，核对来源摘要，共 81 页。每份查询 8 个主题和一个不支持的问题。首轮诊断脚本将 SQLite 数据库作为不可变文件读取，未能匹配已有记录。改为只读连接并备份到临时工作区后，99 次查询均通过版本、文档归属、分页与重复检查。25 次找到优先展示的引文，23 次仅有线索。共 389 项，逐项验证匹配文字和原始转录单元及定位框，其中 61 项完整引文首尾与原单元逐字相同。没有进行独立人工语义或法律判断。

后端原文检索、权限投影及 OpenAPI 13 项通过，前端 106 项通过。Chrome 合成混合批次验证仅查询选中文件、复合问题不作答、切回原文查找、取消与回到来源。生产构建、Ruff、mypy、[包复现与独立安装](evidence/phase-165/package.json)通过。未向外部模型发送原件或文字，未运行 PostgreSQL。正式发布仍受许可、依赖审计及独立人工评测限制。

另用新版安装包在本机隔离副本打开两份真实合同的既有批次，Chrome 验证条款问答、原图查看和精确版本跳转，未重复提交解析任务。
