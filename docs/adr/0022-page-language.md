# ADR 0022 · 逐页选择识别语言并保留可复核的来源

CPU E09，适用于自动模板和采购收据。双引擎策略独立，见 [ADR 0021](0021-dual-evidence.md)。

## 为什么按页决定

同一批次或文件里可能同时出现中英文单据。英文收据在简体中文模型下出现过税率多识别一个字符的情况。模板选择发生在识别之后，因此初读不能把模型猜出的模板当作先验。先检查文字层，再使用方向校正后的像素做有限的印刷字形判断。此步骤不调用额外 OCR 或大模型。

## 选择顺序

1. `page_languages` 指定页面强制从像素识别。其他页保留原来的 PDF 文字层策略。原生解析免 OCR 的页面不显示语言读数。
2. 未指定页面的 E09 任务只有在 `languages=auto` 且选择自动模板或采购收据时启用 `latin-shapes-v1`。固定语言、其他模板和其他引擎保持原策略。原图只读，诊断缩略图不替代识别输入。
3. 诊断图最长边不超过 1800 像素。组件总数大于 25000、有效组件大于 2400、过暗或过空时放弃判断。对候选形状比较字母、数字模板，数字参与排除。至少 45 个候选、28 个字母匹配、10 类字母、4 条独立行带且匹配占比达到三分之一。宽字形占比不得超过八分之一。若字母匹配占比达到五分之四，允许宽字形占比至五分之一，以适应粗体。满足条件时使用英文，其他情况回到简体中文。该启发式无法确定自然语言，混合文本可手动选中英混合。
4. 记录选择原因、有效组件、宽字形、匹配数和行数。它们只用于路由，不作为 OCR 置信度或第二份独立证据。请求指纹、识别缓存和局部重读使用实际语言。漂移特征区分固定、自动和手动策略。关键字段仍需审核。

## 操作与接口

CPU 环境准备 Tesseract、简体中文和英文语言包。默认文字层选项与具体运行配置一致。以下命令对第 2 页强制英文，其他页允许使用可信原生文字层。

```bash
omniocr parse receipts.pdf --profile cpu --auto-template --dpi auto \
  --languages auto --native-text auto --page-language 1=eng --out receipts-output
```

使用 `--native-text off` 强制全文件从图像识别。可多次提供 `--page-language`，索引从 0 开始，每页仅允许一次。CLI 和接口结果的 `page_languages` 仅包含成功使用 E09 的页面。批次显示各语言页数。

工作台选择「本页语言」，在页签中逐页调整，确认后从原件新建整份任务。未修改页仍执行原策略。旧版本、原始候选和审核记录保留。新版本不沿用旧版审核授权。未提交的旋转与语言草稿分开确认。

- 从 API 调用 `POST /api/v1/jobs/{job_id}/page-languages`，设置身份和 `Idempotency-Key` 请求头。请求示例为 `{"pages":{"0":"chi_sim","1":"eng","2":"chi_sim+eng"}}`。首次返回 202，相同请求重放返回 200。将手动项改为 `inherit` 恢复文件策略。
- Python SDK 可用 `client.change_page_languages(job_id, {1: "eng"}, idempotency_key="language-1")`。每次不同意图应使用新键。新上传可在 options 内使用 `page_languages`，不接收 `inherit`。
- 限当前工作区内有任务创建、过程查看和敏感证据权限的用户。只允许最新可用 CPU 结果中成功识别的页面。分段结果、越界页、重复修改为原设置和过期版本均拒绝。文件含多张票据时先更正识别，再按页分段。

## 显式交叉核对

选中 MinerU 与 GLM-OCR 交叉核对后，工作台对每份文件固定准确模式、两路顺序和关闭原生文字层，离开后恢复原文字层与 DPI 选择。API 直接调用时 `{"engines":["E01","E02"],"mode":"accurate","native_text":"off","dpi":120}` 可用于获准的单页 A4 渲染。该组合未指定文字层时也走 OCR，显式指定 `auto` 仍尊重原生优先。DPI 必须与获准渲染摘要对应，200 万像素和 4 MiB 限额保持不变。原始图片不自动缩小。Paddle 无需启用。

## 验证边界

[两批同源对照](../benchmarks/README.md)各 12 份合成收据，测试 PDF、PNG 和 JPEG。两组使用相同生成器和版式，不能外推至手写、扫描噪声、其他语种或新业务。线上双引擎许可已经关闭，本阶段只在本机用模拟接口检查双路派发。

## English

Use `--languages auto --auto-template` for page-level CPU routing. A repeatable `--page-language 1=eng` forces visual OCR on page two. Other pages retain the chosen text layer policy. The SDK method above creates a new run from the original. Pass `inherit` to remove a manual override. Review decisions stay with their original revision. The separate, opt-in MinerU and GLM-OCR workflow requires an approved input and matching raster. Explicit cross-checks use both image readers even when a PDF contains trusted text.
