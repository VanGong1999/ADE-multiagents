# ADR 0075 · Apple Silicon 本机视觉 OCR

可选的 [MLX 服务](../../examples/mlx_ocr.py) 在本机把图像交给一个视觉模型。按任务切换权重，不同时常驻三个模型。适合疑难页、版面差异和核对。普通批量任务可以继续使用内置引擎。

| 参数 | 固定的社区转换版 | 原始模型 |
|---|---|---|
| glm | [GLM-OCR 4-bit](https://huggingface.co/mlx-community/GLM-OCR-4bit) | [智谱](https://huggingface.co/zai-org/GLM-OCR) |
| paddle | [PaddleOCR-VL 4-bit](https://huggingface.co/mlx-community/PaddleOCR-VL-4bit) | [PaddlePaddle](https://huggingface.co/PaddlePaddle/PaddleOCR-VL) |
| hunyuan | [HunyuanOCR 4-bit](https://huggingface.co/hadeseus/HunyuanOCR-mlx-4bit) | [腾讯](https://huggingface.co/tencent/HunyuanOCR) |

模型使用条件分别以对应仓库为准。项目只提供下载工具和[文件校验清单](../../examples/mlx_ocr_models.json)，不分发权重。

## 使用 Mac 预览包生成配置

如果已准备好下方的模型服务，进入「导入 → 添加自己的 OCR 模型」，在 Apple Silicon · MLX 分组选择实际运行的模型。只有三款都可用时才选「全部三款 MLX 模型」。核对端口，下载 JSON，默认工作区双击「导入OCR模型.command」导入，重启工作台后逐个试读同一张样张。此方式可省略下方的 config 和 models import 命令。

专用预设与本项目服务的仓库名、固定版本、2048 tokens 上限和 120 秒超时一致。通用预设适用于其他兼容服务。若使用不同的权重或端口，先确认服务实际支持的模型名和输出限制。

**Mac preview** · For the bundled example server, choose the matching Apple Silicon · MLX preset in Import. Select all three only if you serve all three. Download the JSON, open 导入OCR模型.command and restart. Read the same sample with each model before submitting your batch.

## 从源码启动

在项目根目录运行。将模型目录改为本机 SSD 的专用目录，工作区使用已有工作台的目录。下载前确认 SSD 已挂载。只需要一个模型时，三个命令均只保留对应参数。

```bash
MODELS="$HOME/OmniOCR-models"
WORKSPACE="$HOME/OmniOCR-Workspace"
uv venv --python 3.12 var/mlx
uv pip install --python var/mlx/bin/python 'mlx-vlm==0.8.6' 'mlx==0.33.0' 'transformers==5.27.1' psutil
export HF_HOME="$MODELS/hf-cache"
var/mlx/bin/python examples/mlx_ocr.py download glm paddle hunyuan --root "$MODELS"
var/mlx/bin/python examples/mlx_ocr.py config glm paddle hunyuan --root "$MODELS" > var/mlx-models.json
omniocr models import var/mlx-models.json --var "$WORKSPACE"
var/mlx/bin/python examples/mlx_ocr.py serve glm paddle hunyuan --root "$MODELS"
```

出现 `Local OCR ready` 后保持窗口打开，在另一窗口启动同一工作区的 CPU 工作台。在「导入」选择带 MLX 标记的模型，或「自选两路 OCR 核对」。先试一张图片，查看首读来源，再批量提交。停止前等待任务完成，按 Ctrl+C 关闭服务。停用注册的命令见[模型管理](0074-custom-ocr.md)。配置和服务默认使用 19090 端口，需要改动时为两条命令指定相同的 `--port`。

## 边界与失败处理

- 下载只读取固定版本的清单文件。启动校验 SHA-256，禁用 Hugging Face 在线回退和远端模型代码。输入仅接收本机兼容接口提交的 PNG 数据，不接受网络图片地址、客户端模型路径或浏览器跨站请求。限单用户可信电脑，不提供多用户隔离。
- 单页最长边缩至 1152 像素，输出上限 2048 tokens。达到上限会报告截断。密集小字和复杂表格仍需对照原图。没有定位框的转录不产生推测坐标。
- 新加载前检查 5 GiB 可用内存，生成前检查 3 GiB。MLX 分配限额 4 GiB，缓存 256 MiB。检查与实际分配之间内存仍会变化，不保证整机永远不会耗尽内存。资源不足时先关闭其他大模型或切回内置 OCR。
- 以上服务在 Apple Silicon 的独立环境中运行。其他操作系统可以直接沿用[本机兼容服务接口](0074-custom-ocr.md)。

**English** · Use the commands above in a source checkout on Apple Silicon. Set the model directory and existing workspace, keep the local service running and restart the CPU workbench. Select an MLX engine explicitly. The server verifies model files, loads one model at a time and returns page text without invented bounding boxes.
