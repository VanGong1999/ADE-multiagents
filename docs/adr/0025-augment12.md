# 0025 · 合成合同的 12 项图像增强对照 / Paired synthetic scans

新增独立配置 `augment12`，保留 smoke、pilot 与 scan_quality 的原有生成规则。评测工具只接收输出目录，内部重新生成合成合同。用户上传的文件不会被加噪或用于构建评测集。

## 查看和复现

打开「评测擂台 → 抽取效果对照 → 图像增强」。左侧为三份合同汇总。点击某一行，选择样本，再按「原始像素」检查运动模糊或印章。图像仅展示金额附近的无重采样裁片，页尺寸数字描述整张输入。下载的 JSON 包含每项的参数、图像摘要、字段状态和执行结果。

以下第一条命令使用 wheel 的 CLI，在新目录生成整页 PNG、标注、数据清单和摘要。第二条命令从源码目录运行，在临时目录重新生成同一批图像并调用本地 CPU 服务逻辑，只保留评测 JSON 和展示裁片。两条命令可分别运行，目标版本和输出目录须尚不存在。需要与本地 CPU 工作台相同的语言包和字体，评测脚本还需开发依赖。

```bash
omniocr dataset build --profile augment12 --root var/datasets --name augment12 --version 1 --seed 57
OMP_THREAD_LIMIT=2 python tools/evaluate_augment12.py var/augment12-run
```

## 生成规则与本次结果

三个独立合成编号使用同一模板。每份 PDF 渲染一次，300 DPI，2481 × 3508。用只读内存中的同一像素阵列作为所有变化的起点。每张图单独执行 CPU E09 识别，自动语言，关闭原生文字层，指定采购合同模板。统计编号和金额。正确项须同时满足规范值相等、来自第 1 页、有多边形、原文切片等于 raw。没有验证多边形与人工真值的 IoU。

| 场景 | 生成设置 | 正确且可定位 / 可见目标 |
|---|---|---|
| 原图 | 无变化的 PNG | 6/6 |
| 高斯模糊 | σ 3.2 px | 6/6 |
| 运动模糊 | 水平 25 px 匀速核 | 0/6 |
| JPEG 压缩 | 质量 12，解码后存 PNG | 6/6 |
| 倾斜 | 逆时针 3°，扩展画布 | 5/6 |
| 透视 | 上边内缩 10%，四点映射 | 6/6 |
| 高斯噪声 | σ 18，分条带固定种子 | 6/6 |
| 阴影 | 水平亮度衰减 60% | 6/6 |
| 低对比度 | 灰度映射到 155–248 | 6/6 |
| 局部遮挡 | 遮住金额行，3 笔金额全部留空 | 3/3 |
| 降采样 | 约 20% 边长，约 60 DPI | 6/6 |
| 水印 | 金额上叠加 SAMPLE | 6/6 |
| 印章 | 金额行叠加半透明模拟红章 | 4/6 |

旋转、透视和降采样记录从原图到输入的矩阵并同步映射行框。遮挡行保留生成真值，清空可见文本，不给猜中隐藏值的系统加分。评测器把遮挡后非空值记作 unsafe。空值、错误值、无定位和任务失败分开。当前为同版式、小样本开发对照。没有测量复合变化、设备分布或修复净收益。运动去模糊 CV13 仍为停用的实验能力。

## Reproduction notes

The fixed seed and dataset name keep all three groups in development. Each group includes one unmodified raster and twelve independent changes. Ground truth comes from the document generator. The runner uses the bundled Python SDK against an in-process FastAPI application, an isolated SQLite database and local Tesseract. Only image bytes go to the job. Verify the manifest hash before comparing runs. This study measures input sensitivity and cannot establish accuracy on real contracts.
