# 0055 · 本地双引擎识别 / Local dual OCR

## 从源码启用

在已安装 Tesseract 及 chi_sim、eng 语言包的 Linux 主机使用 Python 3.12。从项目根目录运行。模型命令只有显式传入 `--fetch` 才下载公开权重。已有受控模型目录时去掉该参数。使用前核对模型条款，保持工作区私有。

```bash
uv sync --frozen --extra ppocr
npm --prefix web ci
npm --prefix web run build
.venv/bin/python tools/local_ocr.py workspace init
.venv/bin/omniocr ppocr-models ../OmniOCR-output/models/ppv5 --fetch
.venv/bin/python tools/local_ocr.py serve --profile cpu --ppocr-models ../OmniOCR-output/models/ppv5
```

已安装 wheel 的环境需安装该版本的 `ppocr` extra。可以直接调用 `omniocr workspace init --var ./workspace`、`omniocr ppocr-models ./models --fetch` 和 `omniocr serve --profile cpu --var ./workspace --ppocr-models ./models`。源码环境再次同步时保留 `--extra ppocr`，或直接运行上面的虚拟环境入口。原有项目启动器只设置当前项目进程的工作目录、缓存与临时目录。

工作台进入导入，选择“多引擎”选项中同时列出 Tesseract 与 PP-OCRv5 Mobile 的一项。需要两路都读扫描图时关闭 PDF 文字层。原图保留。打开处理过程，查看每页实际读数和调度依据。

```bash
.venv/bin/python tools/local_ocr.py parse a.pdf b.pdf --profile cpu \
  --ppocr-models ../OmniOCR-output/models/ppv5 --engine E10 --engine E09 \
  --mode audit --native-text off --languages chi_sim --dpi 250 --template purchase_contract
```

- 启用 E10 仅扩展本次 CPU 进程的引擎列表，HTTP 省略引擎仍沿用配置。工作台加载本机双引擎或 CLI 解析时指定模型目录，可逐页选路。只选 E10 时使用固定中英文模型。语言设置可改变逐页选路和 Tesseract 语言包，不会给 E10 更换字典。整页方向检测限单路 E09，倾斜校正和扫描修复可用于两路。局部复读需引擎声明相应能力。
- 同选两路时，快速、均衡首轮安排一路。中文网格优先 E10，英文、小字或低对比度的非表格页优先 E09，其余中文页优先 E10。均衡模式可在已知故障或内容页空读时由另一路接手一次。精确和审计可调两路。文字层、健康状态、输入范围与预算仍可减少调用。时间线中的首轮安排、实际完成和结果一致性分别显示。
- E10 只产生行四边形与原始 CTC 分数。行与行按空间对齐，两个单独的完整候选冲突时优先展示可校验的签署日期或金额。保留另一读数并送审。跨行小写缺乏连续原文时，点击两段数字分别回看页面，不能用后半段自动补录。混合分隔符日期必须通过日历检查后再人工核实。
- 兼容旧任务。E10 使用独立模型谱系，E04 仍为未验证的服务适配器。E03 是 PaddleOCR-VL。操作员在模型目录创建 `disabled` 可阻止新的 E10 调用并丢弃停用期间返回的结果。重新启用前核对文件，移除标记并重新启动本项目进程。无需修改共享服务。
- CPU 单进程内每个模型 1 线程，单次上限 90 秒，还受任务预算约束。最多 2500 万像素、512 行，检测图长边至多 1536 像素。行图从当前全尺寸栅格透视采样，高 48、宽至多 2048、批次至多 4。密集超长行可能漏字。分数未校准，不跨引擎比较。

## 模型来源 / Model provenance

[RapidOCR model inventory](https://github.com/RapidAI/RapidOCR/blob/main/python/rapidocr/default_models.yaml) · [PaddleOCR detection](https://github.com/PaddlePaddle/PaddleOCR/blob/main/tools/infer/predict_det.py) · [recognition](https://github.com/PaddlePaddle/PaddleOCR/blob/main/tools/infer/predict_rec.py)

ModelScope RapidAI/RapidOCR v3.10.0 under `onnx/PP-OCRv5`. Only the following files are loaded. ONNX Runtime 1.32.0 uses CPUExecutionProvider. The package includes no weights. The explicit download command stages and checks files before installing missing entries. Verification and inference require no network.

| File | SHA-256 |
|---|---|
| ch_PP-OCRv5_det_mobile.onnx | `4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae` |
| ch_PP-OCRv5_rec_mobile.onnx | `5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5` |

Enable with the commands above. Select E09 and E10 in audit mode for independent readings. Inspect original lines, routed engines and remaining review items before export. The local sample is development data without independent ground truth. It provides no accuracy guarantee.
