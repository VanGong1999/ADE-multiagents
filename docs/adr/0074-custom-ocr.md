# ADR 0074 · 添加自己的 OCR 模型 / Bring your own OCR

CPU 工作台可以复用你已经部署在同一台机器上的视觉模型服务。工作台负责渲染、调用、记录来源和核对，模型进程由你管理。导入配置不会下载权重、启动模型或测试端口。

## Mac 预览包

首次启动后，默认工作区可直接双击「导入OCR模型.command」，选择自己生成的 JSON。配置会合并到启动器使用的工作区。不会覆盖冲突的别名。等任务完成后停止工作台并重新启动，从导入页试读样张。若你用 --workspace 指定了目录，请在解压目录运行以下命令并替换路径。

```sh
./导入OCR模型.command --workspace "$HOME/OmniOCR-Workspace" "$HOME/Downloads/ocr-models.json"
./启动工作台.command --workspace "$HOME/OmniOCR-Workspace"
```

若服务要求认证，将配置中的 token_env 设为专用变量名，例如 OMNIOCR_OCR_LOCAL。在已设置该变量的终端运行启动脚本。Finder 双击通常无法读取终端会话的变量。不要在页面或 JSON 中填写密钥内容。停用或更新配置可在解压目录使用 `var/launcher/env/bin/python -I -m omniocr.cli.main` 代替下方命令中的 `omniocr`。

For the default Mac preview workspace, open 导入OCR模型.command and choose the JSON you generated. Restart after current jobs finish. For authenticated services, launch from a terminal that has the named token variable. Check a synthetic sample before submitting documents.

## 操作步骤

1. 确认自己的服务能接收与 OpenAI Chat Completions 兼容的图像请求，并记下服务实际返回的模型名。只使用可信且不会转发原件的本机服务。
2. 在「导入 → 添加自己的 OCR 模型」选择预设或「其他」，填写名称、唯一别名、服务模型名和端口，下载配置。需要认证时只填写服务器环境变量的名称，不能把密钥写在提示词或配置里。
3. 在下载目录运行下方命令，将工作区改成启动工作台时使用的已有目录。每次导入合并已有配置，修改同名配置需加 `--replace`。先等进行中的任务结束，再重启 CPU 工作台。
4. 在「用样张试读自定义模型」中核对合成图片，点击要测试的模型旁的「试读样张」。这会创建可追踪的单页任务，计入工作区用量。只发送合成图，待上传的文件留在队列。出现读数后，可以点「设为本批次引擎」，逐份指定的模型仍优先。
5. 在「识别引擎」选择模型，或选「自选两路 OCR 核对」并确认两项。可以批量提交，也可以给某份文件单独指定模型。先试一页，再查看「ADE 步骤对照」里的实际读数、空结果和失败。单模型结果还可以用另一个本地模型复读，保留原版本。

```sh
WORKSPACE="$HOME/OmniOCR-Workspace"
omniocr models import ocr-models.json --var "$WORKSPACE"
omniocr models list --var "$WORKSPACE"
```

例如下面的配置注册一个已部署的服务。停用时运行 `omniocr models disable paddle --var "$WORKSPACE"`，恢复时把 `disable` 改为 `enable`。两种操作均需重启。若管理员设置了 `OMNIOCR_CUSTOM_ENGINES`，它指定的文件优先，此时直接管理该文件，工作区命令会拒绝修改。

```json
{"models":[{"alias":"paddle","name":"PaddleOCR-VL","preset":"paddle","model":"PaddlePaddle/PaddleOCR-VL","port":19090,"version":"1"}]}
```

## 试读与排错 / Sample check

- 找不到入口时，检查是否使用 CPU 工作台，是否有创建、读取任务权限，服务是否已注册并启用，密钥环境变量是否配置，工作台是否已重启。注册列表不主动调用模型。
- 对照卡显示的是所选模型的原始行。只忽略空白字符，保留大小写、标点、顺序和重复内容。缺少读数、来源不符、只有部分结果时不判为一致。
- 首次选用模型可能需要加载权重。在配置表中可设置输出上限和超时，实际请求仍受任务预算约束。若任务中断，先在当前页面点「继续检查」，或到任务中心查看原任务。
- 需要重新验证服务时点「换一张样图并清空对照」。旧任务保留在任务中心。同一图片和同一配置可能命中缓存。一张清晰合成样图无法代表表格、扫描件或真实合同的准确率。

