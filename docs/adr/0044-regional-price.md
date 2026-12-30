# 0044 · 采购合同金额局部核对 / Regional price review

## 操作

使用本机已配置的 GLM-OCR 服务端口，创建仅供本批 PDF 使用的私有目录。下例默认包含全部页，可重复添加 `--page 0`、`--page 2` 选取各文件的第 1、3 页。最多 20 份、合计 200 页。

```bash
omniocr glm-scope a.pdf b.pdf --price-bands --port "$OMNIOCR_GLM_PORT" --out ./var/prices-01 --minutes 30
omniocr serve --profile authorized-existing --var ./var/workspace --glm-scope ./var/prices-01
```

在批量上传中选择「合同金额局部核对」，确认模板为采购合同。工作台沿用清单选定的 200、250 或 300 DPI。裁片随分辨率调整，最大高度保持 640 像素。进入批次审核，选金额，点 GLM-OCR 线索，放大核实原图。提前停用可执行 `touch ./var/prices-01/disabled`。

## 边界

Tesseract 首读后，金额缺失、证据不足或数字无法解析时才考虑重读。仅按可定位的原始行选区。每页一次，每份最多八处，另受任务预算限制。校验源文档、页码与原图摘要后，在隔离进程重建选区。局部授权不能发送整页。未启用此选项时沿用原有整页核对路径。

v2 在获准页内优先选择有明确总价角色、人民币和大写标记的条款。已有定位的无效数字只在原审核范围内寻找更好的线索，保留原引文，最多选择与原定位数相同的区域，且不超过八处。存在多个冲突候选时，仅对无法解析且有明确总价条款的情形追加审核提示。审核请求以服务端记录的候选行补充对照，不扩大可读页面。

大小写一致或冲突只描述区域内文字关系。仅小写时保留未核实标记。发现保证金、税率等歧义时可仅展示区域。区域框指向送入的整条图像，无法精确定位字符。上述结果不填入总价，不作为关键字段放行依据。

## Decision

The optional local GLM grant binds each crop to an approved PDF page and its original raster. Select the purchase contract template and the regional price option in batch upload. Reviewers can inspect a matched or disputed pair, an unchecked decimal or just the image. A crop establishes neither ownership nor character geometry. The repair handoff retains the source and reading references. Hidden or modified readings cannot supply the review hint.
