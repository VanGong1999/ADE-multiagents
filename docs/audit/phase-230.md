# Phase 230 · 批量 ZIP 下载范围

[设计记录](../adr/0147-batch-download-selection.md) · [Chrome 用例](../../web/e2e/upload-check.spec.ts) · [安装验收](evidence/phase-230/package.json)

![取消选择发票后，仅合同仍在下载范围](evidence/phase-230/selection-zh.png)

在 macOS 的隔离工作台中上传合成合同和发票，启用 Excel 汇总。浏览器拦住前两次 ZIP 请求以控制响应顺序，第三次请求交给本地服务。旧版在取消勾选发票后没有停止提示，新增用例失败。

新版在选择变化后停止两份文件的下载。再对单份合同手动停止一次，放行两个迟到响应并重试。三次请求文件数依次为 2、1、1，浏览器仅保存一次。追加中文切换及 verify-export 复验，确认 ZIP 清单中的任务编号仅对应合同。手动停止不会删除解析任务。

- 前端类型检查、构建和 135 项单元测试通过。
- Chrome 四项通过，覆盖选择变化和停止、被拒文件、Excel 冲突表超限恢复、PDF 搜索层缺失提示。中文核对为重复场景，不另计数。浏览器使用模拟 OCR。
- Mac 预览包另行执行 CPU 批次、39 项依赖、工作台资源和四项摘要检查。没有测量 OCR 准确率，未运行 Linux 或外部服务。[发布条件](release.md)不变。
