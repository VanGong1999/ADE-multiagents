<div align="center">

# OmniOCR-Hub

**从一页扫描件，到一条能点回原文的业务记录。**

本地文档解析 · 多引擎 OCR · ADE 多智能体协作 · 人工复核

**简体中文**　/　[English](README.en.md)

[快速开始](#start)　·　[工作台](#workbench)　·　[引擎选择](#engines)　·　[ADE 流程](#ade)　·　[开发接入](#api)　·　[评测](#eval)

</div>

[Mac 启动、批量处理和自定义 OCR](WORKBENCH-START.md) · [工作台手册](WORKBENCH.md) · [MinerU 配置](docs/adr/0051-mineru4.md)

升级现有工作台前，请先备份数据库和制品目录。两个版本曾使用相同的数据库修订号 `0020`。迁移到 `0022` 时会补齐缺少的复核备注或数字索引列，保留已有记录。

一份采购合同，第一页写着 **¥293,618.67**，第四页附件里又出现了 **¥18,600.00**。两个金额都能读清，哪个该填进「合同总金额」？

在 OmniOCR-Hub 里，点一下金额字段就能回到来源页。你可以查看附近的文字、对照各路识别结果，再决定采纳、更正或保留争议。下图中的解析任务已完成，右侧仍有两个关键字段等待确认。

[![中文工作台，左侧为四页合成合同，中间为原件和文字框，右侧列出字段、来源页和复核状态](docs/images/workbench-zh.png)](docs/images/workbench-zh.png)

> **源码预览 · 0.1.0.dev0 · MIT**  
> 工作台截图来自本地合成样本和确定性测试引擎。下方首跑使用真实 CPU 识别路径。安装依赖和语言包后，基础流程可离线运行，无需 GPU 或云端密钥。

## 可以用它做什么

| 使用场景 | 在工作台里做什么 | 可以带走什么 |
| --- | --- | --- |
| 采购合同归档 | 核对合同编号、甲乙方、总额、日期与签署人，区分正文与附件 | 带来源和复核状态的字段、版本记录、Excel |
| 发票与收据核对 | 对照明细、税额和合计，查看缺行、跨页与计算冲突 | 表格、逐行证据、待核对项 |
| 扫描件处理 | 对倾斜、模糊、印章遮挡的页面尝试校正和局部重读 | 原图、处理路径、可比较的候选读数 |
| 搜索与检索增强生成 | 按文档与页面组织文本，保留引用和文档内关系 | Markdown、JSONL、可搜索 PDF，以及供下游索引的结构化结果 |
| OCR 选型 | 在相同输入上比较引擎、预处理和抽取策略 | 按字段拆分的错误、漏读、冲突和复核负担 |

<a id="start"></a>
## 快速开始

推荐在 **Linux、Python 3.12、uv、Node.js 22.12+ 和 npm** 环境中操作。以下命令均从项目根目录执行。只使用命令行时可以跳过 npm 的两步。

### 1 · 准备本地识别环境

CPU 模式需要 Tesseract。中英文示例使用 `chi_sim` 和 `eng` 语言包及中文字体。Debian / Ubuntu 可按需安装下列依赖。

```bash
sudo apt-get install tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng fonts-noto-cjk
tesseract --list-langs

uv sync --frozen
npm --prefix web ci
npm --prefix web run build
```

### 2 · 用合成合同跑通一次解析

没有自己的文件也可以开始。以下命令生成两份合成 PDF，解析第一份并校验导出包。

```bash
uv run --frozen omniocr dataset generate --profile smoke --count 2 --seed 1000 --out ./var/demo

uv run --frozen omniocr workspace init --var ./var/workspace

uv run --frozen omniocr parse ./var/demo/smoke-1000.pdf \
  --profile cpu --template purchase_contract --languages auto \
  --var ./var/workspace --out ./var/exports

uv run --frozen omniocr verify-export ./var/exports/export.zip
```

解析命令会输出任务状态、文档 ID、修订版本和文件路径。打开 `var/exports/result.json`，在 `fields` 中找到 `contract_no`。本例的一条读数如下，省略了其余键。

```json
{
  "name": "contract_no",
  "raw": "HT-2025-1625",
  "disposition": "needs_review"
}
```

`raw` 保留原始读数。`evidence` 中的 `page_index` 从 0 开始，工作台从第 1 页显示。`needs_review` 表示仍需复核。`verify-export` 检查包内清单和文件完整性，字段是否属于这份合同还需结合原文判断。

### 3 · 打开工作台

```bash
uv run --frozen omniocr serve --profile cpu --var ./var/workspace --supervise
```

打开终端输出的 `workbench` 地址，以工作区初始化时 `key_file` 指向的文件内容登录。默认路径为 `var/workspace/cli/api_key`。只在自己的本地工作台使用这份凭据，避免复制到工单、截图或提交记录。

服务默认绑定回环地址并分配空闲端口。`--supervise` 会在子进程意外退出后保留监听地址，最多重启五次。按 **Ctrl+C** 正常退出。下次使用同一 `--var` 即可重新打开工作区。

<a id="workbench"></a>
## 第一次使用工作台

1. **导入一批文件。** 选择第二份示例 `smoke-1001.pdf` 或自己的获准文件。一次最多 20 份。混合批次可以自动选模板，再逐份改语言和模板。
2. **先看批次中的异常。** 在「任务 → 查看同批文件」定位失败、缺页、核对不完整或存在冲突的文件。打开具体页面确认哪一路识别实际返回了结果。
3. **从字段回到原件。** 在「字段」中选择金额或合同编号。检查高亮区、前后行、来源页和其他读数。用 `J` / `K` 切换字段，`N` 跳到下一项待审，`E` 查看证据。
4. **提交复核。** 由具有审核权限的账号认领并核对。原件无法辨认时保留问题。重新解析会产生新修订，历史读数仍可回看。
5. **按用途导出。** 业务同事可以下载 XLSX，服务端可以读取 JSON，检索流程可以消费 Markdown 或 JSONL。交付时保留版本、来源和未决状态。

[![批次工作台，按文件查看处理进度、核对情况与风险](docs/images/batch-zh.png)](docs/images/batch-zh.png)

[批次复核操作](docs/adr/0024-batch-review.md) · [按文件查看审核项](docs/adr/0046-batch-review-files.md) · [双人独立标注与裁决](docs/adr/0091-contract-references.md)

<a id="engines"></a>
## 选择适合文档的识别路径

| 原件特征 | 建议起点 | 需要关注 |
| --- | --- | --- |
| 可选中文字的 PDF | `--native-text auto` | 逐页检查文字层，有疑问时用 `verify` 与图像 OCR 对照 |
| 图片或普通扫描件 | CPU 模式下的 Tesseract（E09） | 中英文语言包、方向、栏间阅读顺序 |
| 低清小字、金额尾数 | `--high-res-roi` | PDF 先按 200 DPI 处理，符合条件的局部按 400 DPI 重读 |
| 轻微倾斜 | `--deskew` | 检查校正后的文字框能否准确回投原图 |
| 运动模糊或红章压字 | `--scan-recovery`，实验选项，含纠偏 | 对照原图与修复结果，完全被遮挡的文字应保留未知 |
| 本地双引擎核对 | Tesseract + PP-OCRv5 Mobile（E10） | 查看实际调度、独立来源和分歧，两个候选也可能同错 |
| 独立部署的版面与视觉引擎 | 可选 MinerU、GLM-OCR 适配器 | 需要独立核验接口、输入范围和授权。纯文本读数没有坐标时不补框 |

**想确定图像 OCR 是否真的读过这份 PDF？** 对同一文件关闭文字层，用单独的输出目录运行下列命令，再对照两次结果的来源页和证据。

```bash
uv run --frozen omniocr parse ./var/demo/smoke-1000.pdf \
  --profile cpu --template purchase_contract --native-text off \
  --languages auto --high-res-roi --mode audit \
  --var ./var/workspace --out ./var/image-only
```

<details>
<summary><strong>可选扩展 · 在本地启用 PP-OCRv5 Mobile 双引擎核对</strong></summary>

选择此路径才需安装 ONNX Runtime 和模型。下方 `--fetch` 会联网下载公开权重，使用前请核对模型条款。已有模型时去掉 `--fetch` 并指定现有目录。

```bash
uv sync --frozen --extra ppocr
.venv/bin/omniocr ppocr-models ./var/models/ppv5 --fetch
.venv/bin/omniocr parse ./var/demo/smoke-1001.pdf \
  --profile cpu --ppocr-models ./var/models/ppv5 \
  --engine E10 --engine E09 --mode audit --native-text off \
  --template purchase_contract --languages chi_sim \
  --var ./var/workspace --out ./var/dual
```

在工作台使用时，先停止原服务，再用 `.venv/bin/omniocr serve --profile cpu --var ./var/workspace --ppocr-models ./var/models/ppv5` 启动。从导入页选择双引擎。后续同步依赖时保留 `--extra ppocr`。

[模型文件、版本与校验值](docs/adr/0055-local-ppocr.md) · [逐页语言选择](docs/adr/0022-page-language.md)

</details>

<details>
<summary><strong>可选扩展 · 服务端 OCR 与模型提议</strong></summary>

MinerU 可提供带位置的版面候选，GLM-OCR 可做文本核对。部署方需要配置自己的本地服务和授权范围，核实接口、输出目录所有权、资源上限和停止条件。仓库未附服务凭据、有效授权或模型权重。PaddleOCR-VL 和本地 PP-OCRv5 Mobile 是不同的引擎，前者默认未启用。

DeepSeek 适配器用于受控样本验证。模型提议与 OCR 证据分别存储。启用前需配置服务端密钥引用、批准的样本来源、端点和模型、预算、时间窗及停用开关。工作台无需接收供应商密钥。

[双引擎证据策略](docs/adr/0021-dual-evidence.md) · [本地 GLM 范围](docs/adr/0042-local-glm.md) · [项目专用输出](docs/adr/0045-local-output.md) · [能力登记](docs/operations/capability-registry.md)

</details>

<a id="ade"></a>
## ADE 多智能体如何协作

工作台的「过程」视图展示每一步的状态。遇到识别不完整时，可以沿着同一页检查任务分派、候选、重试和最终提交。

[![ADE 过程视图，展示各阶段状态和执行详情](docs/images/flow-zh.png)](docs/images/flow-zh.png)

```mermaid
flowchart LR
  A[检查文档] --> B[渲染页面] --> C[按页识别]
  C --> D[对齐与融合] --> E[定位证据]
  E --> F[抽取字段] --> G[验证]
  G -->|符合重读条件| H[局部修复]
  H -->|受预算限制| C
  G -->|保留结论| I[保存修订]
  I -->|有争议| J[人工复核]
  I --> K[导出与下游对接]
```

- **任务有边界。** 计划固定智能体、工具和技能版本。工具网关在每次实际操作前核对权限、任务范围和预算。
- **多路结果能追踪。** 必需与可选结果分别处理。一次重读仍保留来源，不会因为重复读到同一个值就多算一票。
- **中断可以追查。** 运行记录保留阶段交接、尝试和租约。失去提交权的迟到结果不能覆盖已提交修订。连接中断后可用事件游标恢复进度。
- **业务结论单独判断。** 任务成功只表示执行完成。关键字段还要满足定位、归属、冲突和风险校准条件，缺少必要证据时进入复核。

[架构与源码地图](docs/architecture.md) · [监督与故障恢复](docs/adr/0092-ade-supervision.md) · [演练与回退](docs/operations/drills.md)

<a id="api"></a>
## 开发接入

### Python SDK

保持工作台服务运行。另开一个终端，从项目根目录执行。`OMNIOCR_URL` 填写启动输出中的 `listening` 地址，不包含 `/app/`。示例在进程内从本地文件读取凭据。

```python
import os
from pathlib import Path
from omniocr.sdk import Client

key = Path("var/workspace/cli/api_key").read_text().strip()
with Client(os.environ["OMNIOCR_URL"], key) as client:
    job = client.submit(
        "var/demo/smoke-1001.pdf",
        options={"schema": {"template": "purchase_contract"}},
    )
    status = client.wait(job["job_id"], timeout=600)
    if status["status"] not in {"succeeded", "partial"}:
        raise RuntimeError(status["status"])
    result = client.result(job["job_id"])
    for field in result["fields"]:
        pages = sorted({e["page_index"] + 1 for e in field["evidence"]})
        print(field["name"], field["disposition"], pages)
```

要直接运行仓库里的[完整 SDK 示例](examples/sdk_quickstart.py)，请在本地终端输入地址。示例会打印合成字段并在输入旁生成 XLSX，处理敏感材料时请避免记录字段原文。

```bash
read -r -p "Listening URL: " OMNIOCR_URL
OMNIOCR_URL="$OMNIOCR_URL" OMNIOCR_API_KEY="$(cat var/workspace/cli/api_key)" \
  .venv/bin/python examples/sdk_quickstart.py var/demo/smoke-1001.pdf
```

### HTTP API

以 `Authorization: Bearer <工作区凭据>` 鉴权。请求结构以当前服务的 `/openapi.json` 为准，先查看调用账号的能力清单。

| 操作 | 方法和路径 | 实现提示 |
| --- | --- | --- |
| 发现能力 | `GET /api/v1/capabilities` | 读取可用模板、引擎、操作与限制 |
| 提交文档 | `POST /api/v1/jobs` | multipart 的 `file` 和 `options`，同一次提交重试时沿用 `Idempotency-Key` |
| 观察进度 | `GET /api/v1/jobs/{job_id}/events` | SSE 断线续接使用 `Last-Event-ID` |
| 获取修订 | `GET /api/v1/jobs/{job_id}/result` | 同时处理 `partial` 和字段复核状态 |
| 核验证据 | `POST /api/v1/documents/{document_id}/verify` | 检查指定修订的证据引用 |
| 导出 | `POST /api/v1/documents/{document_id}/exports` | 固定版本再选择输出格式 |

自定义字段可从[采购合同字段示例](examples/contract_fields.json)开始，通过 `--fields examples/contract_fields.json` 替换 `--template purchase_contract`。更多接口见[调用索引](docs/llms.txt)。

<a id="eval"></a>
## 怎么判断识别效果

从「评测擂台」选择相同原件，对比原图、退化版本和修复后结果。项目提供 **12 种增强**，覆盖模糊、压缩、旋转、透视、噪声、阴影、对比度、遮挡、降采样、水印和印章。生成退化样本与自动修复分别评估。

一个可复查的例子来自[组合退化对照](docs/adr/0028-combined-scan.md)。第二组的 2 份合成合同各产生 8 张图，每张检查 6 个字段。旧策略命中 **15/96**，新策略命中 **88/96**，仍有 6 处漏读和 2 处错字。这些变体共享原件，不能据此估计业务合同准确率。请用独立来源、盲标真值与关键字段误放率决定是否上线。

[评测方法与复现命令](docs/benchmarks/README.md) · [图像算法索引](docs/algorithms/cv-register.md) · [合成增强](docs/adr/0025-augment12.md)

## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 工作台地址打不开 | 确认服务仍在运行，使用当前输出的 `workbench` 地址，源码启动前先构建前端 |
| 中文读数缺失 | 用 `tesseract --list-langs` 检查 `chi_sim`，核对页面语言和字体 |
| 看不到第二路结果 | 查看能力清单和逐页调度，检查文字层是否已满足处理条件、模型目录是否有效 |
| 重跑后看到旧结果 | 确认工作区、任务 ID、修订号与幂等键。新实验使用独立输出目录 |
| 任务成功但金额仍待审 | 检查大小写、含税与未税、预付款与合同总价的区别，并查看附件中的其他候选 |

## 参与开发与分发

```bash
make check
npm --prefix web test
make preview-package
```

`make check` 覆盖 Python 代码规范、类型、非在线测试与需求追踪。`make preview-package` 需要已安装的前端依赖和构建后端缓存。运行浏览器测试前准备 Playwright Chromium。测试与评测请使用合成或获准公开的数据。

[贡献指南](CONTRIBUTING.md) · [安全与隐私](SECURITY.md) · [版本说明](CHANGELOG.md) · [需求追踪](docs/requirements-traceability.csv) · [引用信息](CITATION.cff)

源码使用 [MIT 许可](LICENSE)。第三方依赖、模型、字体和输入文档遵循各自的条款，详见[第三方许可说明](docs/licenses/README.md)。