After importing a model and restarting the CPU workbench, open **Import → Try custom models on a sample**. Each click on **Read sample** creates a normal one-page job. No queued file is submitted. Inspect the original lines, then optionally choose **Use for this batch**. Per-file settings take priority. A new sample changes the reference number to avoid reusing a cached reading. An interrupted request can be resumed on this page. Only whitespace is ignored in the comparison.

## 预设和服务契约

| preset | 参考模型 | 默认提示 |
|---|---|---|
| glm | [GLM-OCR](https://huggingface.co/zai-org/GLM-OCR) | `Text Recognition:` |
| hunyuan | [HunyuanOCR](https://github.com/Tencent-Hunyuan/HunyuanOCR/blob/main/HunyuanOCR_v1.0/README_v1.0.md) | 项目自定的中文逐行转录指令 |
| paddle | [PaddleOCR-VL](https://huggingface.co/PaddlePaddle/PaddleOCR-VL) | `OCR:` |
| custom | 其他兼容视觉服务 | 英文原文转录指令 |

自定义 `prompt` 可覆盖默认提示。预设仅提供起点，各服务的图像模板、可用模型名和输出需在部署时验证。内置 PP-OCRv5 和 MinerU 保持各自的适配器。原生 PaddleOCR SDK、专有 JSON、远程 URL、文件形式的模型权重需要另行封装。

**Local service contract.** In the CPU workspace, import a registration, restart the workbench and explicitly select the model. The server posts to `http://127.0.0.1:PORT/v1/chat/completions` with one user message containing an image_url PNG data URI followed by a text instruction. Streaming, redirects and environment proxies are disabled. Use a dedicated port from 1024 to 65535 excluding 8000, 8022, 8014, 50101 and 18008. Optional `token_env` references a server variable such as `OMNIOCR_OCR_KEY` for bearer authentication. Configured means registered, with no availability probe. A minimal valid response follows.

```json
{"object":"chat.completion","model":"PaddlePaddle/PaddleOCR-VL","choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":"Invoice 123\nTotal 150.00"}}]}
```

只接收与请求同名的模型、单条完整文本回复。截断、工具调用和空白回复会报错。最多注册 16 项，文件上限 64 KiB，同一端口和模型名的组合不可重复。单页上限 2500 万像素和 12 MiB PNG，回复上限 4 MiB、32768 字符和 512 行。可选 `max_tokens` 为 64–16384，默认 4096。可选 `timeout_s` 为 1–120 秒，默认 90 秒，同时受任务预算约束。进程内串行请求，服务端模型常驻内存需要单独管理。

只保留行文本，不生成虚构坐标和置信度。预设家族来自注册者声明，相同家族或未知家族不会增加独立来源数，不能据此自动放行关键字段。服务换权重时请同步修改 `version`，配置摘要只能识别注册信息变化，无法识别服务在同名下替换的权重。

### 跨版本核对 / Revision comparison

自定义模型按当次任务的识别记录核对模型系列。只读本版本所属任务最近一次识别尝试，校验物理页、引擎 ID、版本指纹、原始响应制品、状态和执行范围。新注册信息无法补写历史证据。同一页同一注册的候选只要有一项不匹配，就无法确认来源。没有匹配记录或使用通用预设时不计独立确认。不同别名属于相同系列时，文字相同的页归在同源，字段同值也不计两路证据。

若文字不同，保留数字、标点及顺序差异。页面标出来源问题，批次同时归入差异与待核实。没有独立来源时不计算双路表格及大小写金额确认。已知系列仍来自部署者声明，无法从接口自行鉴定权重。见[复验](../audit/phase-153.md)。
