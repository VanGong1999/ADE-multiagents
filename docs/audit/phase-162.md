# Phase 162 · 中文表单定位与双引擎复核

在本机 CPU 上对 [XFUND v1.0](https://github.com/doc-analysis/XFUND/releases/tag/v1.0) 中文验证集前十张 JPEG 运行批量解析。标注来自 [XFUND 团队](https://github.com/doc-analysis/XFUND)，英文说明见下文。样本共 701 个非空区域、6,335 个 Unicode 字符。保留原图、标注及本机报告在本地，仓库仅记录计数和来源摘要。此次公开数据用于开发诊断，不能代表合同准确率、全量 XFUND 成绩或独立测试集。

| 输出 | 区域完全匹配 | 答案区域匹配 | 未归入读数的区域 | 按区域计算的字符错误率 |
|---|---:|---:|---:|---:|
| [E04 PP-OCRv5 Mobile](evidence/phase-162/E04.json) | 434/701 | 232/375 | 86 | 14.96% |
| [E04 + E09 Tesseract 修复前](evidence/phase-162/audit-before.json) | 427/701 | 232/375 | 81 | 17.21% |
| [双引擎修复后合并统计](evidence/phase-162/audit-staged.json) | 429/701 | 232/375 | 81 | 17.10% |

两轮各跑 10 张原图。修复后回放十份初读候选，只有 zh_val_5 的融合结果变化。对该图重跑全部九步，完全匹配由 45 增至 47。末行使用本次输出和其余九份修复前输出，未声称十份全量重跑。与单引擎相比，422 个区域都匹配、7 个新增匹配、12 个失去匹配、260 个均未完全匹配。建议先用 E04，再对疑点查看第二路证据。两路结论不能作为自动批准依据。

## 定位方法与修复

按页面阅读顺序处理 OCR 行与独立段落。每条读数最多分配给一个覆盖其外框至少一半的标注区域，先比较交集面积，再比较 IoU。拼接同一区域的多个读数，不补空格。区域内按原文统计替换、删除、插入，另加未归框字符数，除以总标注字符数。此指标对分栏、阅读顺序及几何偏差均敏感。单引擎的 86 个未匹配区域中有 65 个能在相交读数里找到原文子串，不能直接当成漏字，也不计作精确匹配。

两栏分别有短行，另一引擎可能以一个长行横跨两栏。词框能证明归属时，重复整行会污染正文。现在仅在词框覆盖全部文字、逐词至少 95% 位于唯一目标、目标水平分隔且顺序一致、有完整匹配锚点等条件下，保留整行为需复核的关联候选。不给额外支持票。数字、词框漂移、缺词、歧义及新增栏外内容保留原路径。比较模式保持分离。

## 在本机复现 / Reproduce locally

Download the two original release files into a new working directory. Use the installed CPU profile with PP-OCRv5 Mobile and Tesseract with chi_sim and eng. The scorer checks both hashes and source identities. Review changes in the local HTML. It contains the original images and OCR text, so keep it out of Git. This ten-form comparison is a development diagnostic with a spatial error metric.

```bash
set -eu
d="$(mktemp -d)"
for ext in json zip; do
  curl -fLsS "https://github.com/doc-analysis/XFUND/releases/download/v1.0/zh.val.$ext" -o "$d/zh.val.$ext"
done
.venv/bin/python tools/score_xfund.py "$d" "$d/inputs" --prepare
for run in single dual; do
  extra=()
  if [ "$run" = dual ]; then extra=(--mode audit --engine E09); fi
  .venv/bin/omniocr parse --var "$d/$run/work" --out "$d/$run/out" --profile cpu \
    --engine E04 "${extra[@]}" --native-text off --languages chi_sim+eng "$d"/inputs/*.jpg
done
.venv/bin/python tools/score_xfund.py "$d" "$d/single/out" --compare "$d/dual/out" --html "$d/review.html"
echo "$d/review.html"
```

## 验证记录

补齐测试输入的原件摘要后，锚点用例复现重复行，其余五个对照通过。修复后融合组 33 项通过。含本机 Paddle、Tesseract、表格和修复链的回归首次 165 项通过、1 项失败。安装 Paddle 后，发票的默认引擎无法稳定触发 Tesseract 专项依赖的空表格诊断。与相邻用例统一，显式指定 E09，保持所有修复、总额、原始候选断言，单项复测通过。另有双引擎测试 14 项通过，评分工具 4 项通过，部分测试组重叠。

Chrome 对全部十页切换筛选，验证缩放、定位及 701、7、12 三项计数，无网络请求。原始 ZIP 提取的十份图片与实际输入逐字节一致。Ruff、mypy、[可复现构建与独立安装](evidence/phase-162/package.json)通过。在线调用及 PostgreSQL 未运行。发布仍受依赖审计、许可和合同独立人工评测等条件限制。
