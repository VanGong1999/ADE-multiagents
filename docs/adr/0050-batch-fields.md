# 0050 批量核对与整行去重

批次列表按需载入每组最多 20 份成功结果。服务端在鉴权、租户检查、证据过滤和已审核视图应用后才构建摘要。仅展示前 128 个非明细字段，长值截至 256 字符。截断、未加载、失败与缺值分开提示。详情按作业、修订与字段位置定位，核对时以详情为准。

![批次总计](../audit/evidence/phase-79/total.png)

![跳转至本次原文](../audit/evidence/phase-79/source.png)

PP-OCRv5 Mobile 按同行中心位置容忍少量纵向偏差，在生成文本偏移前从左到右排字。保留商戶等原始字形，在模板路由与标签识别时接受变体。新版模板摘要有变化，旧作业保留原修订，必要时另建作业重新提取。

同一行可能同时出现整行和单元格。跨引擎对齐时按几何范围和完整顺序校验，匹配的整行只作为覆盖证据，不能凭空增加单元格票数。保留各引擎原始候选。金额、行项目和冲突仍需审核。

本地安装 Tesseract 及 chi_sim、eng 后可追加第二路读取。先按 README 设置模型目录，使用新的输出目录。

```bash
.venv/bin/omniocr parse --profile cpu --mode audit --engine E04 --engine E09 \
  --native-text off --languages chi_sim+eng --dpi 200 --auto-template \
  --var var/dual-work --out var/dual-out web/src/assets/eval/{p3,receipt-0,p4}.pdf
```
