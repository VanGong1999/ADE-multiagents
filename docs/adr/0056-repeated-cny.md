# 0056 · 复核重复出现的中文大写金额

两份公开合同首页都有两行大写总价。在本机 PP-OCRv5 Mobile 的初读中，一处「仟」被识别为「任」。识别结果中的小写数字保持不变。

本地 E04 的 local-4 版本只在大写整元金额中出现这一形近字时额外检查。每页最多检查三行，每行使用四组二值化参数。不同阈值来自同一模型，不增加独立引擎票数。

- 至少两次局部重读得到完全相同的整行文本。唯一的改动必须是金额数字之后的「任」重新读为「仟」。禁止改动任何阿拉伯数字、上下文、合法大写数字或其他单位。
- 同页上下不重叠的另一行必须在初读中就出现相同大写金额。发现不同的可读大写金额时保持初读。没有重复印刷的金额不适用。
- 引擎原始记录保留初读、阈值、四次重读、是否选取、原框和印证行位置。小写数字不参与选择，后续独立核对大小写和字段归属。冲突或关键字段仍需人工复核。

参数由这两份公开样本调试得到。仅验证这类重复印刷和形近字现象，未证明可泛化到其他字体、手写金额、其他单位或多页合同的全部字段。

## Repeated printed amounts

The local PP-OCRv5 adapter records a bounded visual reread when two distinct rows contain a written CNY amount and one appears to contain a misread thousands unit. It requires matching rereads plus an original observation on a separate row. The numeric amount is never used to infer the character. All readings share the same model lineage. Critical amounts remain subject to review.
