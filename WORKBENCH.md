# OmniOCR-Hub 工作台手册 / Workbench guide

**Apple Silicon 用户**　[在本机运行 GLM-OCR、PaddleOCR-VL、HunyuanOCR](docs/adr/0075-mlx-ocr.md)

**选择独立来源**　同一模型改名、换端口或换提示词后，复读结果仍可能同源。选择不同模型系列可进行交叉核对。版本对比会提示来源相同或无法核实的页面，数字差异仍可查阅。

**添加自己的模型**　从导入页下载配置，在 CPU 工作区导入并重启，之后可单选、批量核对和复读。[GLM-OCR、HunyuanOCR、PaddleOCR-VL 与其他本地服务接入说明](docs/adr/0074-custom-ocr.md)
## 导入 Word、Excel 和 PowerPoint

macOS 本地 CPU 工作台可选用 LibreOffice。安装后在启动工作台的同一终端设置如下变量，再启动服务。使用应用包内的可执行文件，不能填 shell 包装脚本。

```sh
export OMNIOCR_SOFFICE="/Applications/LibreOffice.app/Contents/MacOS/soffice"
```

导入区显示 DOCX、XLSX、PPTX 后，可与 PDF 和图片混合提交。原件与转换 PDF 分开保存。核对工作台的「Office 转换版」标记，页码和坐标对应转换版。Excel 使用打印版式，可能跨页。若需保留原有分页，请先在原应用中核对并导出 PDF。宏、加密文件、嵌入对象及外部数据连接不在支持范围。没有启用转换时仍可直接上传 PDF。

**Office import on macOS**　Set the environment variable above before starting the CPU workbench. Supported files use an isolated LibreOffice process. Verify the PDF page breaks, fonts and spreadsheet print ranges. Evidence coordinates refer to the converted PDF. The original upload retains its own digest.

## 大幅扫描件和长文档

PDF 会在剩余像素额度内选择尽可能高的分辨率。若页面标为失败，请在「流程」查看具体页码和原因。单页太大时可分区导出，整份文件超限时可按章节拆分。多页 TIFF 中超大的单帧会单独标出，其他能处理的页继续解析。请保留原件，核对小字和金额后再使用结果。

**Large scans**　Check failed page numbers in the timeline. Export oversized pages in sections or split long documents by chapter. Keep originals for checking small text and amounts.

## 上传前按文件名批量选模板

1. 添加文件，在队列中展开「按文件名批量选模板」。可填入合同、发票、收据示例，或输入自己的关键词，选择内置模板或已发布的模板版本。
2. 同一行的多个关键词用逗号分隔，命中一个即可。检查预览，例如「合同附件发票.pdf」可能同时匹配两个模板，系统会保留批次设置。可在该文件行单独选择。
3. 点击「应用」确认。需要重配时先撤销，手动选择会保留。最后点击提交。规则只在当前队列生效，不读取正文，不跨刷新保存。中断恢复时沿用已记录的模板。

**Assign templates by filename**　Add files and expand the filename rules in the queue. Map comma-separated keywords to a built-in template or a published version. Review conflicts and choose Apply before submitting. Manual selections survive undo. Rules run locally against filenames only. Recovery preserves selected templates, not the rules.

## 批量导入时核对同名文件和副本

从两个目录选中同名文件时，导入队列会标出同名组内的序号。如果内容不同，两份都会保留。浏览器仅对大小相同的候选逐块比较原始字节，不能完成比较时不会把它们当成重复项。

若想用同一份 PDF 对比两种 OCR 设置，先给其中一行单独选择引擎、语言、模板、分辨率或文字层，再查看「可移除」提示。点击「移除重复副本」只会从当前队列移除内容和设置都相同的多余项，保留每种方案的第一份。明确指定与跟随批次的选项分别保留。原件和已提交任务不受影响。

**Review duplicates before upload**　Files sharing a name get a position within their group. Compare settings first. Removing copies keeps the first byte-identical file for each distinct configuration. Explicit overrides stay separate from inherited defaults.

## 读不准时，先看哪一处

| 看到的问题 | 可以先做什么 | 何时停下来 |
| --- | --- | --- |
| PDF 可复制，但复制结果与页面不同 | 在导入页选「可信文字层 + 图像 OCR 核对」，按冲突页回查可见文字 | 可信文字层可与图像核对。含隐藏文字的页面只用图像识别 |
| 扫描件横放、倾斜或印章压字 | 先用方向校正和纠偏，重叠或拖影明显时再试实验性修复，对照修复前后同一区域 | 修复后笔画消失，回看原件或要求重扫 |
| 两路都读出 110，单位却不同 | 在版本对比中点回数字、同一行的单位和列标题。可先在登录页打开离线体验 | 看不清就留待复核，不能只凭票数选一个单位 |
| 总价与明细对不上 | 先检查币种、含税口径和总价条款，再对照原文大小写和补充协议 | 计算结果只用于排查，缺失的原文金额保持为空 |

**只看首轮识别**　在导入设置勾选「跳过自动局部复读」，或用 `omniocr parse --repair off`。两路 OCR 仍按原计划交叉核对，疑点保留给人工。自适应局部高清复读依赖自动修复，关闭时该设置使用 200 DPI，其他固定分辨率仍生效。取消勾选可恢复原来的自适应设置。默认沿用工作区策略，命令行也可用 `--repair auto` 选择自动模式。

**表格需要核对时**　双引擎审计中，如果 PP-OCRv5 Mobile 和 Tesseract 在同页均识别成功，系统会跳过可能覆盖原有读数的 PP-OCRv5 整表复读。请检查修复记录中转人工的表格，结合原图和两份候选判断。该调整只针对[已观察到退步的组合](docs/audit/phase-176.md)，不会关闭其他局部修复。

**Initial readings only**　Select “Skip automatic region rereads” or pass `--repair off` to keep cross-checks and send unresolved regions to review. Adaptive resolution falls back to 200 DPI while automatic rereads are disabled.

**双引擎审计**　批量导入时选「双引擎审计」，默认核对可信文字层。若手动选了自动识别或工作区设置，可信 PDF 页可能直接读取文字层。检查队列提示，可只切换这些待提交的 PDF。单独指定引擎、仅图像 OCR 的文件及已提交任务会保留原设置。

**查看实际读数**　在「ADE 步骤对照」里点文件名下方的来源页数。假如 1 页 PDF 显示「文字层 × 1、E09 × 1」，双 OCR 仍是 0/1。只有同一页有两个不同 OCR 来源的有效读数才会计入。页数包括缓存，统计首次识别阶段，不合并后续修复或其他版本。分母按文件检查确认的原件总页数计算，缺页也计入。即使全部失败或返回空结果，只要有可用的引擎记录，也会显示异常页数。在时间线点「首读异常」可筛出有引擎失败、返回空结果或没有有效读数的页。同一页只计一次，类别可重叠。空白页也可能没有读数。数字不表示内容正确或已经通过审核。

**按失败原因排查**　如果一路 OCR 成功、另一路没有返回有效结果，在「ADE 步骤对照」选择「识别超时」「内存不足」等已记录的原因。点文件下的页数，可查看对应页的成功来源、失败引擎和处理建议。有明确原因的可导出版本会在 Excel 汇总中附加「首读失败原因」表。每个原因按物理页去重，同页可能有多种原因。请先查看后续重试结果，避免重复提交。

**定位首读异常**　在导入页或批次详情的「ADE 步骤对照」中选择「引擎失败」「空结果」或「无有效读数」，再点文件名下的页数。工作台会列出这次首读中符合条件的页面，点击原件页码核对图像。「清除首读筛选」恢复全部页面。同一页可命中多类，某个引擎失败时其他来源可能仍有读数。筛选仅影响步骤对照，不改变下载选择。

**优先复核多项警告**　在「按字段对照」里，若同一字段有两项以上警告，可勾选「同一字段有多项警告」。括号内是当前页符合条件的文件数。切换字段会重置此筛选。大小写一致时仍须单独核对未税价和税额之和。点字段下的页码回到对应版本的证据，批量 Excel 的「待审核」表也列出各项提示。

**跨文件找条款**　在导入页或已保存的批次中展开「按字段对照」→「跨文件查证」。勾选至少一份文件，选择「识别正文」，输入“违约”或“付款”并点「搜索正文」。每次按顺序读取一份已提交的结果，最多选择当前页的 20 份文件。每份每次显示 12 条，点「下一组」继续，点原文可查看该版本的文字和原页。停止搜索会取消浏览器等待并停止请求后续文件，当前服务端读取可能已经开始。

**原图对照**　在正文检索结果左侧点「核对原图」，最多选两处。选第一处后可以翻到下一组，继续挑选同份文件的另一页或其他文件的段落。每张图都能单独放大、拖动或查看整页，点标题可进入工作台。高亮框按识别时的行、文本块或单元格展示。估算坐标仅供参考，无坐标时查看整页。更换关键词、勾选文件或重新搜索会清空对照，不会改变字段或审核状态。

**Compare source images**　Choose “Check image” next to two text matches. Each page opens at its own source region. Zoom or pan either page independently, or use “Show full page” to inspect nearby clauses. Estimated locations are labelled. Missing coordinates leave the whole page visible.

**查证边界**　搜索使用当前权限可读的识别文字，按行、段落或单元格匹配。忽略大小写和常见全角差异，保留空格，不跨行拼接。同一条文字多次出现检索词只计一条，显示首次命中附近的原文。没有命中时先检查可查页数，再用较短的关键词或直接查看原件。手工更正后的字段值可在「字段和值」中查找。

**Search across files**　Open the field comparison panel for a batch with at least two completed files. Choose files under cross-file lookup, switch to “Recognized text” and submit a phrase. Browse each file independently and open an excerpt to highlight its source revision. Only the selected jobs are searched. Empty results do not establish absence from the original.

**页面出现隐藏文字提示**　如果 PDF 含完全透明、仅裁剪或显式隐藏的文字，系统会跳过该页文字层，避免把肉眼看不到的金额当作原文。打开「文字识别」中的页级明细，点击提示旁的页码核对原图。其他正常页仍按导入设置处理。该检查无法判断所有遮挡、同色文字或错误字符映射。

**定位未拿到双 OCR 的页**　在「文字识别」节点打开页级明细。如果只有部分页拿到双 OCR，点「只看未满足双 OCR 的页」，再点页码查看原图。可信文字层直读是可选的解析策略。遇到引擎失败、返回空结果或缺少记录，先检查原页和后续重试结果，避免重复提交整批。

离线体验只用三张合成样本。刷新会清空选择，下载的 JSON 会区分未查看、已选择和待复核，并保留原始读数。自己的文件请在工作台登录后导入。

