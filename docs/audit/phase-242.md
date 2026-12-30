# Phase 242 · 表单原图与识别框对照

复用 [XFUND v1 中文验证集](phase-162.md)前十张图片。使用 Phase 241 Mac 安装包，各自用独立 Python -I 解析整批原图，关闭文字层及修复，语言 chi_sim+eng。源文件和标注哈希由脚本复核。[测量约定](../adr/0159-form-region-localization.md)

| 模式 | 完全匹配 | 最佳单框 IoU ≥ 0.5 | 两者同时满足 | 空间字符错误率 |
|---|---:|---:|---:|---:|
| [E04 balanced](evidence/phase-242/single.json) | 440/701 | 586/701 | 417/701 | 14.43% |
| [E04 + E09 audit](evidence/phase-242/dual.json) | 435/701 | 586/701 | 415/701 | 16.56% |

两组的答案区域均有 319/375 个达到框阈值。双路相对单路新增完全匹配 0 处，丢失 5 处，集中在第 7 和第 9 号表单的跨栏拆分。原文匹配但框不足者为单路 23 处、双路 20 处。分行标注差异也会降低 IoU。未核验语义角色，不能据此认定 G7 通过。

在仓库根目录用已安装项目的 Python 执行下列命令。第一个目录包含原始 zh.val.json 与 zh.val.zip。后两个结果目录均须包含原图初始版本的十份结果。HTML 内嵌公开样本和读数，只保存于本机。

```sh
python tools/score_xfund.py "$dataset" "$single" --compare "$dual" --html review.html
```

六项单元测试通过。Chrome 实测切换十页、差异计数、图层独立显示、放大及空列表清除。未调用线上模型，未测 Linux。
