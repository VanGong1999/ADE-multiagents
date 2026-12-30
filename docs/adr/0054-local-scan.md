# 0054 · 拍歪、倒置和手抖的扫描件

在导入页选择一个本地引擎，勾选「自动校正扫描方向」和「自动拉正倾斜扫描件」。可以把横放小票、倒置合同和倾斜发票一起拖入。逐行检查文件名下的选项，批次中另选了不支持的引擎时，该文件会跳过处理。

![批次文件和预处理选项](../audit/evidence/phase-84/scans.png)

打开任务查看「方向依据」。本例有 7 行数字提供方向信息，17 个数字支持顺时针 270°。没有足够证据时保留原方向。发现误判时先预览手动旋转，再提交新版本。手动指定角度和自动方向不能同时提交。

![方向判断的依据](../audit/evidence/phase-84/orientation.png)

在「扫描纠偏」中选择文字，左右两张图会标出同一处原文。下面的发票顺时针旋转了 4.5°。若拍摄时手抖或盖章遮挡，可尝试实验性修复，核对编号、小数点和金额。重新处理会创建新版本。保留原件和历史审核记录。

![对照纠偏前后的位置](../audit/evidence/phase-84/aligned.png)

## 适用范围与复验

- 本地 CPU 的 PP-OCRv5 Mobile、MinerU 4 Basic 和 Tesseract 单引擎允许此操作。默认关闭，多引擎和远程路径不启用。文本层、透明度、字数、方向冲突等因素会影响处理，逐页查看实际报告。
- MinerU 通过表格边界关联单元格，使用保留网格线的纠偏图。其他两种引擎可使用淡化表格线的识别副本。纠偏前后的坐标通过页面变换映射，无法可靠关联的字段仍需复核。
- 从源码根目录加载本地模型配置后，可运行下列命令。六份开发样本覆盖三种文件格式，自动比较字段值、文字切片、定位框、方向和 ZIP 清单。样本中的两个收据变体来自同一原件。没有估计真实用户文档的准确率。

```sh
.venv/bin/python -m tools.check_scan_batch --engine E04 --cli "$PWD/.venv/bin/omniocr"
.venv/bin/python -m tools.check_scan_batch --engine E01 --cli "$PWD/.venv/bin/omniocr"
```

macOS 默认合成样本使用 Arial 和华文黑体。复现原 Linux 样本时，在运行测试前设置环境变量 `OMNIOCR_SYNTH_FONT_DIR` 指向包含 `dejavu/DejaVuSans.ttf` 和 `droid/DroidSansFallbackFull.ttf` 的目录。该设置仅供生成合成样本使用。不同字体可能改变 OCR 读数及复核路径。

## Local scans

Pick one local CPU engine per file. Enable automatic orientation and deskew at upload. Inspect the supporting digits and the matching text on both images before using the results. Reprocessing preserves earlier revisions. MinerU retains ruling lines for table localization. Experimental recovery is optional and may alter small details.
