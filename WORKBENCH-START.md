# OmniOCR-Hub · ADE-multiagents

把一批 PDF 和扫描件变成可核对的结构化数据。点开合同金额、发票明细或印章读数，直接查看原页证据。两路 OCR 有分歧时，可以并排核对原文、保留更正记录，再导出结果。

**Local document extraction with visual evidence.** Process mixed batches, compare OCR readings and trace fields back to the original page. The CPU workflow runs locally after model installation.

[快速开始](#start) · [English quick start](#english) · [完整手册](WORKBENCH.md) · [用自己的合同评估](WORKBENCH.md#contract-evaluation) · [Python SDK](examples/sdk_quickstart.py) · [验证记录](docs/audit/current_state.md) · [设计文档](WORKBENCH.md#design)

**接入自己的 OCR 模型**　从导入页生成配置，支持 [GLM-OCR、HunyuanOCR、PaddleOCR-VL 和其他本机视觉服务](docs/adr/0074-custom-ocr.md)。在导入页用合成样图试读，再选择本批次引擎、逐份覆盖或两路核对。[Apple Silicon 本机运行指南](docs/adr/0075-mlx-ocr.md)

**先试一个容易漏掉的错误**　数量都是 110，单位却有两种读法。下载并解压源码，双击 [web/public/demo/index.html](web/public/demo/index.html)，点选读数，看看哪些数字需要重新核对。三个合成样本使用预先记录的真实 OCR 输出，可离线导出选择，无需安装或登录。

**Try it offline** · Unzip the repository and open `web/public/demo/index.html` in a browser. Inspect the source, compare readings and save your decisions as JSON. No server or model needed.

![同一份库存表，两个引擎把单位读成了 9 和 g，点击数量或单价即可定位原格](docs/audit/evidence/phase-134/demo.png)

<details>
<summary>查看批量解析的九个处理步骤 · Batch trace</summary>

![两份合成合同的九个处理步骤、逐项耗时和 OCR 来源](docs/audit/evidence/phase-78/steps.png)

</details>

> **本地预览 · 0.1.0.dev0**　尚未正式发布。项目许可待权利方批准，当前不授予公开分发许可。请查看[许可说明](docs/licenses/README.md)和[发布检查](docs/audit/release.md)。Preview only. Project licence pending.

<a id="start"></a>

## 在 Mac 上启动

使用本地预览包 `omniocr-0.1.0.dev0-macos.zip` 时，解压一次，先看「开始使用.txt」。准备好 uv 后，双击「启动工作台.command」。首次需要联网获取依赖和模型。工作台在本机启动后会打开浏览器，双击「打开登录文件.command」即可查看登录密钥。

首次下载到 SSD 时，可双击「下载本地模型.command」，选择外置盘上的父目录。程序从 Hugging Face 下载 PP-OCRv5 Mobile（约 22 MB）到其下的 ppocrv5-mobile 文件夹，显示每个文件的进度。中断后重新选择同一父目录可续传。校验并初始化成功后，双击「启动工作台.command」即可复用。工作区位置不变。

**复用 SSD 上的 PP-OCRv5 Mobile**　先停止已运行的工作台。双击「选择本地模型.command」，选中同时包含 `det.onnx`、`det.yml`、`rec.onnx`、`rec.yml` 的文件夹。位置会在校验通过并初始化工作区后保存。下次双击启动时重新校验原目录，无需拷贝权重。外置盘断开时会提示重连。选择「恢复默认」仅清除记录。临时参数 `--paddle` 和环境变量 `OMNIOCR_PADDLE_DIR` 优先于已保存的位置。此设置只对 Mac 启动脚本生效。

要使用已部署的本机 OCR 服务，在导入页生成配置，双击「导入OCR模型.command」选择该文件，重启后先用样张检查。需要认证或自定义工作区时，见[模型接入说明](docs/adr/0074-custom-ocr.md)。

**复制到同一台 Mac 的外置 SSD**　先停止工作台，复制整个程序目录并保留原件、原 Python 运行时及目录内的 `var/launcher`。目标磁盘需支持符号链接和执行权限。在新目录双击「检查离线环境.command」，它会校验界面和模型，在临时工作区关闭 PDF 文字层，使用 PP-OCRv5 Mobile 试读合成编号和金额并验证 ZIP。通过后从新目录运行 `./启动工作台.command --offline`，确认任务可用。外部模型与工作区仍在原位置。

此入口默认使用 `~/Library/Application Support/OmniOCR-Hub/` 保存模型与工作区。已有其他工作区时请参照下方的 `--workspace` 选项。不要将旧工作区和新工作区混用。脚本未做 macOS 签名或公证。

## 一条命令启动工作台

安装和使用工作台无需 GitHub 账号或 GitHub Actions。首次安装需获取依赖和模型，准备好本机缓存后可离线启动。

准备 Python 3.12 和 uv。从 Git 克隆时还需 Node.js 22 和 npm。若使用带有匹配 `web/dist` 的项目源码包，启动器会校验并直接复用界面。进入源码根目录运行

```bash
python3 tools/workbench.py
```

打开输出中的 `workbench` 地址，用 `key_file` 指向的文件内容登录。进入「导入」即可批量上传。按 Ctrl+C 停止。只在本机监听，历史记录默认保存在 `var/workbench`。

- 首次启动在 `var/launcher` 安装依赖、准备界面，从 Hugging Face 下载并校验 PP-OCRv5 Mobile。已有权重时追加 `--paddle "/路径/ppocrv5-mobile"`，以后启动使用相同路径。
- 断网重启追加 `--offline`。启动器会检查完整界面，缓存损坏时可从匹配的 `web/dist` 自动恢复。若缺少可用构建、依赖或模型，先准备好本机环境再启动。
- 这个入口使用独立 CPU 配置。可用 `--workspace "/路径/工作区"` 打开已有本地工作区。使用自定义模型、MinerU 或外部数据库时请按下方手动方式配置启动。

## 用 Python 批量导出合同

启动工作台后，在项目根目录另开一个终端。把端口替换为启动时显示的端口。若指定了其他工作区，请将第二行改成启动时显示的 `key_file` 路径。

```bash
export OMNIOCR_URL="http://127.0.0.1:端口"
export OMNIOCR_KEY_FILE="$PWD/var/workbench/cli/api_key"
var/launcher/env/bin/python examples/sdk_quickstart.py "合同 A.pdf" "合同 B.png"
```

大批扫描件建议在文件名前加 `--serial`，等上一份处理结束再上传下一份。终端逐份显示任务编号。中断后，使用打印的 `--batch-key` 和原顺序、原文件续传。已受理的任务会复用，已导出的 Excel 会另存新文件。

[SDK 示例](examples/sdk_quickstart.py)按采购合同模板一次提交 1 至 20 份文件。终端会显示字段原文、复核状态和页码，请在可信环境中使用。每份结果保存到原件旁边，同名 Excel 已存在时另存为 `.2.xlsx`、`.3.xlsx` 等。单个文件缺失不影响其他文件。退出码 0 表示全部处理成功，2 表示参数或连接等启动问题，3 表示存在失败、未确认或仅部分完成的文件。导出后仍需复核关键金额。

上传大文件时可直接使用 `client.submit(path)`，SDK 会分块读取。批量任务可加 `--serial` 逐份等待完成。上传期间请勿编辑原件。启用重试时，不可回退的输入流会使用临时磁盘空间，提交结束后自动关闭临时文件。

## 用一条命令检查两份合同

从 Git 克隆或解压源码后，在 macOS 或 Linux 上运行。需要 Bash、uv 和 Python 3.12。Linux 还需 DejaVu Sans 和 Droid Sans Fallback 字体。首次同步需要下载依赖，无需启动服务器。

```bash
bash tools/first_run.sh
```

打开终端最后输出的 `report.html`。点击金额、编号或日期定位原页，查看参考值，并下载已校验的 ZIP。默认分别检查模拟读数与 PDF 文字层。已有下方配置的 PP-OCRv5 Mobile 权重时，用 `bash tools/first_run.sh --paddle "$OMNIOCR_PADDLE_DIR"` 关闭文字层并实测图像识别。[运行和排错](WORKBENCH.md#first-run)

## 手动配置和示例文件

**打包分发**　从源码运行 `uv sync --locked`、`npm --prefix web ci` 和 `make preview-package`，可得到带工作台的源码包、wheel、依赖清单和安装检查报告。在产物目录运行 `shasum -a 256 -c SHA256SUMS` 核对文件。[打包说明](WORKBENCH.md#checks)

从源码目录开始。准备 Python 3.12、uv、Node.js 22 和 npm。下例使用 macOS 和 PP-OCRv5 Mobile。首次安装会下载依赖和固定版本的通用 OCR 权重。模型目录可改为已挂载 SSD 上的可写目录。

```bash
uv sync --frozen --extra paddle
npm --prefix web ci
npm --prefix web run build

export OMNIOCR_PADDLE_DIR="$PWD/var/models/ppocrv5-mobile"
.venv/bin/omniocr-models "$OMNIOCR_PADDLE_DIR"
.venv/bin/omniocr workspace init --var ./var/local-mobile
.venv/bin/omniocr dataset generate --out ./var/sample --count 2
.venv/bin/omniocr serve --profile cpu --var ./var/local-mobile --host 127.0.0.1 --port 0
```

1. **登录**　打开服务输出的 `workbench` 地址。用初始化时 `key_file` 指向的文件内容登录。不要分享密钥或把它提交到仓库。
2. **上传**　在「导入」中选取 `var/sample` 下的两个 PDF，选择「采购合同」。JSON 是核对用的标准答案。想测试扫描件识别时，关闭 PDF 文字层。
3. **核对**　从「任务 → 查看同批文件」进入处理步骤。点「文字识别」看每页实际用了哪个引擎，再点字段回到原图。没有可靠证据的关键字段需要人工复核。
4. **导出**　勾选文件下载批次汇总表。单份结果支持 JSON、Markdown、表格和可搜索 PDF。[更多试用文件](WORKBENCH.md#samples)包含 25 份合成合同、发票、证书和扫描件。

下次启动只需在终端重新设置同一个模型目录，执行上面的 `serve` 命令。工作区保留历史版本。使用 `uv run` 时记得加 `--extra paddle`。

## 选择识别方式

| 材料或问题 | 建议操作 |
| --- | --- |
| 中英文合同、收据和图片 | 先用 [PP-OCRv5 Mobile · E04](docs/adr/0049-paddle-mobile.md)。使用通用文字识别权重，提供行框。 |
| 合并表头、复杂段落、印章 | 另装 [MinerU 4.4.6 Basic · E01](docs/adr/0051-mineru4.md)，在导入时选引擎。内存不足时会拒绝启动识别，建议只开一个工作台。 |
| 需要词框或扫描修复 | 安装 Tesseract · E09 及对应语言包，参阅[工作台手册](WORKBENCH.md)。 |
| 上传时误刷新 | 同一标签页重新登录后[核对上传回执](docs/adr/0076-upload-recovery.md)，整批重选也只补交缺少的文件。 |
| 多种材料一起上传 | 每批最多 20 份，支持 PDF、PNG、JPEG、WebP、BMP 和[按页处理的多页 TIFF](docs/audit/phase-164.md)。选择「自动选模板 · 混合批次」，逐份确认模板和页码分段。 |

### 模板没有提取这条约定，怎么找？

在批次中展开「按字段对照」→「跨文件查证」，勾选要查的文件，选择「识别正文」。输入“违约”或“付款”，点击任意[匹配片段](docs/audit/phase-139.md)回到对应版本的原页。每份文件单独显示可查页数。搜索不重新运行 OCR。

选择[条款问答](docs/audit/phase-165.md)，可以问“什么时候付款？”或“是否自动续签？”。支持八个中英文主题，分别列出每份文件的相关原文和待查线索。点开页码核对原件。

点两处「核对原图」可[并排查看原文](docs/audit/phase-140.md)，分别放大合同条款与附件中的金额、单位或日期。

### 两路读数不同怎么办？

配置第二个本地引擎后，在批次展开「批量换引擎交叉验证」。选择文件、检查引擎并提交，保持页面打开。第二次识别从原件创建新版本。回到批次点击「查看已有对照」只读取结果，不会再次提交任务。

- [单侧读数](docs/audit/phase-163.md)可筛选只有一个版本在某处读到文字的文件，点开原图检查漏读、误读或位置偏移。
- [数字待核对](docs/audit/phase-128.md)可查看符号变化和印章附近的数字。[金额对照](docs/audit/phase-123.md)同时检查人民币大小写。
- [表格待核对](docs/audit/phase-126.md)可定位冲突单元格。网格无法对齐时保留原文和未核实状态。
- [印章核对](docs/audit/phase-127.md)支持查找 MinerU 的区域候选。候选不能证明印章真伪或签署人身份。

**中文表单建议先用 E04。** 在 [10 张 XFUND 表单的 701 个区域](docs/audit/phase-243.md)中，E04 单路完全匹配 440 处，加入 E09 后为 439 处。第二路可用于找分歧。用[本地核对页](docs/audit/phase-242.md)切换识别框，检查跨栏和文字正确但位置偏离的区域。

两路一致也可能读错。查看[重复明细的行列定位测试](docs/audit/phase-254.md)、[公开合同与合成样本](docs/audit/phase-100.md)、[真实合同的脱敏统计](docs/audit/phase-108.md)及[五篇 ADE 文章的对照清单](docs/audit/ade-articles.md)。现有样本不足以推算任意文件的准确率。

<a id="english"></a>

## English quick start

**Batch SDK example** · Set `OMNIOCR_URL` to the local server origin and `OMNIOCR_KEY_FILE` to the printed key file path. Run `var/launcher/env/bin/python examples/sdk_quickstart.py a.pdf b.png` for up to 20 purchase contracts. Add `--serial` to wait between uploads. Resume with the printed `--batch-key` and the original files in the same order. The script prints field values to your terminal and saves a separate workbook beside each input without replacing existing files. Check any partial results and review critical values.

Pass a path to `client.submit(path)` for streamed uploads. Keep the file unchanged until submission completes. With retries enabled, non-seekable inputs use temporary disk space for replay.

**Check a Mac installation offline** · Stop the workbench and copy the entire installed folder to a writable volume on the same Mac that supports executable files and symbolic links. Keep the original folder and Python runtime. Run `./检查离线环境.command` in the copy to verify the UI and weights, run a synthetic PDF through CPU OCR and check the ZIP in a temporary workspace. Then run `./启动工作台.command --offline` and check your jobs. The external workspace and models remain in place.

**Download directly to an SSD on Mac** · Run `./下载本地模型.command "/path/to/models"` to install into the `ppocrv5-mobile` subdirectory. Repeat with the same parent to resume. Successful setup remembers this location.

**Reuse PP-OCRv5 Mobile on a Mac** · Stop the workbench and run `./选择本地模型.command "/path/to/ppocrv5-mobile"`. This checks four pinned files in place and remembers the directory for future launches via `./启动工作台.command`. Run `./选择本地模型.command --default` to forget the path without deleting the models.

**Local workbench** · From a source checkout on macOS or Linux with Python 3.12, uv, Node.js 22 and npm, run `python3 tools/workbench.py`. Sign in at the printed workbench URL using the contents of the indicated key file. The first run prepares an isolated UI and installs verified PP-OCRv5 Mobile weights. A source distribution with a matching web/dist can skip Node.js and npm. That build also restores damaged UI caches offline. Add `--paddle "/path/to/models"` to reuse existing weights. Add `--offline` on subsequent launches. History stays in `var/workbench` by default. Stop with Ctrl+C.

**CLI demo** · Run `bash tools/first_run.sh` on macOS or Linux with uv and Python 3.12. Linux needs DejaVu Sans and Droid Sans Fallback. Open the printed local report, select a field to highlight its evidence and download a verified ZIP. The default checks mock readings and embedded PDF text. To test image OCR with existing PP-OCRv5 Mobile weights, pass `--paddle "$OMNIOCR_PADDLE_DIR"`.

Use Python 3.12, uv, Node.js 22 and npm. Run the [setup commands](#start) from the repository root. Set `OMNIOCR_PADDLE_DIR` to a writable local or SSD directory. Open the printed `workbench` URL and sign in with the contents of `key_file`. Choose English, import both PDFs under `var/sample` and select the purchase contract template. Inspect each field on its source page before export.

[Bring your own local OCR service](docs/adr/0074-custom-ocr.md). In Import, choose **Try custom models on a sample** to compare first readings before sending any of your files.

To exercise image OCR from the CLI, run the following in a second terminal with the same model directory configured. The first command produces `result.json` and `export.zip`. The second checks the archive manifest.

```bash
.venv/bin/omniocr parse ./var/sample/smoke-1000.pdf --profile cpu --engine E04 \
  --native-text off --auto-template --var ./var/cli --out ./var/result
.venv/bin/omniocr verify-export ./var/result/export.zip
```

For a second reading, [configure MinerU](docs/adr/0051-mineru4.md), then open **Batch OCR cross-check**. The workbench compares versions and highlights differences. Stamp readings remain separate from body text. Review critical fields manually.

[Development checks](WORKBENCH.md#checks) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

我在 [**X @huahua11022**](https://x.com/huahua11022) 分享 AI 前沿资讯、AI Agent 开发和 AI Infra 实践，也聊大模型实测和开源项目。欢迎关注！
