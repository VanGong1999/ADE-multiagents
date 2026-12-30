# ADR 0028 · 多步扫描修复 / Compound scan recovery

## 决定

CPU E09 的 `scan_recovery: true` 仍须显式开启。新任务默认固定 `scan-recovery-v2`。使用 `scan_recovery_version: "scan-recovery-v1"` 可复现上一版修复顺序。拒绝未知版本和只指定版本却未开启修复的请求。历史任务按记录版本恢复，检查点、缓存与制品访问核对策略。对有文字层、透明通道和已识别表格的排除规则保留。

1. 在原始像素网格检查红章和匀速运动。只处理单枚、接近圆形且存在半透明证据的印章。红色边缘已被拖开时，用两侧白纸和局部色差验证背景响应。这种分离结果只有同时通过运动恢复检查才可使用。其他明显彩色笔迹会阻止整页灰度反卷积。
2. 先尝试清除可测的横向或纵向运动，再估计倾角。若原坐标下的运动证据不足或出现强过冲，可以按页面坐标额外尝试一次。纠偏后仅对高支持度的运动做有正则项的逆滤波，三次残差更新后再做三次梯度更新。每次检查投影前过冲。要求重新模拟运动后的平方误差比初始恢复值低，文字分布、角度增益与残余角仍须过关。无法证明时放弃此候选。
3. 原图与 OCR 输入使用相同的像素边缘变换。可切换未纠偏原图与仅纠偏的可视证据，选区和缩放联动。原始扫描、显示图和 OCR 派生物保留各自摘要。有效修复图最多 1200 万像素，最长边 6400 像素。单次运动长度限奇数 9–35 像素，支持度至少 0.32，过冲比低于 0.035。
4. 采购合同的甲方、乙方及签字人只要引用多步修复页，保留原始值并送入审核。提示针对处理方式，无法断言名称一定有错。实验不授权关键字段自动放行。

## 适用范围和验证

两组各 2 份合成合同，每份生成 8 张图，样本之间共享来源。两组使用不同的名称、编号、分辨率、运动长度、倾斜方向和角度。金额、日期及生成器复用。旧版和新版使用相同的 E09、抽取规则和输入。开发组命中 21 → 91 / 96，另批 15 → 88 / 96。另批尚有 6 处漏读和 2 处错字，38 次名称提示包含这 2 处错字。复核规则是在发现风险后添加，尚需第三组评估其泛化。详见[自动评分](../audit/evidence/phase-56/confirmation-current.json)和浏览器对照。不支持推断真实合同风险、任意角度抖动、不透明印章覆盖处或多枚印章的准确率。

在源码包或仓库、已安装中英文 E09 的隔离环境运行。脚本使用临时目录，按页串行，结果请写到新路径。

```bash
OMP_THREAD_LIMIT=2 python tools/evaluate_combined_scans.py confirmation legacy.json --legacy
OMP_THREAD_LIMIT=2 python tools/evaluate_combined_scans.py confirmation current.json
python tools/build_combined_study.py --check
```

## English

New opt-in CPU jobs use v2. Legacy jobs keep their recovery version. Restore supported seal and motion effects before estimating skew, or retry motion once in deskewed coordinates when necessary. The viewer links the original scan, deskewed reference and OCR input using the same transform. Multi-step recovery triggers a manual check for contract names. Results are from correlated synthetic controls only.