[项目首页与快速入门 / Quick start](README.md) · [模型配置](docs/adr/0051-mineru4.md) · [批次对照](docs/audit/phase-125.md) · [审核与导出](docs/adr/0050-batch-fields.md)

在[批次审核](docs/adr/0046-batch-review-files.md)中按文件查看问题分布，点数量筛选审核项，再查看原图证据。

**核对发票数量**　双路识别发现同一数量格有重叠读数时，在「批次审核 → 数量重叠」按明细行查看。点「查看证据」，分别点击 PP-OCRv5 和 Tesseract，对照原图上的框和上下行。切换来源不会写入更正值。确认原提取值正确后可接受，发现误读时填写更正值并提交。无法判断时先保留待审核状态。

**服务费与合同总价**　若小写服务费后面的「元）」换到下一行，在缺失金额审核项点击「核对服务费」。工作台并列展示原文大写、小写和比较结果。请查看上下文判断该费用是否覆盖整份合同。大小写相符只说明两种读数一致。比例付款、不含税价或预算不能直接用作合同总价。

**Service fees and contract totals**　When the yuan unit wraps to the next line, open “Check service fee” in the missing amount review. Compare the words and figures with the original. Confirm the scope of the fee before recording any total. The check leaves the field empty.

采购合同支持[金额局部核对](docs/adr/0044-regional-price.md)及[含税价格交叉核对](docs/adr/0047-gross-reading.md)。批次审核可从金额线索放大原图，区分大小写一致、冲突、仅小写和仅定位区域。明确列出未税价和税额时，审核页还会[核对加总结果](docs/adr/0048-tax-check.md)。

需要集中管理导出和临时文件时，使用[项目专用启动器](docs/adr/0045-local-output.md)。它只设置当前进程及其子进程的目录，保留共享 OCR 服务配置。

Evidence-first, on-premises document extraction for PDFs, scans, stamped certificates, complex tables and bilingual documents: image diagnosis, bounded OCR orchestration, fields grounded in original-image coordinates, a review workbench and reproducible evaluation.

> **状态 / Status：预览，未发布（0.1.0.dev0）。** 项目许可证待权利方批准，未批准前不得公开分发（见 [docs/licenses](docs/licenses/README.md)）。发布候选审计见 [docs/audit/release.md](docs/audit/release.md)。/ Preview, not released; the project licence is pending approval.

## 在 Mac 上批量识别 / Local OCR on macOS

![两份合成扫描合同的实际处理步骤](docs/audit/evidence/phase-78/steps.png)

从源码运行需要 Python 3.12、uv、Node.js 和 npm。把下方模型目录改为已挂载的 SSD 目录。安装器从 Hugging Face 下载固定版本的检测与识别模型及配置，合计约 21.5 MB。再次运行会校验已有文件。识别时无需联网或配置云服务。

```bash
uv sync --frozen --extra paddle
npm --prefix web ci && npm --prefix web run build
export OMNIOCR_PADDLE_DIR="/Volumes/YOUR_SSD/models/OmniOCR/ppocrv5-mobile"
.venv/bin/omniocr-models "$OMNIOCR_PADDLE_DIR"
.venv/bin/omniocr workspace init --var ./var/local-mobile
.venv/bin/omniocr serve --profile cpu --var ./var/local-mobile --host 127.0.0.1 --port 0
```

**断点续传与离线校验**　PP-OCRv5 Mobile 和 MinerU 4 Basic 的下载中断时，保留同目录的隐藏 `.part` 文件并重新执行原安装命令。进度中的第一个数字是已下载字节数。服务器不支持续传时会从头下载该文件。安装器校验长度和 SHA-256 后才启用文件。已有正式文件校验失败时，请先移走提示中的损坏文件，再运行安装命令。仅检查本地权重可执行

```bash
.venv/bin/omniocr-models --check "$OMNIOCR_PADDLE_DIR"
.venv/bin/omniocr-models --check --mineru4 "$OMNIOCR_MINERU4_DIR"
```

打开输出的 `workbench`，用 `key_file` 中的内容登录。选择「采购合同」或「自动选模板 · 混合批次」，拖入多份文件。点「文字识别」查看逐文件耗时与原始读数，再从「批次审核」核对缺失或冲突字段。处理成功只代表流程结束。

一批文件可以[分别选引擎和 PDF 分辨率](docs/adr/0052-mixed-engines.md)。例如合同选 MinerU，收据选 PP-OCRv5，发票可指定增值税模板。先保留自动设置，遇到漏读再对单份文件调整。核对时留意金额是否来自原图，推算值会单独标记。

合同、发票和收据一起上传时，点「应用混合扫描件设置」，自动选模板、校正方向和倾斜。空文件或后缀不符时可以[先提交可用文件，再逐份替换](docs/adr/0055-upload-check.md)。打开任务后可以[查看方向依据，对照纠偏前后同一处原文](docs/adr/0054-local-scan.md)。

**只换失败的文件**　如果 PDF 需要密码或文件损坏，请按提示在本机准备有权使用的可读副本。点击该行的「换用新文件」，确认模板、语言和引擎后再提交。原任务保留在批次中，可从「历次任务」查看。成功文件不会重复提交。逐份提交时，服务端明确拒收的超限文件和格式错误文件会留在队列中，后续文件继续处理。

自动分类显示「待确认模板」时，可以先在「字段」里选择模板，点「预览第 1 页字段」，核对原图中的[金额和单位名称](docs/audit/evidence/phase-96/preview.png)。切换模板不会保存试读结果。确认后点「生成新版本」，系统将重新解析原件。

**跨格原文**　同一行文字横跨多个单元格时，若无法依据词框准确拆分，请打开「表格 → 跨格原文」。点原文定位整行，再点下方行列位置核对各个冲突格。文字框重叠只能说明位置相交，不能确定金额归属。单份 Excel 的 `cell_review` 列出冲突格，`unassigned_lines` 单列未分配原文、工作表、页码和相交格地址。看到 `incomplete_check_page` 时请回原页核对。JSONL 的表格记录用 `unassigned_lines` 引用同页行和单元格，原文仍保留在行记录中。

在「字段」中展开[发票明细核对](docs/audit/phase-186.md)，点选金额定位原文。系统按元复算标明不含税的明细列。看到差额或明细不完整时，请核对漏行、错列和小数点，到复核页更正或驳回。缺失的金额不按零计算。

多页发票可在「表格」中[核对续页、列名和单位](docs/audit/phase-120.md)。点上页或下页表格，检查跨页明细是否连续。没有匹配模板的普通表格可直接查看并下载 Excel。遇到多页 PDF、TIFF 包含多份单据时，先核对[分段预览与表格原文](docs/adr/0053-tables-and-records.md)，再按单据生成新版本。

怀疑读错时，打开最新结果，点[换引擎重读](docs/adr/0057-local-reread.md)。从原件创建新版本，无需重复上传。在「版本」里核对实际识别来源、不同读数和仅一版有值的字段。

**数字待核对**　在批次的已有对照中选择[数字待核对](docs/audit/phase-128.md)，打开版本页查看带高亮的读数。两侧分别保留原文。请结合原图核对正负号、连接符、小数点、百分号和印章附近的数字。

**Check numbers**　Choose [Check numbers](docs/audit/phase-128.md) in the batch comparison, then open Revisions to inspect the highlighted readings, symbols and source regions.

**印章核对**　选择 MinerU 4.4.6 Basic 解析后，在「解析结果」中点[印章核对](docs/audit/phase-127.md)，输入关键词或直接点击候选回看原图。仅定位到区域时也会保留入口。候选不进入正文，不能用来确认签署人或印章真伪。旧结果需用新版 MinerU 适配器重新解析才能显示候选。

**Stamp review**　After parsing with MinerU, select **Parsed page → Stamp review** to search region readings and inspect the source. [Stamp candidates](docs/audit/phase-127.md) stay outside the body transcript. Reprocess older results to see them.

**批量上传中途刷新**　在同一标签页登录，打开「导入 → 核对上传回执」。可从不同文件夹分次选回缺少的文件，或重选整批。查看本地匹配进度，误选时可移除后重选。已收到的原件会跳过，检查设置后再提交。[恢复条件与隐私](docs/adr/0076-upload-recovery.md)

**Batch interrupted**　Sign back in on the same tab, open Import and check upload receipts. Select missing originals in several steps across folders, or reselect the whole batch. Check local matches and review settings before submitting. [Recovery details](docs/adr/0076-upload-recovery.md)

**批量核对多份文件**　完成首读后，在上传页或批次详情展开[批量换引擎交叉验证](docs/audit/phase-117.md)。选择至多 20 份文件，检查可用引擎，逐份选择第二引擎后开始。新版本需要重新审核。请保持页面打开，刷新后可在同一标签页登录原账号，点击[找回批量 OCR 队列](docs/audit/phase-118.md)，核对后手动继续。恢复记录有效期 24 小时，未上传的本地文件需重新选择。完成后回到批次，点[查看已有对照](docs/audit/phase-125.md)，按金额、字段、表格、核对不完整或页面差异筛选文件。点「版本」可回查本次两份读数。读取失败时可单独重试，无需再次识别。表格网格不一致、单元格冲突或仅检测到印章时，展开版本页的对应页码，点[定位首个区域](docs/audit/phase-126.md)回查当前版本原图。PP-OCRv5 支持[局部重读大写金额](docs/audit/phase-124.md)。展开页面可[逐笔核对人民币大小写](docs/audit/phase-123.md)。展开[同值字段](docs/audit/phase-122.md)，查看两路 OCR 是否都能追溯到同一页。规则线框表格可[逐格核对差异](docs/audit/phase-121.md)，按行列定位原件。[发票明细](docs/audit/phase-119.md)可在文本、TXT 和 Markdown 中按顺序查看，合并表头请看表格视图。缺失金额也能从「审核项 → 按字段审核」直接定位。

**Batch OCR cross-check**　[View existing comparisons](docs/audit/phase-125.md) in batch details to filter by issue and retry unread results without submitting new jobs. After the first pass, choose up to 20 local results in Import or the batch detail view. Check available engines, choose a second reader for each file, and keep the page open for sequential submission. Use [Locate first region](docs/audit/phase-126.md) to inspect unresolved grid, cell or stamp evidence on the displayed revision. Open [cell differences](docs/audit/phase-121.md) to locate changed values in matching ruled grids. Check [CNY words against figures](docs/audit/phase-123.md) in each page comparison. Learn about [local PP-OCRv5 rereading](docs/audit/phase-124.md) for ambiguous CNY units. Expand [matching fields](docs/audit/phase-122.md) to check which values have same-page citations from distinct OCR engines. New revisions require fresh review. After refreshing, sign back in to the same workspace in this tab and [verify the saved queue](docs/audit/phase-118.md) before resuming within 24 hours. Local files awaiting upload must be selected again. [Workflow and validation](docs/audit/phase-117.md)

