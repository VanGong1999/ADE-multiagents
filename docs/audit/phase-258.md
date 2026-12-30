# Phase 258 · 批次内更正失败文件

此前加密、损坏 PDF 建任务后无法直接换文件，逐份提交还会因单个文件明确被拒收而停止。两个 Chrome 用例先复现问题，修复后通过。

[操作说明](../../WORKBENCH.md) · [设计与权限](../adr/0175-replace-failed-upload.md)

![Mac 本地安装后，成功合同和两份失败 PDF 的队列](evidence/phase-258/queue.png)

## 验收结果

| 范围 | 实测 |
| --- | --- |
| 前端 | npm run build、npm test -- --maxWorkers=2 均退出 0，31 个文件共 154 项通过 |
| Chrome 与模拟识别 | upload-check.spec.ts 全部 15 项通过。最终样式构建后复跑更正文件、明确拒收和损坏 PDF 提示三项，均通过。413 由浏览器模拟响应 |
| [Mac 安装包](evidence/phase-258/package.json) | check_preview_package.py --cpu-batch、uv pip check、shasum -a 256 -c SHA256SUMS 均退出 0 |
| [Chrome 与安装后 CPU 识别](evidence/phase-258/installed.json) | E09 本地 Tesseract 和合成样本，退出 0。首次提交正常合同 PDF、加密 PDF 和损坏 PDF。分别换入 PNG 发票、JPEG 收据，选择完仍只有 3 次请求。确认提交后累计 5 个独立提交键、同批 5 份文档，旧失败任务仍可查询。合同任务编号未变。verify-export 验证 ZIP 后逐项比对，恰好对应 3 个成功任务 |

更正操作仅限尚在导入队列、输入错误明确且无结果的失败任务。新文件需要重新提交。测试使用不同类型的替代样本验证文件身份和导出范围，不评估字段准确率。外部模型调用与 Linux 部署均未执行。正式发布状态见[发布检查](release.md)。
