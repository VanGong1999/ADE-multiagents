# Phase 89 · 多页政府采购合同

2026-12-20，macOS arm64，CPU。新增 3 份公开 PDF 共 20 页。按来源页人工核对合同编号、甲方、乙方和总金额。未把原件、个人联系方式或签章图片加入仓库。这里是用于排查问题的开发样本，未作为独立测评或放行依据。

## 文件与结果

- [内蒙古政府采购协议供货合同](https://ccgp-neimenggu.gov.cn/uploader/upload/commoninfo/2025/5/26/1748229004444_7619.pdf)，4 页。封面编号与第 2 页正文一致，连续页脚和末页单位名称支持合并。原 PDF 逐字符排版，冒号、短横线和小数点曾被拆到独立的行里。修复后，自动模式 4/4，总价 15600.00 元，大小写相符。
- [上海科技馆办公家具采购合同](https://jpg.zfcg.sh.gov.cn/sh-gov-open-doc/1035IC/c3eb97c9-408d-4143-befd-7d9076d2c91e.pdf)，9 页。页码和总页数均相符。支持带小节号的大写在前的金额后，自动模式 4/4，总价 1253530.00 元，大小写相符。
- [深圳市福田区办公家具采购合同](https://www.szft.gov.cn/attachment/0/812/812412/9047696.pdf)，7 页。扫描件未得到可靠的连续页码。自动模式保留 NO_SIGNAL，未抽取字段。另用上一版指定采购合同模板读出甲乙方，中文编号超出模板格式，金额大写跨行断开。人工指定结果与自动模式分开统计。

三份合同在 Phase 88 自动模式下均为部分完成。Phase 89 相同输入自动模式得到 8 项正确、4 项空缺。前两份使用 PDF_TEXT，第三份使用 PP-OCRv5 Mobile。这个变化主要来自文字层、模板选择和金额解析，不能当作模型字符准确率的提升。两份已读出的金额均保留待复核状态。

## 复验步骤

在 [逐份 JSON](evidence/phase-89/public.json) 核对三个源文件摘要，按上文顺序命名为 nm.pdf、sh.pdf、sz.pdf。安装 [本地预览包](evidence/phase-89/package.json) 并配置 E04，分别用空工作目录执行。

```sh
omniocr parse --profile cpu --engine E04 --var "$WORK" --out "$OUT" --auto-template \
  --native-text auto --languages auto --dpi 200 nm.pdf sh.pdf sz.pdf
omniocr parse --profile cpu --engine E04 --var "$RASTER_WORK" --out "$RASTER_OUT" \
  --auto-template --native-text off --languages auto --dpi 200 nm.pdf sh.pdf
```

在 Chrome 同批上传前两份，检查[逐页依据](../adr/0058-numbered-contracts.md)。逐一点击八个字段及原文切片。上海合同前三项位于第 1 页，金额在第 2 页。内蒙古合同编号位于第 1 页，双方与金额位于第 2 页。另核对每个字段的证据多边形、文字范围和两个大写金额的引用。检查后关闭本地临时服务。

初次回归发现 Phase 88 新增接口没有同步到路径快照。检查实际路由，仅增加 POST /api/v1/jobs/{job_id}/local-ocr。详见[执行记录](phase-89.json)。未访问真实外部推理服务，未部署或发布。

## 关闭文字层

仅使用 PP-OCRv5 Mobile 重读前两份共 13 页，自动模板两份均为 NO_SIGNAL。内蒙古合同末页签章遮挡，另一个样本的页码出现在 OCR 阅读顺序末尾。上述问题在 Phase 90 分别用人工确认分段与连续页脚规则复测。自动结果与手动确认分开记录。
