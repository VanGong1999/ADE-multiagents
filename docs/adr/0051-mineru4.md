# 0051 · 在 Apple Silicon 上使用 MinerU 4 Basic

工作台保留 PP-OCRv5 Mobile 的通用中英文识别。新增可选的 MinerU 4.4.6 Basic 处理包含表格、段落的扫描页。它使用 [OpenDataLab ONNX 模型](https://huggingface.co/opendatalab/MinerU-4_models_onnx/tree/e4fc880d61ed921c967ce796f2f9ec0956f65dce)，包含 PP-DocLayoutV2、PP-OCRv6、表格和公式等组件。没有启用视觉语言模型。独立环境不修改系统 Python，也不在发布包内分发第三方权重。模型及其依赖须另行核对使用许可。

完成 README 的本机安装后，在启动服务前执行以下命令。工作台安装环境与 MinerU 环境都用 Python 3.12。

```bash
uv venv --python 3.12 var/mineru4/env
uv pip install --python var/mineru4/env/bin/python 'mineru==4.4.6'
export OMNIOCR_MINERU4_DIR="/Volumes/YOUR_SSD/models/OmniOCR/mineru4"
export OMNIOCR_MINERU4_PYTHON="$PWD/var/mineru4/env/bin/python"
.venv/bin/omniocr-models --mineru4 "$OMNIOCR_MINERU4_DIR"
.venv/bin/omniocr doctor --profile cpu
.venv/bin/omniocr serve --profile cpu --var ./var/local-mobile --host 127.0.0.1 --port 0
```

从上传页的引擎菜单选择 **E01 · MinerU 4.4.6 Basic**，选择自动模板，建议 200 DPI。可以一次上传多份文件。默认引擎、动态路由和双引擎审计不会主动加入这个重型选项。移除两个 MINERU4 环境变量并重新启动即可停用。旧的 E01 远程适配器和新版本使用不同的配置与缓存版本。

- 仅从工作台的单页栅格读取，模型来源固定为本地。启动时校验 13 个文件的 SHA-256。每页解析前后检查磁盘、文件编号、大小与修改及状态变更时间，变化后拒绝结果，重新启动才会完整校验。依赖本机受信任的模型目录，文件属性检查无法防止特权篡改。只传入受控环境变量、临时路径和栅格。输出按数据处理，表格 HTML 只解析受限结构。
- 每进程同时处理一页，最多 1200 万像素。可用内存不足 6 GiB 拒绝启动。子进程每 50 ms 检查一次常驻内存，超过 6 GiB 或逾时终止。多个工作台之间没有统一内存调度，瞬时峰值可能漏采。建议只开一个。
- 使用原始归一化区块坐标映射到输入像素。仅在单路解析并且表格全文与所有单元格按行拼接完全相同时记录单元格偏移。独立检测的表格线与结构吻合时使用其估计框。无定位信息的单元格保留空坐标。混合行内公式、图片说明等结构未覆盖，复杂页面请检查原图。
- 全文不自动授予业务字段通过权限。合成样例的单元格命中不能代表真实表格准确率。

从命令行复测同一批合成材料。

```bash
.venv/bin/omniocr parse --profile cpu --engine E01 --dpi 200 --native-text off \
  --auto-template --var var/check-basic --out var/check-basic-out \
  web/src/assets/eval/{p3,receipt-0,p4}.pdf
```
