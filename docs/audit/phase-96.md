# Phase 96 · 选模板前试读

2026-12-20，本地开发预览。支持在「字段」页切换手动模板、检查当前页可提取的原文、点击值回到原图。不会自动提交或保存预览。选择生成新版本时会重新解析原件，原版本和审核记录保留。[设计决定](../adr/0062-template-preview.md)。

![合成合同的三项预览](evidence/phase-96/preview.png)

浏览器测试第一次缺少 CPU 表格样本。补齐样本后证明原界面没有模板试读入口。修改后 Chrome 两个流程通过。第一项对没有分类依据的普通表格依次选采购合同和增值税发票，核对请求页码、返回模板和未持久化状态，确认没有提交重跑、分段或切换引擎。第二项使用只有甲乙方和金额的单页合成 PDF，预览合同、点击 18560 元、切换模板并检查旧值已移除。独立测试服务使用临时目录和本地随机端口。

```sh
npm --prefix web test
npm --prefix web run build
OMNIOCR_E2E_CPU=1 OMNIOCR_E2E_CHROME=1 OMNIOCR_E2E_TESS_BIN="$TESS_BIN" npm --prefix web run e2e -- template-preview.cpu.ts
```

[执行记录](phase-96.json) · [安装包核验](evidence/phase-96/package.json)。未部署，未推送，未调用外部推理服务。旧版 Tesseract 跨平台断言和补充验证见 [Phase 95](phase-95.md)。

## 安装验收

核对 wheel 内所有 Python 源文件与当前代码，以及构建后的全部网页资源。安装环境 404 个应用文件均逐字节匹配。启动器在本地随机端口返回 200，PP-OCRv5 Mobile 默认启用，MinerU 4.4.6 Basic 与 Tesseract 可切换，确认无任务后结束检查进程。

[表单](evidence/phase-96/E04.json)、[混合批次](evidence/phase-96/mixed.json)、[发票](evidence/phase-96/invoice.json)三份评估报告分别与 Phase 94 一致。PP-OCRv5 在 3 份合成 JPEG 上 17/17，3 份文字层 PDF 上 17/17。9 份混合文件的 9 个导出包完整，7 份直接完成。4 张合成发票 66 项匹配，检测到 1 张预设的票面冲突。独立标点组另见 [Phase 94](phase-94.md)，仍有 3 行未匹配。

本地多文件报告 5 个标签页、6 张内嵌截图的浏览器验证通过。报告的公开合同与 MinerU 对照沿用 Phase 93，关闭文字层的复测沿用 Phase 90，不将先前结果冒充本版新测试。