**多 OCR 交叉验证**　从 PP-OCRv5 换到 MinerU 后，在「版本」里展开数字差异。两边的原文摘录按物理页对照，点击「定位当前版本原文」核对页面。仅切换同一引擎的版本、读到 PDF 文字层或来源混合时，界面会单独提示。两路一致仍需复核关键字段。

**跨页查证**　在「解析结果」里输入金额、编号或图号，按价款、签署、图表与标记筛选。点击线索定位原页。MinerU 可保留[印章区域的专用 OCR 候选](docs/audit/phase-127.md)，无读数时只标示位置。签署人须另行核实。[操作与验证范围](docs/audit/phase-110.md) · [五篇 ADE 文章与改进清单](docs/audit/ade-articles.md)

在[批量核对](docs/adr/0050-batch-fields.md)里选择「总计」，切换原文和标准值，筛选异常。点金额即可回到对应文件的[原图位置](docs/audit/evidence/phase-79/source.png)。

![批量检查收据总计](docs/audit/evidence/phase-79/total.png)

这里使用 PaddlePaddle 官方[通用文字行识别权重](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_rec_onnx)，未使用验证码微调模型。PP-OCRv5 Mobile 在本机使用 CPU 逐页识别，支持中英文混排和行框定位。小字诊断中，检测长边从 960 调到 1536 后，四张同模板合成图的整行命中由 20/24 提至 24/24。[方法和限制](docs/adr/0049-paddle-mobile.md)。如需 Tesseract 的词框和专用修复，可在安装后切换引擎。使用 `uv run` 时请加 `--extra paddle` 保留可选依赖。

**Mac 出现 `ENGINE_MEMORY_LIMIT` 时**　先关闭暂时不用的大型应用，在批次中只勾选失败的文件重跑。如果同一页再次停止，PDF 可降低渲染 DPI，图片可另存较小副本后上传，也可以换用已配置的其他 OCR 引擎。PP-OCRv5 Mobile 在可用内存不足 1 GiB 时不启动新页面，单页进程常驻内存超过 1.5 GiB 时停止该进程。限制按进程采样，无法保证整机永不耗尽内存。

**Mac memory limits**　If a job stops with `ENGINE_MEMORY_LIMIT`, free memory and retry just the failed file. If it recurs, lower PDF rendering DPI, upload a smaller copy of the image or choose another configured OCR engine.

合同中明确标注含税的包干总额，若小写完整、大写折到下一行，可在金额复核卡片点击「大写续行」查看第二处原文。发现错字或金额冲突时，Excel 保留两段读数，标准金额留空。
大写金额跨行时，本地 PP-OCRv5 也会[复读断行处的可疑字](docs/adr/0108-wrapped-written-amount.md)。`--repair off` 关闭流水线修复，仍保留引擎内部复读。

同页有两处大写总价时，本地 PP-OCRv5 可[核对「任」与「仟」的形近字读数](docs/adr/0056-repeated-cny.md)。打开金额字段核对大小写和原文位置，关键金额仍需复核。

**[启用 MinerU 4.4.6 Basic](docs/adr/0051-mineru4.md)** 后可在上传页选择 E01，逐页解析段落、合并表头和表格。模型单独下载到 SSD，推理只用 CPU。支持两种引擎的工作台默认使用 PP-OCRv5 Mobile。旧版 MinerU 2.6.4 的授权窗口仅适用于历史远程接口。

**批量导入** 支持 PDF、PNG、JPEG、WebP、BMP 和多页 TIFF。不同材料可在同一批次按文件选模板。若一个文件内有多张单据，在「字段 → 单据分段」核对页界。当首页是合同或封面与第 2 页编号相符，后续页又缺少标题时，可选择「预览合为一份合同」，核对页数、签章和名称再提交。自动判断不明确时保留原文供核对。

<a id="samples"></a>

### 生成 25 份试用文件 / Generate a sample pack

在源码目录配置好 PP-OCRv5 后，执行以下命令。生成器会实际解析每份文件，校验导出包，并把原件、核对清单和操作说明放进一个 ZIP。全部是合成数据，无须上传自己的合同。

```bash
.venv/bin/python -m tools.build_sample_pack --cli .venv/bin/omniocr OmniOCR-25.zip
```

已配置 MinerU 时，可在命令末尾加 `--compare-mineru`。两个引擎会依次读取同一批文件。再次运行请换一个 ZIP 文件名。解压后按文件夹分四次上传，每次选择「自动选模板」和 200 DPI。

| 文件夹 | 内容 | 在工作台核对 |
| --- | --- | --- |
| `01-mixed` | 9 份混合文件 | 多页 TIFF 的单据分段、金额冲突、普通表格导出 |
| `02-forms` | 6 份证书、执照与通知 | JPEG 的识别位置与 PDF 文字层的区别 |
| `03-invoices` | 4 份发票 | 关闭 PDF 文字层，核对第三份的金额冲突 |
| `04-scans` | 6 份扫描件 | 关闭文字层并开启方向和倾斜校正，查看校正前后的原图 |

[查看真实批量上传与两种引擎的核对结果](docs/audit/phase-100.md)。试用包的字段分数只适用于这些文件。五份公开采购合同的默认模式和手动模板结果另行统计。

From the source checkout, run the command above after configuring PP-OCRv5. Add `--compare-mineru` to run both engines sequentially on identical files. Unzip the archive and upload one folder at a time. The root JSON files contain checks and file hashes.

### 单项检查 / Focused checks

开发者可在源码目录运行以下检查。九份合成文件覆盖六种格式、两页独立合同、大小写冲突、换列表格、扫描件和三页原生 PDF。运行约需数分钟，输出汇总 JSON。

```bash
.venv/bin/python tools/check_mixed_batch.py --cli .venv/bin/omniocr
```

**检查证书、营业执照和通知。** 在本地引擎配置完成后，运行以下命令，分别验证同一内容的 PDF 和 JPEG。脚本按原文逐字比对并检查坐标、导出包和实际引擎。只要有字段不匹配就返回非零退出码。当前 PP-OCRv5 Mobile 可能把通知图片中的六角括号读成方括号。请对照原件或用另一个引擎复读，不要按文号格式强行替换。

```bash
.venv/bin/python -m tools.check_form_batch --cli .venv/bin/omniocr --engine E04
.venv/bin/python -m tools.check_form_batch --cli .venv/bin/omniocr --engine E01
```

In Tables, expand **Unassigned text** to locate a line and the cells its box overlaps. Check the original before assigning a value. Single-document Excel exports list these readings separately in `unassigned_lines`. When a location cannot be verified, check the page flagged with `incomplete_check_page`.

For local bilingual OCR, install the wheel with the `paddle` extra and run `omniocr-models "$OMNIOCR_PADDLE_DIR"` once. Set the same environment variable before starting the CPU workbench. Rerun the installer to resume an interrupted transfer. Keep the hidden `.part` files. Use `--check` to verify local assets without network access or writes. The detector and recognizer run locally. Select a template to extract fields and inspect their source lines before export.

<a id="workbench"></a>

## 打开本地工作台 / Open the workbench

安装预览 wheel 后，在同一个终端执行以下命令。第一条命令返回本地登录密钥的文件位置，第二条命令返回工作台地址。打开输出中的 `workbench` 地址，把 `key_file` 文件的内容粘贴到登录页。已有工作区可以重复运行初始化命令以找回文件位置。

```bash
omniocr workspace init --var ./demo-workspace
omniocr serve --profile cpu --var ./demo-workspace
```

从源码启动时，先执行 `uv sync --frozen` 和 `npm --prefix web ci && npm --prefix web run build`，再用 `uv run omniocr` 运行上述命令。/ The local preview wheel includes the workbench. Source checkouts require the web build. The server and initializer must use the same data directory.

## 先试一批文件 / Start with a batch

1. **导入**。在 CPU 工作台载入示例，或选择最多 20 份 PDF 和图片。选择「自动选模板 · 混合批次」与自动语言。每行都能单独改模板、语言和 PDF 文字层。
2. **核对**。打开「任务 → 查看同批文件」，点击处理步骤查看用时和异常。点击字段可回到原图。单个 PDF 含多张单据时，先检查分段。
3. **更正**。英文税率识别有误时，打开「过程」查看本页语言和选择依据。点击原图上方的「本页语言」指定需要修改的页，再确认从原件重新处理整份文件。历史版本保留，审核决定不自动转入。分段后如需改语言，请重新从原件发起解析。
4. **交付**。审核金额和来源冲突后，勾选需要的文件并下载批次汇总表。需要接入检索时可导出带原页引用的 RAG JSONL。

**批量找出需要复核的页面**时，在导入页选择「可信文字层 + 图像 OCR 核对」。在「处理步骤」筛选冲突文件，点击页数条查看具体页和来源。带隐藏文字的扫描件可同时启用扫描修复。[使用说明与统计口径](docs/adr/0038-page-comparison.md)

**核对同一行的多路读数**时，展开「过程 → 整理版面与候选」，搜索金额，点击读数放大原图。跨多个单元格的整行读数会单独标记。[分类和审核说明](docs/adr/0039-line-readings.md)

**红章、运动模糊和倾斜叠加**时，在 CPU 导入页启用扫描修复。打开原图与修复图，可按实际顺序核对印章分离、倾角、拖影方向和长度。在评测台按字段查看漏读和错读。8 张先盖章、再模糊、最后倾斜的合成图，v5 正确定位 38/46 个有值字段，仍有 5 个漏读、3 个错读。[复现和适用条件](docs/adr/0033-aligned-seal.md)

**核对容易读错的公司名和签字人**，打开工作台「审核项 → 查看证据」，点击橙色字词从原图放大镜核对。一键定位使用引擎实际返回的词框。单字差异可对照两次读数并填入更正草稿，仍需审核。低分提示仍有误报与漏报。

**核对合同总价和税额**时，系统会检查明确列出的未税价与税额之和。总价缺失时，在审核页选择「相邻行金额」，核对原图后可选中该行填入草稿。若两行中的大小写金额不一致或大写无法核算，点击[定位第一行或第二行](docs/audit/evidence/phase-256/adjacent-conflict.png)分别检查原图。此时系统停用一键填入。分期款、限额和未税金额需要单独核实，不能直接当作总价。[证据和审核规则](docs/adr/0040-price-evidence.md)

**长合同中找不到金额**时，打开「审核 → amount」，点击可能相关的页面中的页码和关键词。如果金额另起一行，点击「查看上下两行」。对照原图核实是合同总价后，点击「选为补录依据」。仍可手动输入其他页码或关键词。[适用范围](docs/adr/0035-page-clues.md) · [真实合同评测与人工标注](docs/adr/0036-contract-evaluation.md)

**补充协议的签订日期**　若审核页提示「核对日期用途」，请优先查看本次签署页。原协议日期、预计日期和服务起止日期可能出现在同一份文件中。系统不会自动从区间选择一天。带明确签署地点的完整日期可单独定位。

**多页合同编号或签订日期不一致**时，在字段详情打开来源对照。下划线标出差异，点击每一行跳到对应页面核对。委托与服务合同的甲乙方需有明确角色和完整单位名称。

**合同主体缺行或金额中混入字母**，在 CPU 导入页选采购合同、自动语言和扫描修复，可批量上传。在「过程 → 局部重读记录」查看合同主体行的定位和重读结果。打开「审核 → amount → 查看证据」核对原始金额和更正草稿。点击填入草稿后仍需审核。

**印章压住了公司名**，在本地 CPU 导入勾选扫描修复，打开「扫描修复 → 核对章区」，点击附近的文字行。左侧保留印章，右侧显示实际送入 OCR 的图。适用于可检测到匀速拖影和半透明红章的扫描件。旧版任务可以从原件重新解析为 v5。留出组 6 份合成合同共 12 张图，正确且可定位的字段由 43/68 增至 66/68，4 个空栏单列。仍有一个公司名错字和一个金额空值。[适用范围与复现](docs/adr/0030-line-repairs.md)

**手抖、倾斜和红章同时出现时**，在 CPU 导入页勾选扫描修复。进入「扫描修复」，在扫描原图与仅纠偏之间切换，可以放大同一行核对 OCR 输入。评测擂台的组合干扰按干扰顺序和合同字段展示错读、漏读与复核成本。[适用范围](docs/adr/0028-combined-scan.md)

**核对合同双方和签字人**。打开采购合同的「字段」，点击甲方、乙方或签字人。若双方都签字，点击候选原文对照里的不同姓名，左侧会跟随定位。选中原文不会改写提取值。签字人缺失时，可在审核项点击「查看签字栏」放大原图。同页有多个签字栏时，按原文阅读顺序点击[签字栏 1、签字栏 2](docs/audit/evidence/phase-255/signature-lines.png)逐处放大，每页最多列出四处。序号不代表甲乙方。批量 Excel 的「缺失字段定位」也会提示多处签字栏。签字栏为空或无法辨认时保留空值。[识别范围和评测](docs/adr/0027-contract-names.md)

**核对签约日期**。在「批次审核 → 签约日期」中查看证据。点击冲突候选可切换原图位置。更正支持 YYYY-MM-DD 和 YYYY-MM，无法确认具体日期时保留年月。[日期与证据规则](docs/adr/0037-review-calendar.md)

**本机 GLM-OCR 按页核对**。在已配置的服务器选择「导入 → 按页交叉核对」，同一批次可同时处理获准核对的 PDF 和普通文件。管理员可指定页码。工作台显示实际来源与冲突。CPU 工作区也可对格式异常的合同号和签署日期单独重读。[配置步骤和边界](docs/adr/0042-local-glm.md)

**查看多引擎数字差异**。打开「工作台 → 过程 → 整理版面与候选」，按页检查每一路的数字和上下文。采购合同大小写共用一行时，在审核中切换读数可分别高亮对应原文。[核对步骤和边界](docs/adr/0043-price-and-source-review.md)

**金额相同，单位不同**　「整页数字比对」同时展示次数差异和已对齐行的数字分歧。比如定金和尾款分别写着 100 元和 100 万元，两路识别把单位互换时，整页次数相同。选择「数字差异」查看两行，点击可定位的读数核对原图。币符宽度差异（如 ￥ 和 ¥）保留在原文中，不单独计为数字变化。相邻币符的归属按距离提示，请对照表格列和字段名称确认。

**Same digits, different units**　In Numeric comparison, select “Numbers differ” to check aligned lines even when page counts match. A deposit and balance may have swapped units. Select a reading to inspect the source where available. Currency glyph width alone does not change numeric counts. When two values share a currency marker, verify the column and field against the original.

**数字中间有空白**　如遇 `￥120 50.00`、圈号或上标，系统会保留原文，规范金额留空。到「批次审核 → 格式异常」查看原图，核对列边界、千位分隔和脚注。确认金额后再提交更正。

**Ambiguous amounts**　Check the original page for column boundaries, spacing and footnote numbers in the batch format review queue. The source reading remains available even when the normalized value is empty.

**批量找出格式异常**。选择「批次审核 → 格式异常」，检查编号混淆、无效日期、单位和模板约束。点击「查看证据」对照原图。[操作与 SDK](docs/adr/0041-format-review.md)

**批量核对金额**。打开「批次审核 → 我可处理 → 总金额」，跨文件检查总价。再选「字段缺失」可集中补录未提取的金额。「字段冲突」列出同一字段存在多个读数的审核项，点击后可对照原图。需要二审时，另一位审核人确认后更正才生效。[操作说明与 SDK 示例 / Batch review guide](docs/adr/0024-batch-review.md)

Import PDFs and images, inspect the evidence behind each field, review conflicts and export a workbook. In the CPU workbench, automatic templates and purchase receipts can select English or Simplified Chinese per OCR page. A page override creates a new run of the whole source. See [how to change or clear a language](docs/adr/0022-page-language.md).

## 如何选择 OCR / Choose a workflow

| 适用场景 | 入口与实际行为 | 实测范围 |
|---|---|---|
| 日常批量处理 | 本地 CPU，可信 PDF 文字层可直接读取，扫描页默认使用已配置的 PP-OCRv5 Mobile，否则使用 Tesseract。自动语言可按文件或按页调整。 | 中英文合成收据每批 12 份，带定位的正确字段由 71/82 增至 82/82。固定版式。 |
| 手抖、红章叠字 | CPU 导入勾选「运动模糊与红章修复 · 实验」，同时纠偏。[操作与限制](docs/adr/0026-scan-recovery.md) | 另批 15 张合成图中，正确且可定位的合同编号和金额从 12/30 增至 30/30。仅测固定版式，默认关闭。 |
| 轻微倾斜的扫描件 | CPU 导入勾选「自动拉正倾斜扫描件」，可与方向校正合用。 | 12 页合成对照中 30 个目标字段由 12 个增至 29 个正确且可定位，正向页均未误转。 |
| 需要两种独立读数 | 在有效授权下选「交叉核对」。MinerU 定位，GLM-OCR 对照文本。两路均读取图像，Paddle 无需启动。 | 同图对照仅涵盖获准单页合成样本。测试窗口已关闭。 |
| 只验证流程 | 使用 mock 配置和合成真值，测试上传、复核和失败恢复。 | 模拟结果不能衡量 OCR 准确率。 |


在「评测擂台 → 抽取效果对照 → 图像增强」可切换[12 种图像变化](docs/adr/0025-augment12.md)，对比 300 DPI 原图、金额裁片与逐字段结果。运动模糊示例展示识别失败。Python 客户端 `omniocr.sdk.Client` 随项目 wheel 提供。

点击「扫描修复」可以检查抖动前后的同一行，或对照印章覆盖的数字。原件保持不变。修复图用于识别，关键字段仍需人工复核。

## 十分钟首跑 / First run (offline)

以下为 Linux Tesseract 路径。准备 Linux、Python 3.12 和 [uv](https://docs.astral.sh/uv/)。本地 CPU 双语识别需要 `tesseract` 与 `chi_sim`、`eng` 语言包。/ CPU OCR needs Tesseract and the relevant language packs. Mock mode runs without Tesseract.

```bash
uv sync --frozen
uv run omniocr doctor --profile cpu                       # 环境自检 / environment check
uv run omniocr dataset generate --out demo --count 1      # 合成合同 + 真值 / synthetic contract + truth
uv run omniocr parse demo/smoke-1000.pdf --profile cpu \
    --fields examples/contract_fields.json --out demo/out  # 无 tesseract 时用 --profile mock --ground-truth demo/smoke-1000.gt.json
```

## 工作台操作指南 / Workbench guide

<details>
<summary>上传、识别、分段、评测和导出 / Import, OCR, segmentation, benchmarks and export</summary>

**MinerU + GLM-OCR 交叉核对**　在「评测擂台 → 抽取效果对照 → 多引擎核对」按字体查看同图实测，展开评测原图与逐字段结果可按原始像素核对并下载 PNG。36 张固定版式合成合同中，两套引擎各自正确读出 108/108 个目标字段。该指标仅覆盖合同编号和两种金额写法。双引擎[按获准单页样本启用](docs/adr/0021-dual-evidence.md)，默认关闭。离线 CPU 仍可使用大写金额重读与原图复核。

**Cross-check OCR**　Open *Benchmarks → Extraction comparison → Engine checks* for paired results on synthetic forms. The [opt-in local workflow](docs/adr/0021-dual-evidence.md) combines MinerU line locations with GLM-OCR text on approved single-page samples. The default offline workflow keeps visual CNY rereads as reviewer suggestions.

**[多页采购合同](docs/adr/0058-numbered-contracts.md)**　在「字段 → 自动分类」逐页查看封面编号和连续页码的核对结果。自动识别没有把握时，确认整份文件只有一份合同再手动指定模板。

**混合批量解析**　在「导入 → 抽取模板」选择「自动选模板 · 混合批次」，一次可选 20 份文件。每份文件可单独改选模板、语言和 PDF 文字层。不同单据合在同一份 PDF 里时，打开「字段」可逐页预览读数并定位原图。只需原文时，保留默认的「不抽取字段」。

**Mixed batches**　Select *Auto-select · mixed batch* when importing files, or run `omniocr parse input.pdf --profile cpu --auto-template --languages auto --out out`. Explicit language choices take precedence.

**只重试未读页**　在批次列表点击「按页重试」，查看失败原因、具体引擎与预算，点击页码回到原图。打开「评测擂台 → 抽取效果对照 → 重试效果」可按故障类型对比。8 份合成合同使用本机 CPU 识别并模拟部分页失败。已恢复表示收到了识别结果，关键字段仍需核对。

**Page retries**　Open a retry step in a batch to inspect each failed engine, the affected page, and dispatch receipts. Under Benchmarks, filter the paired comparison by fault type. The synthetic study measures recovery and costs under injected faults.

**查看 DeepSeek 实测**　打开「评测擂台 → 抽取效果对照」。在「DeepSeek · 文本抽取」选择历史批次。20 份合成合同支持单独对比规则、DeepSeek 与混合抽取，3 份合成合同仅有规则与混合抽取。可分开查看普通样本与含注入指令样本的字段命中、调用和 token 统计。多单据 PDF可按类型对比本地 OCR，下载匿名计数。两组均为合成样本评测。查看报告不会调用模型。普通上传和分段不会把文档发给 DeepSeek。

**自动校正扫描方向**　在单引擎 CPU 模式（本地 E01、E04 或 E09）的导入页勾选「自动校正扫描方向」，可配合混合批次使用。上传队列显示转正和待核对页，点击可查看方向依据。数字少或意见冲突时保留原方向。发票号码缺字时，可在「过程 → 诊断与局部重读」查看重读区域。在「评测擂台 → 抽取效果对照 → 扫描方向」查看合成配对评测。

**Automatic orientation**　Run `omniocr parse input.pdf --profile cpu --auto-template --languages auto --auto-orient --out out` or pass `auto_orient=True` in the SDK options. This opt-in check uses multiple numeric rows. Confirm uncertain pages before splitting a document. Paired controls include the original upright documents.

**纠正侧放或倒置的扫描页**　在工作台切换页面，点击 ↻ 调整各页预览。点击确认方向并重新识别后，整份原件重新解析，生成可对比的新版本。请先确认方向再分段。发票金额首位有歧义时，可打开重读证据核对含税合计。更正草稿须经审核。

**Sideways scans**　Rotate individual previews before splitting records. Confirm once to rerun OCR on the entire original. The Python SDK accepts clockwise turns by zero-based page index, for example `client.turn_pages(job_id, {0: 270, 2: 180}, idempotency_key="rotate-v1")`.

**一份 PDF 有多张单据**　在「字段 → 单据分段」核对起始页和模板，续页取消勾选。点击「按分段提取并新建版本」后，可按单据查看原文和字段。原文件、历史审核和原页码保留。分段不重复 OCR，每次最多 64 段。未分配页留待后续处理。

**Multiple records per PDF**　Use *Fields → Split records* to check page boundaries and templates. Extract into a new revision, then select a record to inspect its fields. The CLI supports `omniocr doc split DOC_ID --plan ranges.json --idempotency-key split-001 --out split-output`. The plan includes the revision and digest returned by parse.

**倾斜扫描件**　已上传的 CPU 文件可在最新未分段版本里点击「扫描纠偏」生成新版本。选中字段查看纠偏前后，点击局部放大检查同一处原文。MinerU 保留表格线，其他引擎可在识别副本上淡化规则表格线。API 上传选项为 `{"deskew":true}`，CLI 使用 `--deskew`。参见[适用范围、重跑接口与复现命令](docs/adr/0023-deskew.md)。

**按文件推荐分辨率**　工作台默认根据每一行的模板和语言选择 PDF 分辨率。单引擎 E09 简体中文的自动模板和采购收据使用 250 DPI，其他选项使用 200 DPI。图片保留原始像素。API 使用 `"dpi":"auto"`，CLI 使用 `--dpi auto`。大幅面 PDF 可能达到像素预算，可显式降低 DPI。自动读取可信文字层仍需在导入页选择。

**复核后的金额**　更正或驳回生效后，已复核视图和新导出会撤下受影响的旧计算。仍有独立原文的金额会保留。复算列的横线表示没有可用计算结果，不代表零。点选读数可查看原文。[查看双人复核示例](docs/audit/phase-189.md)

**短收据**　首行是「收据」或 RECEIPT 且有完整总计的图片可用自动模板。多页文件若包含多张收据，在「单据分段」确认每张收据的起始页，再点选各段核对金额。缺少小计或税额时保留总计原文，等待复核。收据模板只确认有明确依据的人民币金额单位，外币保留原文。[查看示例](docs/audit/phase-188.md)

**从采购收据核对到 JSON**　在 CPU 工作台「导入」中选择「载入 8 份采购收据」。队列已设置中英文、设备采购收据模板和 250 DPI 纯视觉识别，可改为自动读取文字层。提交后在「字段」中逐行点击品名、数量、单价和金额，核对原文和复算。两份样本故意把小计印成总计。可在「评测擂台」下载原始 PDF，比较三种设置。

**From receipts to JSON**　Import the eight synthetic receipts, inspect the source of each reading and compare printed and calculated amounts. See [the paired development measurements](docs/audit/evidence/phase-39/paired.json). The CNY template assumes a single tax rate with no discounts or fees.

**本地检索 / Local retrieval**　从工作台导出可信的 RAG JSONL，用 `omniocr retrieve one.jsonl two.jsonl --query "采购合同" --limit 5` 查询本地文件。默认仅检索已接受的原文片段，未完成审核时可能为空。加 `--review-only` 单独核对待审核片段。返回版本、来源摘要、原文位置和 BM25 相关度。不联网、不创建持久索引。Use trusted exports from the same authorized scope. Text digests detect accidental changes and do not authenticate file origin.

**试用逐页路由**　在 CPU 工作台的「导入」页载入 5 份合成 PDF，选取文字层、解析模式和渲染分辨率后提交。打开任务时间线查看选路依据、实际识别来源和原件局部重读。在评测页对比同页结果、下载 PDF 和原尺寸 PNG。

**Try the CPU workbench**　Load five synthetic PDFs from Import, choose page resolution and submit. Inspect page routing and rereads in the timeline. Benchmarks includes source files and paired results. The historical remote MinerU evaluation has ended. [Local MinerU 4 Basic](docs/adr/0051-mineru4.md) is available on CPU. GLM-OCR was checked on the same approved synthetic pages. PaddleOCR-VL remains unverified. The optional local PP-OCRv5 Mobile path has been tested on synthetic pages and public procurement documents. The preview runs without these services.

**查看整个批次的 ADE 过程**　在「任务」打开批次，横向对比九个步骤的状态和耗时。点击耗时进入该文件的具体尝试，核对负责的智能体、前置步骤、预算和输出。右侧审核进度单独列出仍需核对的字段和页面。

**Filter by failure reason**　Choose a recorded cause such as Timeout or Memory limit in Compare ADE steps. Open the matching page count to see the available readings, failed engines and recovery guidance. The optional workbook includes a First pass failures sheet when known causes are available. Causes count distinct pages and can overlap. Check later attempts before retrying.

**Find first-pass issues**　In Compare ADE steps, choose Engine failure, Empty output or No reading. Open the page count below a filename, then select an original page number to check the image. Use Clear first-pass filter to restore all pages. Categories overlap. A failed engine can coexist with a usable reading from another source. Filtering the steps leaves the download selection unchanged.

**Inspect a batch**　Compare ADE steps across files. Open a cell to inspect the exact attempt, its agent assignment, dependencies, budget and output. Use the review column to check outstanding evidence.

**分段后如何下载**　在「任务 → 查看同批文件」勾选最新结果，再选择「附加 Excel 汇总表」。批次步骤表标注复用的识别版本。「分段单据」按单据列出原页码和字段，「行项目」按商品行排列。打开版本对比可从变化的字段返回原图。

**下载前核对**　勾选文件后展开「核对所选文件及版本」。检查文件名、版本号、待审核项、首读异常和双 OCR 读数页数，再按需要点进对应任务。历史版的待审核数量可能未知。即使不勾选 Excel，仍会提示已知的待审核项。

**核对双方编号**　甲乙双方可能各自编号。进入合同编号的审核项，加载证据后可点带「甲方合同编号」或「乙方合同编号」的候选回看原页。批量下载时勾选 Excel 汇总，若有明确归属，可在「各方合同编号」按原文标签和页码查找。此表展示原始读数，审核后的选用值看「字段明细」。没有标签时请核对原件。

**复核换行金额**　批量下载时勾选「附加 Excel 汇总表」。若当前版本仍有未结的人民币金额缺项，且合同价格或服务报酬总额在相邻两行有可定位的数字片段，可在「跨行金额核对」按文件名、物理页和审核 ID 回查原图。首行与续行分列保存，续行开头的零会保留。大写疑字不换算。数字相符也要核对条款和金额用途。没有这张表不代表金额已通过审核。

**选定两行金额**　在「查看缺失金额」打开「小写金额跨行」，分别点击两段数字查看原图。仅当同页相邻两行的数字与完整大写金额相符且分隔符正常，才会出现「选定两行并填写」。核对总价用途后点击，检查填入值再提交。可取消选定并清空。关键金额还需要另一位审核人独立选择相同两行并确认相同数值。复核结果分别引用两段原文，初始识别版本不变。

**Verify an amount across two lines**　Open “Review missing amount” and “Amount across two lines”. Inspect both original lines. When the digits, grouping and amount in words agree, choose “Select both lines and fill” and check the total before submitting. A second reviewer must independently select the same evidence and value for critical amounts. The reviewed result cites each fragment separately.

**合并查看多份表格**　在导入队列或任务中心选中结果。任务列表可一次选择已加载的当前版本，最多 20 份。打包时会重新核对版本，新任务或版本变化时请刷新后再选。也可逐个选择历史结果。勾选「附加 Excel 汇总表」和「汇总表格单元格」，下载后打开 `summary.xlsx`。有表格时，「表格单元格」按原始单元格逐行列出，合并格只列一次。按序号、任务 ID 和版本区分同名文件。表格名 `p3_t2` 对应物理第 3 页的第 2 张表，位置采用 Excel 的 A1 地址。表头和单位只供核对，网格冲突时留空。跨格原文单列在「跨格原文」工作表，取消单元格明细仍保留该表。超过容量限制时按文件拆批。

**Combined tables**　In Jobs, select up to 20 current results from the loaded list or pick historical results individually. Choose “Include Excel summary” and “Include table cells” or call `client.export_batch(job_ids, workbook_locale="en", include_table_cells=True)`. Filter “Table cells” by file number, job ID and revision. Each merged cell appears once. Check inferred headings and units against the original. “Unassigned lines” is included whenever applicable, even without the optional detail sheet.

**检查缺页**　先看 `summary.xlsx` 中的「批次总览」。如有失败、部分完成或跳过的页面，可在「异常页面」按文件名和版本核对物理页码及操作建议。单份 Excel 的 `page_issues` 会排在第一页。批量 ZIP 的 `manifest.json` 在对应文件下记录 `page_issues`。因像素超限无法完整导出可搜索 PDF 时，可先切换到 Excel 核对，拆分或缩小原图后再上传。

**Page issues**　Check the Overview and Page issues tabs in the optional batch summary. Affected individual Excel files open on `page_issues`. Physical page numbers start at 1. Keep the ZIP manifest with CSV and JSONL files to retain this information.

**查找未提取的合同字段**　在批量导出的 `summary.xlsx` 打开「缺失字段定位」，按文件序号和字段筛选。当前版本中仍待审核的合同编号、甲乙方、金额、签订日期和签字人，每项最多列出六个可能相关的物理页。页码留空表示未定位到可用关键词，可回到原件检查。搜索词只用于查找。请核对原页，尤其注意费用上限、跨行金额和计划日期。金额或签字人未写明时保留缺失状态。

**从 Excel 定位原文**　在「字段明细」「证据定位」或「OCR 分歧」表复制最后一列的定位码，回到原工作区的「任务中心 → 从 Excel 定位原文」。一次可粘贴 200 行，不含表头。字段码打开指定字段及当前审核结果，审核可能在导出后更新。原文码按引用打开文档行。只有页面或视觉区域时打开整页，精确坐标保留在表内。浏览器后退可继续查看下一处。重复位置会合并，刷新或退出登录后清空。工作区变更或版本过期时，请核对原任务并重新导出。

**Find sources from Excel**　Copy up to 200 cells from the last column of Fields, Evidence or OCR conflicts without the header. In the original workspace, choose Job center → Find sources from Excel and paste. Field codes open the field with its latest review for that revision. Source codes select the cited line or open the page for visual evidence. The original coordinates remain in the sheet. Use Back for the next location. Duplicates are grouped. Refreshing or signing out clears the list. Export again if the revision has changed.

**先核对数字**　在批量复核的「重点核对」选择「数字分歧」或「跨栏重叠」。也可打开「按文件查看 → 按字段」，点击某份文件的数量。这里按审核组计数，同一组可能同时命中两列。加载证据后，点击「跳到数字分歧」逐行核对。高亮保留原始符号、前导零和小数点。两路数字数量不一致时展示各自全部数字，不能据此推断对应关系。跨栏重叠数字请切换来源框查看。旧任务可由具备敏感证据权限的审核员点击「更新数字标记」，按文件从已保存的候选补算。暂停会先完成当前文件，下次继续处理剩余文件。原始审核原因和决定保留。缺失的跨栏信息不能补推，无法比对的组请在「OCR 分歧」中核对。

**Review numbers first**　In the batch inbox choose “Number differences” or “Overlapping rows”. Alternatively, choose “Review by file → By field” and click a count. These are review groups and can overlap. After loading evidence, use “Jump to numbers” to check the original readings. Different counts highlight all numbers without guessing a match. Reviewers with sensitive evidence access can select “Update number markers” for older batches. Pause finishes the current file. Resume processes only the remaining files. Saved candidates are reused without rerunning OCR or rewriting earlier decisions. Check unavailable groups manually under OCR conflicts. Missing overlap evidence cannot be reconstructed.

**按来源看原图**　在单份或批量复核中打开识别分歧，加载证据后点「查看来源框」，再次点击返回当前行。只有引擎提供了实际行框时才能切换。看到「跨栏读数含数字分歧」时，点击「跳到重叠处」轮流检查同组各行，核对数字是否属于相邻列。查看来源框不会修改文字或批准结果。升级后若旧的复核凭据失效，请重新加载证据。

**Inspect each source**　Open a recognition conflict in the workbench or batch inbox and load evidence. Select “Show source box” to inspect the measured line, then “Back to line” to return. “Jump to overlap” cycles through affected lines in the group. Check adjacent columns before deciding which digits belong to the field. Changing the highlight does not edit or approve a reading. Reload evidence if a receipt from an earlier version expires.

**对照 OCR 分歧**　在导入队列或任务中心勾选「附加 Excel 汇总表」和「附加 OCR 分歧读数」。打开 ZIP 中的 `summary.xlsx`，按「OCR 分歧」中的审核 ID 和原文锚点筛选。文档行是当前解析文本，每条来源读数保留自己的引擎、候选编号与原图坐标。标为「跨多个区域」的读数仅供上下文核对。整页或行序差异不指认具体错误行。只有当前版本仍待审核的分歧会列出，没有时省略此表。此表含原始候选文字，请妥善保存。若文件过大可分批下载。

**Compare OCR conflicts**　Choose “Include Excel summary” and “Include OCR conflicts”, or call `client.export_batch(job_ids, workbook_locale="en", include_ocr_conflicts=True)`. Filter the OCR conflicts sheet by review ID and line ID. A reading spanning several regions is context for the line. Page-only comparisons leave line details blank. This optional sheet contains sensitive source text and only appears for pending differences in current revisions.

**逐页核对导出来源**　勾选「附加 Excel 汇总表」。只要至少一份文件有首读记录，`summary.xlsx` 的「首读来源」表就会按原件物理页列出引擎。PDF_TEXT 是 PDF 文字层，E04 是 PP-OCRv5 Mobile，E09 是 Tesseract。双 OCR 表示两种独立 OCR 来源有读数，不代表内容一致。空结果、失败、无记录分别标注。分段复用和历史任务缺少自身记录时不会借用其他版本的来源。通过序号及任务 ID 对照「版本记录」和压缩包清单。

**Check before downloading**　Expand the file list to inspect revisions and outstanding reviews. When at least one selected job has first-pass records, the optional Excel summary includes a First pass sheet. It lists physical pages, readings, failures and empty outputs for each pinned job. Dual OCR measures source coverage, not agreement. Match the job ID to Versions and manifest.json.

**下载前遇到审核变化**　如果有同事在你预览后认领任务、提交更正或完成复核，工作台会停止本次下载。点击刷新，核对文件版本和审核详情，再手动下载。即使待审核数量没变，也要检查是否有新的更正建议。

**Pin the review preview**　With review access, keep the snapshots from the exact rows shown to the user. A 409 `BATCH_CHANGED` requires a new preview and user confirmation. The API still accepts older clients without snapshots.

```python
rows = list(client.jobs(batch_id=batch_id, include_review_counts=True))
selected = {row["job_id"]: row["review_snapshot"] for row in rows if row.get("result_revision")}
if selected:
    archive = client.export_batch(list(selected), review_snapshots=selected, require_latest=True)
```

**跨文件核对**　在上传队列或任务中心勾选文件，选择附加 Excel 汇总表后打包下载。打开 `summary.xlsx`，从「批次总览」按状态筛选，到「待审核」查看提示，再按序号查找原始读数、原图位置和版本。疑似漏位的金额在双人复核通过前留空。

**Compare files**　Choose “Include Excel summary” in the upload queue or Jobs. In the SDK, use `client.export_batch(job_ids, workbook_locale="en", require_latest=True)` for current results. If a run was superseded, refresh the batch before downloading. For explicitly selected historical jobs, omit `require_latest`. The workbook includes Records for split pages and Line items for indexed fields when applicable. Open `summary.xlsx` and match rows by sequence number across Overview, Pending, Fields, Evidence and Versions. Omitting the locale keeps the original archive format.

**批量核对合同**　在上传批次按金额漏位状态筛选。点开橙色待处理或蓝色待复核标记，加载证据后可在工作台跳到同批下一份。金额结案后仍可单独处理缺失日期等其他问题。

**Batch review**　Filter a saved batch by amount alert status. Open the flagged field, inspect the evidence and move to the next file. Closing an amount alert leaves the other fields independently reviewable.

**核对异常金额**　打开任务的「过程」→「诊断与局部重读」，查看本次重读的目标和实际裁剪范围。切到「审核项」，打开金额并点击「查看证据」。如有重读建议，首位会高亮。对照原图后，可选择「填入更正草稿」并核对币种及小数点。该操作不会提交决定。发现币种符号和数字之间多出字母时也会提示核对。混合 PDF 确认分段后仍能查看原始页上的重读建议。可疑金额在审核通过前保持空值，原始 OCR 读数保留。

**Check a missing digit**　Open the repair step to inspect the crop. In Reviews, load the amount evidence and compare the highlighted first digit with the source. “Use reread as draft” fills the correction box. It requires a separate decision and independent review for critical fields.

**对比识别效果**　在评测页选择「合同字词间距」并逐页查看差异。四批合成数据的字符错误率从 5.48% 降至 4.58%，改善来自字词间距。关键字段规范化匹配仍为 76/77。该结果仅覆盖离线合成样例。

</details>

<details>
<summary>审核流程与多智能体协作 / Review and ADE orchestration</summary>

在工作台导入合同或发票后，打开任务即可查看原图。点击底部处理步骤可以检查状态、前置步骤、尝试次数和耗时。在「字段」中点击一个值会定位来源，在「解析结果」中可按行、词或字符检查当前页实际可用的定位粒度。审核后可按版本导出 Markdown、JSON、CSV、XLSX 或可搜索 PDF。点击「合计金额」或「合计税额」即可回到对应原文，核对差异后再做审核决定。

### ADE 多智能体协作 / Agent workflow

在「过程」点击核对运行证据，可检查每次成功 OCR 调用实际读取的图像和所属尝试。展开局部重读记录，查看处理方式、原区域和送入引擎的图像尺寸，再点击「查看实际重读范围」定位原图。[适用范围和回放规则](docs/adr/0032-raster-receipts.md)

Choose **Process → Verify run evidence** to check the images used by completed OCR calls. Cache reads and older records without image receipts are counted separately. Expand **Local reread history** to compare the source region with the actual OCR input size.

点击工作台底部任一步骤，打开「步骤输入与调用」。有过程读取权限的用户可切换输入快照，核对授权范围、实际读取的材料、预算用量、恢复情况和调用状态。列表从新到旧排列。快照是同一次尝试的累计读数。遇到「送达未确认」时先核对服务端记录，避免重复请求。

Open **Stage inputs and calls** to inspect cumulative snapshots, resource usage, checkpoint recovery and provider records. An uncertain remote delivery blocks automatic resend.

在工作台打开修复记录，点击尝试即可对照识别输入与表格范围。管理员可在「评测擂台」点击「导入优化前后两份样例」，切换基线、筛选退步页并点击文件核查字段。

Open a repair attempt to inspect its crop and target. In Benchmark Arena, admins can import the paired synthetic reports, switch baselines, filter regressions and inspect individual files.

在任务中打开「过程」，点选角色查看本次执行的输入、输出类型、预算和依赖关系。展开各次尝试耗时，按执行或排队时间查看，点任意一行可追到该次尝试。逐页合流区分页面交付、单一来源、多来源一致和文字分歧。存在分歧时，点击「仅异常页」再打开审核队列，核对原图和各来源读法。页面审核会保存决定。需要更改提取值时，在相应字段的审核项中提交更正。

批量设置文字层后，可在任务中心筛选待核对的 OCR 分歧页。使用上一处和下一处逐条检查同页不同读法。每组最多 16 行，遗漏必需行时需重新取证。

缺失字段可搜索原文。如果整行漏识别，按页浏览后可选择未识别区域补录。无法辨认时选择「保留缺失」。关键字段需两名审核员分别核对，人工转录和 OCR 引用分开保留。

For a missing field, search for a line or browse a page and select an image region. Choose **Keep missing** when the image is inconclusive.

Open **Process** on a job to inspect the pinned agent for each step. Select a page to inspect its source, or open review items to compare conflicting readings. The workflow uses versioned document-processing roles. Only the finalizer can commit a revision.

在「过程」展开一个步骤，具有操作权限的用户可以查看该次尝试的授权输入、选择、实际读入、略过数量，以及对应的工具调用和请求摘要。

在「过程」点击「核对运行证据」可检查文件引用和装配摘要。对本地规则抽取任务，运行 `omniocr replay JOB_ID --profile cpu --var ./demo-workspace` 可在临时数据库中使用原始 OCR 回应重放，比较字段、文本和位置。

在审核队列领取条目后，点击「查看证据」即可对照原图局部，或切换整页查看上下文。关键字段支持双人复核，生效的更正与原始机器值可分别导出。

在「解析结果」中切换 HTML 或 JSON 可以核对合并单元格的行列跨度。导出 Excel 会保留合并结构，导出 JSONL 会按阅读顺序将每张表与所在章节关联。

在批量导入队列勾选已有结果的文件，选择格式后点击「打包下载」。离开导入队列后，也可以在「任务」中搜索并勾选历史结果下载。压缩包按顺序和原文件名分目录，清单列出每份结果的版本、任务、审核记录和摘要。下载回执可以展开查看整包 SHA-256。

Python 客户端可用 `client.export_batch(job_ids, "json")` 下载同一格式的压缩包。下载 ZIP 后，可以用 `omniocr verify-export export.zip` 核对归档内的文件。加上 `--sha256 <下载回执中的摘要>` 可同时核对整包与该次导出是否一致。

在任务中心勾选「仅看待审核文件」，可从每份文件的待审核计数进入审核列表。工作台字段区可按「缺失关键字段」筛选，查看本次提取未找到的关键值。

批量导入和任务中心会显示每份文件已结束的步骤数。点击计数即可打开该任务的处理过程。点「定位待处理文件」下的文件名，跳到对应行替换文件、重试或检查结果。「移出成功项」会保留有首读异常、失败、取消、部分成功及尚未完成的文件。已结束的异常任务也可单独移出队列，仍可在任务中心查看。

批量导入可一次选择最多 20 个文件，在同一队列为合同和发票分别指定模板。点击文件旁的待审核数量，即可打开这份文件当前版本的待审核列表，并对照原图，失败的提交可单独重试。

在「评测擂台」点击「导入合成评测样例」即可查看随包的实测报告，也可以导入自己的报告，按文件展开每页的替换、遗漏和多识别数。使用同一批 11 份合成文档，混排空格修正使整页字符错误率从 10.52% 降到 8.66%；关键字段规范化匹配为 23/24。规则冻结后新增的 6 份样本上，字符错误率从 11.96% 降到 9.07%。

</details>

### 核对原票和本票 / Compare invoice references

在批次审核中选择「票据号码」，载入证据。点击[原票或作废票读数](docs/audit/evidence/phase-216/web/reference-zh.png)可放大原图的对应位置。这些读数仅供对照，不能一键填入更正值。点击「返回本票」核对当前发票再决定是否接受。若只有原票信息，请定位本票证据或保留缺失。历史版本未区分票据归属的备选项也需要人工核实。

In batch review, select Bill number and load evidence. Select a referenced or voided invoice to inspect the original image. Use Back to invoice to return to the extracted number before accepting it. If only a reference is present, locate the current invoice or keep the value missing.

### 重开批次与连续审核 / Reopen a batch

- 在导入页或任务中心点击「查看同批文件」。批次页可以收藏，重新登录后按当前工作区权限读取。默认每份文件显示最新任务，勾选「包含历史任务」可查看历次运行。
- 在解析工作台点击左上角文件名，切换同批文件，也可以直接打开另一份文件的处理步骤、待审核项或 OCR 分歧。
- 上传未成功时，在文件行点击「重试」。解析中断时，在恢复面板检查原因后勾选重跑。若上传响应丢失，有任务读取权限时重试会先查收件记录。已收件的文件直接找回原任务，沿用原设置。需要更换模板时请打开原任务重新提取。查收失败时会暂停，请恢复连接后再试。浏览器刷新会丢失尚未送达的本地文件，请重新选择。历史文档未记录批次时仍可在任务中心逐份查找。

Open a batch from Import or Jobs and bookmark its URL. Sign in again to see the latest job per document. Switch on previous runs for history. Select the filename in the workbench to move between documents. Only accepted files are persisted. With job read access, retrying an interrupted upload checks for a receipt first. Already accepted files retain the original settings. If the check fails, restore the connection and retry.

**检查未包含的文件**　在导入队列或同批文件列表打包时，展开下载按钮下方的未包含文件清单。点击文件可定位到对应行。清单按当前列表统计，不含筛选掉或已移出的文件。未勾选、待替换或尚无解析结果的文件不会进入本次 ZIP。其他文件完成后请重新核对并下载。

**Check ZIP coverage**　Expand the omitted files under the download button and select a name to jump to its row. Counts cover the current list only. Files excluded by filters or removed from the queue are outside the count. Download again to include later results.

**逐份上传**。多份长扫描件同时入队时，等待也会占用每份任务的处理时限。SDK 可用 `client.submit_batch(paths, serial_timeout=1200, on_submitted=lambda index, job: print(index + 1, job))`。每次上传后等任务结束再提交下一份。最后一份仍需用 `client.wait` 等待。等待期间使用独立的 HTTP 请求超时。若回执含 `wait_error`，保留该任务编号，后续文件标为 `deferred`，不会取消已提交的任务。用相同批次键恢复即可。命令行示例可加 `--serial`。重新运行示例时，为保护本地文件，已导出的工作簿仍会另存。

**按批次续传**。CLI 示例为 `omniocr parse a.pdf b.pdf --profile cpu --template purchase_contract --languages auto --out out`。每个任务写入独立子目录。SDK 使用 `receipt = client.submit_batch(["a.pdf", "b.pdf"], options={"schema": {"template": "purchase_contract"}, "languages": "auto"})`，检查 `receipt["files"]`。submitted 只代表已受理。每批 1 至 20 份。重试保持文件顺序与选项，CLI 加 `--batch-key`，SDK 传 `batch_key=receipt["batch_key"]`。若需要在进程中断后恢复，首次提交前自行生成并保存批次键。参见[混排合同号与批次规则](docs/adr/0040-price-evidence.md)。

Python SDK 调用 `client.submit(..., batch_key=group)` 时，同一批次共用一个随机编号（16–80 位英文字母、数字、短横线或下划线），每份文件使用独立的幂等键。用返回的 `batch_id` 调用 `client.jobs(batch_id=batch_id)`，加 `batch_history=True` 查看历史。重跑调用 `client.rerun(job_id, idempotency_key=key)`。每次有意发起的新操作使用独立键，不确定响应时沿用原键。

混合上传可逐份指定提取模板和识别语言，其他文件沿用批次设置。解析完成后，打开任务的处理过程可核对本次任务配置的语言包。语言设为自动时，CPU Tesseract 在内置采购合同和增值税发票上选择简体中文。CLI 可指定 `--languages auto`，API 可提交 `"languages": "auto"`。评测页可导入批量评测样例，逐份查看漏提、错提、证据页和字符错误率。[批量评测样例](docs/audit/evidence/phase-22/batch-eval.json)

<a id="first-run"></a>

**首次运行与排错 / First run**

从项目根目录执行 `bash tools/first_run.sh`。脚本在 `var/firstrun/run.*` 创建独立环境，Git 用户使用当前已提交版本的浅克隆，源码包用户使用解压目录。两份合成合同共三页。运行后用浏览器打开终端输出的本地报告，点顶部文件名切换到相应结果，点字段查看高亮，页码菜单可查看另一页。保留报告旁的输出目录以使用下载链接。运行目录含本机密钥，请勿公开整个目录。

默认使用 FIXTURE 和 PDF_TEXT。若已安装通用 PP-OCRv5 Mobile 权重，用 `bash tools/first_run.sh --paddle "$OMNIOCR_PADDLE_DIR"` 将第二组换成 E04 纯图像识别。每组检查合同编号、日期、金额，共六项。仅金额开头的单个人民币符号和两端空白可忽略。读数或来源有差异时报告会显示待核对并返回非零状态。流程中断时查看运行目录中的 doctor.json 或相应阶段的 JSON。若提示缺少字体，请检查系统字体或设置 OMNIOCR_SYNTH_FONT_DIR 指向含 dejavu/DejaVuSans.ttf 和 droid/DroidSansFallbackFull.ttf 的目录。

Each run uses a fresh directory. Git checkouts test committed HEAD. Keep the output folders beside report.html for ZIP downloads. Never share workspace credentials. A nonzero exit flags incomplete jobs, failed verification or a sample mismatch. The synthetic checks do not measure accuracy on your documents.

输出（节选，合成数据）：每个字段带原值、规范值、处置和证据——页、原子、候选、源图哈希与原图像素多边形；关键字段在没有校准风险上界前一律进入人工审核。/ Every field carries its evidence; critical fields always go to review until a calibrated risk bound exists.

```json
{"name": "contract_no", "raw": "HT-2025-1625", "normalized": "HT-2025-1625", "critical": true,
 "disposition": "needs_review", "reasons": ["CRITICAL_FIELD_REQUIRES_REVIEW"],
 "evidence": [{"page_index": 0, "atom_id": "p0-l1", "granularity": "line", "localization": "native",
   "coordinate_space": "original_render_px", "polygon": [[201.5, 245.9], [669.9, 245.9], [669.9, 281.6], [201.5, 281.6]],
   "source_sha256": "c47b89…", "candidate_id": "cand_…"}]}
```

`export.zip` 包含 IR JSON、Markdown、证据 JSON、字段 CSV 和校验清单。工作台也支持单独导出 XLSX 与可搜索 PDF。`uv run omniocr serve` 启动本地 API 与双语工作台（`/app/`，需先 `npm --prefix web ci && npm --prefix web run build`）。Python SDK 示例：[examples/sdk_quickstart.py](examples/sdk_quickstart.py)。

| 模式 / Mode | 引擎 / Engine | 范围标签 / Scope |
|---|---|---|
| `--profile mock` | 合成 fixture provider，按真值回放 | `mock`（只验证流程，不代表识别能力） |
| `--profile cpu` | 本地 Tesseract（E09），配置模型目录时默认 PP-OCRv5 Mobile（E04），可另配 MinerU 4 Basic（E01） | `offline_real` |
| 现网 OCR | E01 和 E02 已验证限定的单页合成样本，其余按注册表状态 | Disabled unless authorized |
| DeepSeek | 合成样例的文本抽取合同，普通上传默认不外发 | Approved synthetic text samples only |

<a id="checks"></a>

## 开发与质量门禁 / Development

首次打包先执行 `uv sync --locked` 和 `npm --prefix web ci`，再运行 `make preview-package`。检查报告在 `var/phase7-preview/check.json`。本机若需要验证打包后的 Tesseract 识别、金额复核与批量导出，运行 `python tools/check_preview_package.py --cpu-batch --out-dir var/cpu-preview --report var/cpu-preview/check.json`。这个回归用例依赖固定字形，需设置 `OMNIOCR_SYNTH_FONT_DIR` 指向包含 `dejavu/DejaVuSans.ttf` 和 `droid/DroidSansFallbackFull.ttf` 的绝对目录，并安装 Tesseract 中英文语言数据。在 `var/phase7-preview` 内运行 `shasum -a 256 -c SHA256SUMS`，逐项核对源码包、wheel、macOS ZIP 和 CycloneDX 依赖清单。校验和仅用于检查文件完整性，不能证明发布者身份。直接使用 `uv build` 前需先执行 `npm --prefix web run build`。修改界面源码、引用的评测数据或编译产物后，请重新构建前端。开发模式 `uv sync` 可以先于前端构建。

```bash
make check            # ruff、mypy、pytest、追踪表 / lint, types, tests, traceability
make web-check        # 前端 vitest、tsc、build、Playwright
make preview-package  # 离线生成并安装验证本地预览包，产物在 var/phase7-preview/
make supply-chain     # 锁文件、SBOM、许可、秘密与漏洞扫描、可复现 wheel
make release-check    # 以上全部 + 覆盖率门槛（核心 ≥90%，全局 ≥80%）
```

PostgreSQL 16 可用 [临时隔离测试](docs/adr/0006-postgres-isolated-instance.md)，支持通过 `--bin-dir` 指定本机二进制目录，无需连接已有数据库。贡献流程见 [CONTRIBUTING.md](CONTRIBUTING.md)，安全报告见 [SECURITY.md](SECURITY.md)，变更见 [CHANGELOG.md](CHANGELOG.md)，性能与基准方法见 [docs/benchmarks](docs/benchmarks/README.md)，运维演练见 [docs/operations](docs/operations/drills.md)。

## 已知限制 / Known limitations

- 本地 CPU 已验证 PP-OCRv5 Mobile、MinerU 4 Basic 和 Tesseract。合成与公开样本覆盖有限，未验证通用准确率及 GPU 工作负载。
- 自动接受默认关闭：没有冻结的校准记录与漂移基线时，关键字段全部人工审核。
- 性能：本机单页 fast 路径 p95 ≈1.3 s，约为单引擎基线的 2.2 倍，未达 NFR-09 建议目标，原因与数据见 [docs/benchmarks](docs/benchmarks/README.md)。
- 无发布许可证、无容器镜像与 PyPI 包；部署、推送、发布需授权。

<a id="design"></a>

## 规格与设计 / Specification and design

| 需要 / Need | 文档 / Document |
|---|---|
| 产品、算法和全部需求 / Product, algorithms and requirements | [Requirements and gates](REQUIREMENTS.csv) |
| 前端与系统验收 / Visual and system assurance | [前端视觉、交互与验收](docs/design/frontend-visual-system.md) |
| 审计、状态和复审 / Audit and resumption | [当前状态 / Current state](docs/audit/current_state.md) · [追踪表 / Traceability](docs/requirements-traceability.csv) |

在服务器的获批独立开发工作区启动编码工具。先跑离线 CPU/mock 垂直链，再按依赖完成 P0/P1。阶段结束提交脱敏审计及获准共享的源码、测试、命令和退出码。真实引擎调用、共享 GPU、内部文档、部署和发布各需相应授权。

Open the approved isolated development workspace on the server. Start with the offline CPU/mock path, then implement all P0/P1 work in dependency order. Submit sanitized audit records and approved source and test evidence per phase. Live OCR calls, shared GPU, internal documents, deployment and publication need separate authorization.

### 按正文规则选模板 / Route by document text

文件名无规律时，在上传页选择「按正文规则选模板」。每条规则填写两个不同的固定栏目名，指定内置模板或已发布的模板版本。最多六条，逐文件指定的模板优先。规则会随任务保存，待恢复上传的设置也可能保留在当前浏览器会话。只填通用标签，避免填写姓名、账号或合同编号的实际值。

Example API options for a mixed batch. Replace the second target with a published version available in your workspace.

```json
{
  "body_rules": [
    {"terms":["合同编号","甲方"],"schema":{"template":"purchase_contract"}},
    {"terms":["发票号码","开票日期"],"schema":{"name":"my_invoice","version":1}}
  ]
}
```

同一引擎须在同一页读到两个标签，合并后再次核对。打开「字段」查看命中页并点击证据定位。多页文件还需确认续页关系。命中冲突或证据不足时保留正文，核对分段后再指定模板。选中模板不代表字段已通过审核。

Use two fixed field labels per rule, with up to six rules. Avoid personal values in saved rules. An explicit per-file choice takes priority. Routing reuses first-pass OCR and checks the merged transcript. Inspect evidence in Fields. Review ambiguous files and page boundaries before choosing a template manually.

### 复核缺失金额 / Review a missing total

当复核页显示「限额或预算」时，请检查实际结算条款。即使大小写一致，也不能把上限直接填作合同总价。系统会保留原文供定位，隐藏该处的金额草稿。

在批次的 OCR 对比中选「金额待核对」。即使数字完全相同，系统也会提示相邻的元与万元、币种标记、计价单位或周期差异。展开版本对比，点击数字差异定位当前原文，核对金额归属、倍率及单位。标记变化只提示复核，不自动换算。

在任务的「金额风险」中，若总金额没有可核对的原文，点击「查看缺失金额」切到字段复核。也可以直接在「按字段审核」选择金额。点选标有「小写金额跨行」的推荐页，再分别定位两行，对照原图中的千位符、小数点和大写。遇到疑字时保留缺失，避免只把第二行的数字当作总价。

Under Amount alerts, choose Review missing amount to open the field review. Select a page marked Amount across two lines and inspect both source lines. If the original remains unclear, keep the value missing.

### 可搜索 PDF / Searchable PDF

导出 PDF 后先看文字层回执。同一位置已有相同文字时，导出会复用原文，避免搜索结果重复。新增片段数只统计新写入的文字对象。段落或单元格按整个区域定位。无可靠框的读数不会写入隐藏层。只有既未新增、又未匹配到文字的页面才列为覆盖缺口。原文与识别读数有差异时会保留两者，金额请对照原页核实。需要完整转录时请同时导出 TXT 或 JSON。签名文件请保留原件，派生 PDF 不保留签名效力。

打包下载前留意部分完成的任务。压缩包的 manifest.json 按所选顺序记录每份文件的 job_status。PDF 条目的 text_layer 含 placed、region_segments、skipped_without_bbox 和 pages_without_added_text（页码从 1 开始）。发现缺口时，下载提示中的序号与压缩包目录序号一致。同一版本曾下载过旧 PDF 的用户可以重新导出，无须重新 OCR。

Searchable PDF preserves the source appearance. New text uses the available word, line, paragraph or cell bounds. Region highlights are approximate. Unlocated text remains available via TXT or JSON. Check the download notice and the ZIP manifest for partial jobs and pages without added text (one-based). Keep the original signed document. Generate a new export to use Unicode search on older revisions.

<a id="contract-evaluation"></a>
### 离线评估合同字段 / Evaluate contract fields offline

可在源码仓库中为自己的 PDF 生成[离线标注页](docs/audit/evidence/phase-152/form.png)，用工作台批量导出的 JSON 压缩包生成[汇总报告](docs/audit/evidence/phase-152/score.png)。截图来自两份合成合同和模拟读数。

1. 将开发集与校准集原件的 SHA-256 小写摘要放入非空的 `excluded.txt`，每行一项。另选未参与开发或校准的合同，按来源核对相似扫描件。以下命令中的目录请换成自己的本机私有目录，包含原件、标注和本机路径的文件请勿提交。
2. 在仓库根目录生成新表单。只读取所选 PDF 的摘要、路径和页数。支持每份不超过 256 MiB 的 PDF。原件保留在原位置，表单和报告都不会覆盖已有文件。

```sh
private="$HOME/contract-evaluation"
uv run python tools/contract_form.py "$private/excluded.txt" "$private/form.html" "$private"/test/*.pdf
```

3. 在本机浏览器打开 `form.html`，逐份查看原件，标注合同编号、甲方、乙方、合同总额、签订日期和签字人。先独立标注，勿参考模型读数。点击「下一处待标注」检查遗漏。保存草稿后可用「恢复草稿」继续。下载完成后将标注 JSON 移到私有目录。两位标注者各自从空白表单开始。
4. 在工作台使用合同模板批量处理同一组文件，下载首次修订、未经人工审核的 JSON 批次 ZIP，可附带 Excel。可输入多个 ZIP 或独立结果 JSON，切勿混入重跑、审核或拆分版本。批次文件在本机直接核验，无需解压。
5. 用 `--second` 比较两份标注。出现差异时按第一份表单中的序号及字段回看原件，完成裁决后再评分。单人探索可省略该参数，不能据此声称已经完成独立双人核验。

```sh
uv run python tools/contract_holdout.py "$private/annotations.json" "$private/excluded.txt" \
  "$private/batch.zip" --second "$private/second.json" --html "$private/report.html"
```

打开 `report.html` 查看覆盖率、标准值严格匹配、金额与日期规范化匹配、匹配且证据同页、无依据预测及风险接受。没有明确值时比例留空。缺少预测的文档仍计入分母。该评估不衡量全文字符错误率，页码匹配也不能代替人工核对证据区域和合同角色。

The source tools generate a local PDF annotation form and score first-revision JSON batch archives. Keep files private. The optional second annotation is compared before scoring. Agreement alone does not establish reviewer independence.
