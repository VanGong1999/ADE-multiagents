# 当前状态 / Current state

> 以下是工作台合并前的历史记录。发布状态和测试结果仅适用于记录中的版本。

[Phase 266](phase-266.md) · 按首读失败原因筛选多路 OCR，查看原页、处理建议与 Excel 记录。

[Phase 265](phase-265.md) · Mac 识别进程内存保护、批次恢复和双路结果保留。

[Phase 264](phase-264.md) · 扫描合同含税包干价标签复读，PDF 与 JPEG 批量对照。

[Phase 263](phase-263.md) · 逐处核对签字栏日期，标记正文引用日期的归属风险。

[Phase 262](phase-262.md) · 在批次审核按明细行对照发票数量，切换原图并核验更正。

[Phase 261](phase-261.md) · 开票与签订日期的原行选择，发票数量重叠提示和复核。

[Phase 260](phase-260.md) · 低分辨率合同甲乙方和发票合计金额的双路选择与原文核对。

[Phase 259](phase-259.md) · 降低噪点扫描页的轮廓处理开销，复核 13 份开发合同首页。

[Phase 258](phase-258.md) · 在原批次更正失败文件，保留成功任务及历史。

[Phase 257](phase-257.md) · 页面灰度统计复用，核对原图与渲染结果。

[Phase 256](phase-256.md) · 跨行金额大写校验与冲突提示，支持切换两行原图。

[Phase 255](phase-255.md) · 签字栏逐处放大，Excel 显示同页多栏提示。

[Phase 254](phase-254.md) · 重复行逐格验证，恢复签署人原行与连写税率。

[Phase 253](phase-253.md) · 发票单元格去重并保留两路证据，价税合计保留货币原文。

[Phase 252](phase-252.md) · 优先展示角色标签完整的公司原文，保留候选分歧。

[Phase 251](phase-251.md) · 双路识别去除收据跨列重复，数量保留原始来源。

[Phase 250](phase-250.md) · 批量按首读异常筛选并跳到对应原件页。

[Phase 249](phase-249.md) · 中文发票按实测词框核对明细，单独识别的数量保留两路支持。

[Phase 248](phase-248.md) · 合并带序号标点的发票重复明细，保留双路证据。

[Phase 247](phase-247.md) · Mac 解析子进程启动隔离与六份混合文件复测。

[Phase 246](phase-246.md) · 旧批次复用已保存读数补算数字筛选标记，逐份暂停并保留审核决定。

[Phase 245](phase-245.md) · 批次与文件可筛选数字分歧和跨栏重叠，逐行查看数字差异。

[Phase 244](phase-244.md) · 单份和批量复核可切换各引擎原框，跨栏数字分歧单独提示。

[Phase 243](phase-243.md) · 双路 OCR 跨栏重复读数保留为待复核证据，避免再次写入单元格。

[Phase 242](phase-242.md) · 表单核对可按引擎分层显示实际识别框。

[Phase 241](phase-241.md) · Mac 双路 OCR 按内存逐页分组，批量文件仍逐份处理。修订上一轮批次计时的证据范围。

[Phase 240](phase-240.md) · PP-OCRv5 减少输入复制，11 份开发合同首页原文、框与复读记录一致。

[Phase 239](phase-239.md) · Mac 跨盘保留原件并从 SSD 检查离线环境、合成 PDF 识别和导出。

[Phase 238](phase-238.md) · Excel 字段和证据分别定位，校验字段名称、序号与文档版本。

[Phase 237](phase-237.md) · Excel 的 OCR 分歧可在任务中心批量定位到原文或整页。

[Phase 236](phase-236.md) · 含项目名称与签订地点的合同表单可按相邻单元格提取。

[Phase 235](phase-235.md) · Mac 首次下载可直接选择 SSD，显示分文件进度并支持断点续传。

[Phase 234](phase-234.md) · Mac 可选择并记住已校验的模型目录，支持离线重启和恢复默认。

[Phase 233](phase-233.md) · 合同表单支持同一行一组或两组标签和值，按实际列位置核验。

[Phase 232](phase-232.md) · 合同摘要按表头与数据格覆盖范围配对，双引擎重叠表头进入复核。

[Phase 231](phase-231.md) · 合同号与协议编号核对，拦截旧编号与无关模型引用。

[Phase 230](phase-230.md) · 批量 ZIP 下载时核对选择和结果版本，支持停止后重试。

[Phase 229](phase-229.md) · PDF 局部高清渲染和可搜索副本按需加载依赖，核对 11 份合同局部输出。

[Phase 228](phase-228.md) · 排除修订前签订日期，核对六份合成合同和真实开发集回放。

[Phase 227](phase-227.md) · 图片预检保留完整解码，去除重复的 BGR 工作图，核对两版沙箱输出。

[Phase 226](phase-226.md) · 中断的批量上传可分次补选，显示本地匹配进度，重新核对已确认回执。

[Phase 225](phase-225.md) · 批量重读核对同图金额位置，区分数字错位与单纯顺序变化。

[Phase 224](phase-224.md) · 同页数字核对保留币种、倍率和计价周期，定位跨区域的完整候选行。

[Phase 223](phase-223.md) · 两份 PDF 渲染相同时按来源和页序隔离 OCR，复用前核验模型版本。

[Phase 222](phase-222.md) · 逐页释放扫描图，按估算字节限制 OCR 缓存，验证双引擎混合批次。

[Phase 221](phase-221.md) · 排除重复旧价，六份合成变更合同的当前金额均通过来源核对。

[Phase 220](phase-220.md) · 导入队列标明缺失状态，刷新不重传，返回后保留字段搜索。

[Phase 219](phase-219.md) · Mac 混合批次按源文件、页码、原文和位置核对，24 份开发样本共 332 个字段。

[Phase 218](phase-218.md) · 补齐依赖许可元数据与前端摘要，打包前检查清单是否过期。

[Phase 217](phase-217.md) · PDF 页面复用只读位图，减少高分辨率渲染的中间数组。

[Phase 216](phase-216.md) · 原票读数仅供对照，保留原图跳转、批量预览和工作簿提示。

[Phase 215](phase-215.md) · SDK 路径上传和预检渲染按块读取，保留工作副本校验。

[Phase 214](phase-214.md) · 区分本票与原票、作废票信息，保留备选位置和复核提示。

[Phase 213](phase-213.md) · 模型追问限于原分块和指定字段，重复读数不再增加票数。

[Phase 212](phase-212.md) · PDF 预检跳过位图依赖，11 份合同共 81 页结果一致。

[Phase 211](phase-211.md) · 大图和透明图分块转换，降低上传及 PP-OCRv5 读取时的内存峰值。

[Phase 210](phase-210.md) · Apple Silicon 工作台可直接生成单款或三款 MLX 模型配置。

[Phase 209](phase-209.md) · Mac 预览包支持导入自定义 OCR 配置并使用服务端认证。

[Phase 208](phase-208.md) · Mac 工作台移动目录后从新路径启动，支持保留原工作区。

[Phase 207](phase-207.md) · 排除比例款和说明文字，支持核对单位换行的服务费。

[Phase 206](phase-206.md) · 优先定位签字栏，排除日期、常见单位落款和签章说明。

[Phase 205](phase-205.md) · Excel 可附加待核对的 OCR 来源读数与原图坐标。

[Phase 204](phase-204.md) · 上传重试先核实收件记录，打包前列出未包含文件及原因。

[Phase 203](phase-203.md) · 跨行金额可同时选定两行，双人复核后分别保留原文和坐标。

[Phase 202](phase-202.md) · Mac 本机 PP-OCRv5 减少启动开销，13 张首页与 24 张局部图输出一致。

[Phase 201](phase-201.md) · 区分引用编号与本合同编号，异常日期保留原文并标记复核。

[Phase 200](phase-200.md) · 汇总工作簿增加缺失字段定位，审核线索排除失效行和错配原图。

[Phase 199](phase-199.md) · Mac 全文批次 13 份 88 页，逐项核对 Excel 与证据引用，减少 PP-OCRv5 字典加载耗时。

[Phase 198](phase-198.md) · 逐份提交、保留中断回执，授权用户可在处理步骤核对自定义模型。

[Phase 197](phase-197.md) · PDF 文字层截断时改用整页 OCR，表格单元格减少重复读取。

[Phase 196](phase-196.md) · macOS ZIP 解压一次即可运行启动脚本，工作区独立于程序目录。

[Phase 195](phase-195.md) · 预览包附前端许可全文、依赖清单和 SHA256SUMS，发布前继续保留安全审计。

[Phase 194](phase-194.md) · 批量核对保留全失败和全空结果的首读页数，按页定位异常。

[Phase 193](phase-193.md) · 导入队列可直接定位异常行，移出成功项后保留待处理文件。

[Phase 192](phase-192.md) · 普通渲染跳过扫描修复模型的初始化，保留所有显式修复选项。

[Phase 191](phase-191.md) · 补齐源码包的手册资源和模型示例，SDK 支持批量导出并保留已有文件。

[Phase 190](phase-190.md) · 合同大写金额跨行复读，两份疑难样本中一份恢复核对，两份均保留人工复核。

[Phase 189](phase-189.md) · 复核更正或驳回后撤下相关旧计算，权限过滤同时覆盖多层推算值。

[Phase 188](phase-188.md) · 短收据按标题和总计归类，多页独立确认，币种缺少依据时留空。

[Phase 187](phase-187.md) · PDF 预检分块扫描，超页文件提前拒绝，后续 TIFF 和 PNG 继续解析。

[Phase 186](phase-186.md) · 发票明细按分复算，差一分钱和缺金额均触发复核，三份离线合成 PDF 已验证。

[Phase 185](phase-185.md) · 长表按完整表头和数据行分段，修复按列返回时的明细错位。

[Phase 184](phase-184.md) · 多页发票区分购销信息框和明细，核验续页合计、原文与单元格归属。

[Phase 183](phase-183.md) · 文字区域、复选框和表格共用前景图，完整作业 p95 仍未达标。

[Phase 182](phase-182.md) · 费用限额警告保留到数字续行，覆盖搜索与单行选择。

[Phase 181](phase-181.md) · 金额空格和特殊数字交由人工核对，限制模型数值展开。

[Phase 180](phase-180.md) · 启动时校验完整工作台，离线恢复损坏的导入页并完成多格式实测。

[Phase 179](phase-179.md) · Excel 和批量包保留异常页码，导出时避免再次解码超限帧。

[Phase 178](phase-178.md) · 按剩余像素选择 PDF 清晰度，提前跳过超限帧，给出逐页处理提示。

[Phase 177](phase-177.md) · [发布条件与实测范围](release.md)现按追踪表逐项核对。

[Phase 176](phase-176.md) · 双引擎表格复读对照。关闭已观测到负收益的动作，保留初读与人工复核。

[Phase 175](phase-175.md) · 补齐开发原件排除表，复核盲标候选来源。未进行人工评分。

[Phase 174](phase-174.md) · 批量去重保留不同 OCR 设置，同名文件按队列位置区分。

[Phase 173](phase-173.md) · 排除隐藏金额并按页提示。本地验证与部署无需 GitHub Actions。

[Phase 172](phase-172.md) · 补齐 MinerU 进程内存监控依赖，验证 macOS 本地包。服务器测试留待后续。

[Phase 171](phase-171.md) · 防止工作台缺失或过期，独立验证安装包。仍为本地预览版。

[Phase 170](phase-170.md) · 批量选择当前版本、Excel 汇总单元格和跨格原文。仍为本地预览版。

[Phase 169](phase-169.md) · 跨格原文回查及单份 Excel、JSONL 导出。仍为本地预览版。

[Phase 168](phase-168.md) · 多级表头和金额关联，按版本回查原图。仍为本地预览版。

[Phase 167](phase-167.md) · PP-OCRv5 和 MinerU 断点续传、只读校验。仍为本地预览版。

[Phase 166](phase-166.md) · 单命令启动、离线重启和源码包验证。仍为本地预览版。

[Phase 165](phase-165.md) · 跨文件条款问答，逐条查看原图与版本。仍为本地预览版。

[Phase 164](phase-164.md) · 多页 TIFF 按页解码，验证透明图、高位深输入和可搜索 PDF。仍为本地预览版。

[Phase 163](phase-163.md) · 批量筛选单侧读数，按版本定位原图。仍为本地预览版。

[Phase 162](phase-162.md) · XFUND 中文表单逐框对照，修复跨栏重复行。仍为本地预览版。

[Phase 161](phase-161.md) · 批量失败给出逐份恢复提示，修正 Office 取消与覆盖率误判。仍为本地预览版。

[Phase 160](phase-160.md) · 补充协议区分本次签约、原合同及计划日期，保留审核线索。仍为本地预览版。

[Phase 159](phase-159.md) · 审核与 Excel 保留甲方、乙方各自的合同编号原文。仍为本地预览版。

[Phase 158](phase-158.md) · 提供双文件离线首跑报告，修正 PDFium 导入边界。仍为本地预览版。

[Phase 157](phase-157.md) · 分别核对大小写与税额，支持批量筛选同一字段的多项警告。仍为本地预览版。

[Phase 156](phase-156.md) · 批量 Excel 保留待核对金额的两段原文与页码，两份真实合同已验证。仍为本地预览版。

[Phase 155](phase-155.md) · 明确标注合同限额，停止把限额作为约定总价提供草稿。仍为本地预览版。

[Phase 154](phase-154.md) · 拦截截断币种和倍率的金额证据，批次可筛选带金额标记的数字差异。仍为本地预览版。

[Phase 153](phase-153.md) · 跨版本核对按当次任务识别模型系列，同源和来源不明的读数不再重复确认。仍为本机预览版。

[Phase 152](phase-152.md) · 合同离线标注和批次评估可从源码运行。已核对 12 份留出原件，独立人工评分待完成。

[Phase 151](phase-151.md) · 修复可搜索 PDF 重复文字和缺词，安装包回放三份合同共九页。仍为本地预览版。

[Phase 150](phase-150.md) · 修复中文可搜索 PDF 丢字和 MinerU 段落遗漏，导出回执标出搜索层缺口。仍为本地预览版。

[Phase 149](phase-149.md) · 可先试读合成样图，再选择批次模型。三种本机视觉模型均经 Chrome 实测。仍为本地预览版。

[Phase 148](phase-148.md) · 从金额风险列表进入缺失金额复核，分别定位两行原文。大写疑字不换算。仍为本地预览版。

[Phase 147](phase-147.md) · 混合批次可按正文双标签指定已发布或内置模板，在字段页回看命中行。仍为本地预览版。

[Phase 146](phase-146.md) · macOS 工作台可选用本机 LibreOffice 转换 DOCX、XLSX 和 PPTX。按转换 PDF 定位，原件摘要独立保留。仍为本地预览版。

[Phase 145](phase-145.md) · 混合批次在上传前可按文件名预览匹配并分配已发布模板。仍为本地预览版。

[Phase 144](phase-144.md) · 合同含税总额增加大写续行定位。疑字和冲突保留原文，标准金额留空。仍为本地预览版。

[Phase 143](phase-143.md) · 批量上传刷新后可查回执、恢复逐份设置并跳过已收到的文件。仍为本地预览版。

[Phase 142](phase-142.md) · 三套本地视觉 OCR 权重已实测，修复整行与单元格重复进入正文的问题。真实合同双读覆盖两页，准确率尚未人工标注。

[Phase 141](phase-141.md) · 自定义本机 OCR 服务可以参与批量识别、双路核对与换模型复读。预设的真实权重尚未逐一实测。仍为本地预览版。

[Phase 140](phase-140.md) · 批次中可并排核对两个原文区域。已复算 628 处定位和 77 张页面图像的来源，仍为本地预览版。

[Phase 139](phase-139.md) · 批量搜索可见正文，逐条回看原页。11 份合同、81 页的检索记录已核对。仍为本地预览版。

[Phase 138](phase-138.md) · 下载前后检查审核变化，避免使用过时的批次预览。仍为本地预览版。

[Phase 137](phase-137.md) · 下载前核对所选版本，汇总表支持逐页查看首读来源。中英文实测通过，本地预览。

[Phase 136](phase-136.md) · 以物理页总数统计首读覆盖，筛选后可直接查看对应原图。三页混合合同实测通过，本地预览。

[Phase 135](phase-135.md) · 修复可信 PDF 跳过双引擎审计，批次显示实际来源页数。混合批次实测通过，依赖及许可仍阻断发布。

[Phase 134](phase-134.md) · 三份表格可免登录离线核对。安装包实测通过，依赖审计及许可仍阻断发布。本地预览。

[Phase 133](phase-133.md) · 核对相同数字对应的单位、项目和表头。本地预览。

[Phase 132](phase-132.md) · 本地双引擎回归及 GitHub 的 Python、Web、OCR 检查通过。Pillow 依赖审计阻断发布。

[Phase 131](phase-131.md) · 双引擎对照标明统计图缺少正文，支持跳回原图。本地预览。

[Phase 130](phase-130.md) · 统计图按图注定位，保留不确定读数。本地预览。

[Phase 129](phase-129.md) · 复验新用户安装、批量合同和导出，记录依赖审计阻断。本地预览。

[Phase 128](phase-128.md) · 数字对照核实区域位置，筛选符号差异及印章附近的读数。本地预览。

[Phase 127](phase-127.md) · MinerU 印章候选可单独搜索并回查区域。本地预览。

[Phase 126](phase-126.md) · 批次筛出无法比对的表格，按版本定位单元格冲突和印章区域。本地预览。

[Phase 125](phase-125.md) · 批次可重新打开 OCR 对照，按问题筛选文件并回查实际来源版本。本地预览。

[Phase 124](phase-124.md) · PP-OCRv5 局部重读人民币大写，保留原行和重读候选。本地预览。

[Phase 123](phase-123.md) · 两路 OCR 逐笔核对人民币大写和数字，保留原文及冲突。本地预览。

[Phase 122](phase-122.md) · 同值字段逐项核对双引擎引文，切换版本时清除旧对照，盲评校验实际引用。本地预览。

[Phase 121](phase-121.md) · 多 OCR 逐格对照、批次统计与原件定位。相同数字错列也可提示。本地预览。

[Phase 120](phase-120.md) · 两页发票自动选模板与表格续页导航。两路本地 CPU 识别各提取 84 个字段。仍为本地预览。

[Phase 119](phase-119.md) · 修复单元格正文遗漏和发票 8 处数字误报，保留表格冲突证据。仍为本地预览。

[Phase 118](phase-118.md) · 批量 OCR 重读支持刷新后核对并手动继续。仅限同一标签页、工作区和账号。本地预览。

[Phase 117](phase-117.md) · 批量换引擎、串行等待与固定版本核对。两份合成文件 4 项本机任务完成，仍为本地预览。

[Phase 116](phase-116.md) · 按字段进入审核，复查[跨行金额](phase-115.md)和两处原文。已在开发合同副本验证，不自动填值。仍为本机预览。

[Phase 114](phase-114.md) · 多 OCR 数字逐项查证，保留符号、缺失侧与上下文。两份真实合同的 7 页重放完成。仅供本地预览。

[Phase 113](phase-113.md) · 已修复多 OCR 数字定位和登录测试时间偏差。早期整套回归唯一失败已在安全套件中复测通过。最终版本完成针对性补测，仍为本机预览。下方状态按各阶段执行时点记录。

[Phase 112](phase-112.md) · 跨文件字段查证，双引擎同源评测。三份合成原件两路各匹配 40 个标准值。真实合同仅完成开发复测。早期离线回归运行中。更早阶段的未推送记录只描述当时情况，当前已获授权推送到开发分支，未发布公开版本。

[Phase 111](phase-111.md) · [多 OCR 与图文查证](phase-110.md) · [五篇文章与优化清单](ade-articles.md)。本机验证两引擎顺序重读、字段和页面差异、原页定位与缺格保护。Phase 110 含图像区域时交接失败，已替换。本机预览，完整回归和独立标注尚未结束。

[Phase 109](phase-109.md) · [LandingAI 对照审查与修复清单](landingai-code-review.md)。正文、表格选项、中文目录、页段边界及上传提示已修复。真实留出集待独立标注，较早启动的全量离线回归尚未结束，许可归属待核定。仅供本机预览。

[Phase 108](phase-108.md) · 11 份 81 页合同，服务价款视觉复读与复核。两份重传，一份金额核对相符但仍有冲突，另一份数字断行，保持空值。

[Phase 107](phase-107.md) 整页数字比对支持逐处定位，同页多次出现时可切换上下文。独立安装验证通过。

[Phase 106](phase-106.md) 本机引擎内存保护覆盖 API 上传和换引擎重读。五项首读差异按真实环境与历史模拟分组检查。新增 PDF 文字层和单引擎 OCR 逐页比对。仍为本机预览。

[Phase 105](phase-105.md) 本机 MinerU 内存预检与对照测试。[Phase 104](phase-104.md) 变更金额、跨行含税价与实测导出。[Phase 103](phase-103.md) 8 份真实合同共 45 页，重复检测、逐份提交和队列恢复。仍为本地预览。

[Phase 102](phase-102.md) 混合批次逐份复核、Excel 导出和两种引擎的公开空白发票测试。本地预览，保留上一轮 5 项回归失败。

[Phase 101](phase-101.md) MinerU 段落内的合同大小写金额核对。本机安装包，未公开发布。

[Phase 100](phase-100.md) 真实浏览器批量上传、公开合同复测、局部裁剪和金额证据。预览包，未发布。

[Phase 99](phase-99.md) 25 份六种格式的合成文件，支持从源码生成试用包并依次复测两种引擎。

[Phase 98](phase-98.md) macOS 离线回归与覆盖率，后续修复单独记录。

[Phase 97](phase-97.md) 桌面工作台 63 项浏览器回归通过，中英文各 9 页可访问性扫描无报告项。未发布。

[Phase 96](phase-96.md) 手动模板试读与原文定位。Chrome 实测，未发布。

[Phase 95](phase-95.md) 金额候选复核修复。补充样本与旧版 Tesseract 断言分别统计。

[Phase 94](phase-94.md) PP-OCRv5 文号字形复读，新增四类括号对照。

[Phase 93](phase-93.md) 支持带年份的中文采购编号与相邻行金额证据。保留关键字段复核。本地预览，尚未公开发布。

[Phase 92](phase-92.md) 改进竖排标签重读顺序和图像解码检查。19 项复测中 5 项 Tesseract 用例仍失败。

[Phase 91](phase-91.md) 本地离线回归、跨字体金额核对和 PDF 窄数字覆盖修复。

[Phase 90](phase-90.md) 合同页脚、金额归属、信用代码标签重读和分段预览。合成表单与公开合同分开记录。仅本地预览，未对外发布。

[Phase 89](phase-89.md) 3 份新增公开采购合同共 20 页，自动模式 8 项匹配、4 项留空。单列 PDF 文字层与扫描结果。

[Phase 88](phase-88.md) 允许用另一种本地 OCR 引擎重读同一原件，逐字段核对两版。浏览器实测倾斜小票，安装包复验九份文件。仅本地预览。

[Phase 87](phase-87.md) 隔离 PostgreSQL 16 回归 111 项通过，1 项 SQLite 参数跳过。

[Phase 86](phase-86.md) 两份公开采购合同首页的甲乙方和总金额，PP-OCRv5 Mobile 从 4/6 提升到 6/6。金额均待复核，空白票样首页九项仍留空。未发布。

[Phase 85](phase-85.md) 支持在混合批次中先提交可用文件，再替换空文件和格式不符的文件。三张图片和一份文字层 PDF 共 55 项匹配，未重复创建任务。未发布。

[Phase 84](phase-84.md) 本地单引擎可校正旋转和倾斜扫描件。六份合成样本中，PP-OCRv5 Mobile 和 MinerU 4 Basic 均有 93/93 项标准值与原文定位匹配。未发布。

[Phase 83](phase-83.md) 普通表格支持直接导出 Excel。12 格与原件一致。多页 TIFF 的两个合同编号和来源页核对通过。未发布。

[Phase 82](phase-82.md) 同批文件可分别指定本地引擎和 PDF 分辨率。三份浏览器导出 40/40 个字段匹配。四张合成发票在两种本地模型下分别达到 66/66，保留一分钱冲突。修复漏读行后的金额错位。未发布。

[Phase 81](phase-81.md) 六种格式 9 份合成文件共 12 页，另测三份公开 PDF 共 14 页。两份合同按文件分组后，甲乙方及总价 6 项与原件吻合，两页空白票样 18 个字段保持为空。
[Phase 80](phase-80.md) 本机可选 MinerU 4.4.6 Basic。三份合成文档 40 个标准值匹配，已验证定位和 ZIP。未发布。
[Phase 79](phase-79.md) 跨文件核对可跳回原图。八份合成收据原文与位置同时命中 155/159 → 159/159。修复双引擎重复行。
[Phase 78](phase-78.md) macOS CPU 接入 PP-OCRv5 Mobile，批次步骤可按节点查看实际执行。四页合成小字行命中 20/24 → 24/24。已验证混合批次、冲突送审及 ZIP 清单。项目许可待批，未发布。

[Phase 77](phase-77.md) 新增含税金额算式与冲突提示。两份新合同 31 页，8 次区域重读，未确认总价。未更改共享服务。

[Phase 76](phase-76.md) 3 份新合同 43 页。9 次局部重读，有 2 份出现含税条款内大小写相符，1 份仅定位。总价标准值仍为 0。新增首读对照及未税价加总核对。未发布。

[Phase 75](phase-75.md) 支持按文件查看审核队列和定位原图。复用已有 2 份合同的 41 个待核项，核对 21 个非零单元格。未重复识别，未发布。

[Phase 74](phase-74.md) 3 份新合同 42 页，两个批量导出包校验通过。新增项目专用启动器和 MinerU 写入账号检查。共享服务未改动。总价归属仍待核实，未发布。

[Phase 73](phase-73.md) 新增 8 份真实合同共 101 页。GLM 完成 12 次诊断和 6 次主流程局部核对。新增[金额区域审核](../adr/0044-regional-price.md)。总价标准值仍为 0 份，缺少人工真值。MinerU 清理待处理，未发布。

[Phase 72](phase-72.md) 新增 6 份真实合同共 60 页。GLM 核对 3 页，金额仍无标准值。支持先大写后小写的总价核对、同一行切换高亮及整页数字比对。MinerU 清理待处理。未发布。

[Phase 71](phase-71.md) 新增 10 份合同共 87 页，支持按页 GLM 核对与编号、日期局部重读。金额尚无标准值，未做人工评分。MinerU 因临时目录清理失败暂停。仅预览，未发布。

[Phase 70](phase-70.md) 合同编号和签约日期优先展示完整候选。新增[格式异常筛选](evidence/phase-70/web/format.png)及原文复核，保留冲突。仅新增用例和演示发票，真实准确率未复测。未发布。

[Phase 69](phase-69.md) 新增 14 份真实合同 58 页。36 条引文可回查，合同号、总价、日期仍无标准值。增加跨行金额草稿、批量续传与可选混排编号。必需独立证据不足转复核。未发布。

[Phase 68](phase-68.md) 逐行核对可搜索多路原文并放大候选原框。跨区域读数单独标识。两份真实合同共 18 页完成预览包浏览器复测，未发布。

[Phase 67](phase-67.md) 增加批量来源核对、原图缩放与 PDF 核对模式。真实合同 14 页因隐藏文字跳过纠偏的数量从 14 降至 0，未触发变换。未测得准确率增益，未发布。

[Phase 66](phase-66.md) 修复审核空值、增加日期精度校验和冲突候选导航。4 份合同、12 处签署区域共 72 次局部重读，仍未找到可验证的完整日期。SQLite 与隔离 PostgreSQL 合计 22 项审核测试通过，未发布。

[Phase 65](phase-65.md) 增加跨文件字段筛选和金额相邻行核对。4 份真实合同通过 DeepSeek 文本接口核对两轮，总额候选由 0 份增至 2 份，签约日期均为空。无人工真值，未自动采纳，未发布。

[Phase 64](phase-64.md) 实测 4 份扫描合同，对照 250 和 320 DPI。补录支持核对同页相邻行，离线评测可单列人工标注得分。金额和签约日期仍无可确认的标准值。未发布。

[Phase 63](phase-63.md) 增加[缺失字段候选页](evidence/phase-63/web/clues-zh.png)，修复局部重识别后重复抽取被拒绝的问题，增加阶段续约。离线分轮完成 4 份合同共 48 页，金额和签订日期均无标准值。缺少人工真值，尚未发布。

[Phase 62](phase-62.md) 增加中文签订日期、元整与含税价款的[引文边界检查](../adr/0034-contract-literals.md)。3 张合成图共 6 项回归命中，所有金额仍需复核。未验证真实业务准确率，未发布。

[Phase 61](phase-61.md) 新增[按纸面方向去模糊](evidence/phase-61/web/aligned-zh.png)及[名称差异复核](evidence/phase-61/web/word-zh.png)。8 张合成图的正确且可定位字段从 0/46 增至 38/46，两个空栏仍为空。仅限特定退化顺序。未发布。

[Phase 60](phase-60.md) 支持[核对 OCR 图像输入](evidence/phase-60/web/verified-zh.png)，可在[局部重读记录](evidence/phase-60/web/party-zh.png)对照页内区域及实际图像。修复裁片引用、不同布局的隔离回放和小字放大映射。离线验证，未发布。

[Phase 59](phase-59.md) 支持从[低分名称定位原图词框](evidence/phase-59/web/word-zh.png)，合同总金额增加前缀重读。新 8 份合成合同，45/48 个字段正确且可定位，24 个名称中错读 3 个，提示 2 个，另有 1 个读对仍提示。仅限本地 CPU 预览。

[Phase 58](phase-58.md) 增加[半覆盖红章处理及主体行重读](../adr/0030-line-repairs.md)。[留出组](evidence/phase-58/web/study-zh.png) 6 份合成合同共 12 张图，有值字段正确且可定位从 43/68 提至 66/68。4 个空栏均保留。1 处名称读错未提示，1 处金额无法解析。仍为本地 CPU 预览。

[Phase 57](phase-57.md) 增加[章下对比度恢复](../adr/0029-seal-contrast.md)、[文字行核对](evidence/phase-57/web/name-zh.png)和 v3 重新解析。[留出组](evidence/phase-57/web/study-zh.png) 12 张图中，正确且可定位字段由 65 项增至 70 项，共 72 项。仍有 1 处金额漏读和 1 处乙方漏读。仅限合成数据、CPU E09，未取得生产放行证据。

[Phase 56](phase-56.md) 增加[多步扫描修复](../adr/0028-combined-scan.md)和[原图定位](evidence/phase-56/web/combined-zh.png)，合同名称进入复核。另批 2 份合成合同共 16 张图，新旧版本命中 88/96 与 15/96。新版仍有 6 项漏读和 2 项错读，38 条名称提示覆盖两处错读。保持可选实验。

[Phase 55](phase-55.md) 新增[合同角色归属检查](../adr/0027-contract-names.md)与[签字冲突定位](evidence/phase-55/web/sources-zh.png)。8 份合成合同的有值字段命中由 30/39 提至 39/39，9 处空栏不再误填。另 3 份合成合同的 12 张对照图在修复关闭和开启时分别命中 39/60 和 60/60。真实风险和发布门禁待验证。

[Phase 54](phase-54.md) CPU 新增可选的[扫描修复](../adr/0026-scan-recovery.md)。[另批验证](evidence/phase-54/web/study-zh.png) 15 张合成图的 30 个目标字段从 12 个增至 30 个正确且可定位。旧组 9 个空值全部找回，另 3 个遮挡金额保留空值。仅固定版式，默认关闭。未发布。

[Phase 53](phase-53.md) 新增 300 DPI 合同与 12 种图像变化的[逐项对照](evidence/phase-53/web/motion-zh.png)。原图与变化图共 39 张。9 项空值集中在运动模糊、印章与倾斜。3 项遮挡金额另计，均留空。[安装包](evidence/phase-53/package.json)可复现同组输入。仅 CPU 合成开发样本，未发布。

[Phase 52](phase-52.md) 支持[批次审核](evidence/phase-52/web/batch-zh.png)与[漏识别定位](evidence/phase-52/web/gaps-zh.png)。三份 CPU 合成合同含两项金额异常，其中[一项更正](evidence/phase-52/web/amount-zh.png)验证至二审后 JSON 交付。原值保留，未新增在线调用。[离线预览包](evidence/phase-52/package.json)安装验证通过，未发布。

[Phase 51](phase-51.md) CPU 批量导入和已有文件可选小角度纠偏，支持[纠偏前后联动](evidence/phase-51/web/linked-zh.png)和[按格式查看结果](evidence/phase-51/web/study-zh.png)。12 页合成扫描件有原文定位的正确字段从 12/30 增至 29/30。同源正向页维持 29/30，未误转。余下金额仅提供复核建议。[离线包](evidence/phase-51/package.json)通过安装和复现，未发布。

[Phase 50](phase-50.md) CPU 工作台支持[按页选语言和更正](evidence/phase-50/web/language-zh.png)。[中英文合成收据](evidence/phase-50/web/study-zh.png)每批 12 份，同源可定位字段从 71/82 增至 82/82，2 份金额冲突均拦截。双引擎交叉核对在可信文字 PDF 上也执行两路视觉读取。该路径本轮仅模拟，无新增在线调用，未发布。

[Phase 49](phase-49.md) 已接入 MinerU 和 GLM-OCR 对获准单页合成样本的交叉核对。36 张[同图对照](evidence/phase-49/web/engines-zh.png)中两路各读对 108/108 个目标字段。修复图片包装后 7 次完整上传均有双路证据，4 份金额冲突均拦截。[CPU 重读建议](evidence/phase-49/web/written-zh.png)独立计数。A1 已关闭，PaddleOCR-VL 仍未验证，未发布。

[Phase 48](phase-48.md) 对部分未读页按引擎重试，批次入口可查看[派发记录与定位](evidence/phase-48/web/retry-zh.png)。[配对实验](evidence/phase-48/web/retry-study-zh.png)在 8 份合成合同上注入故障，本地 CPU 识别收到结果的页数从 10/16 增至 14/16，调用尝试从 16 增至 21。未新增在线调用，未发布。

[Phase 47](phase-47.md) [DeepSeek 历史实测](evidence/phase-47/web/deepseek-zh.png)支持分批查看规则、模型单独和混合抽取。模型单独组的 120/120 来自 20 份合成合同文本，未测真实扫描泛化。本次离线检查覆盖失败分母、来源归属与安装包，未新增在线调用。

[Phase 46](phase-46.md) 支持[批量方向校正](evidence/phase-46/web/orientation-zh.png)、[发票号码重读](evidence/phase-46/web/invoice-zh.png)和[逐页配对评测](evidence/phase-46/web/study-zh.png)。新种子 9 页全部转正，目标字段 21/21，对应 9 页正向原件误转 0 页。仅 CPU E09 合成样本，默认关闭。旧版式不同种子不代表真实文档泛化。

[Phase 45](phase-45.md) 支持[按页确认方向](evidence/phase-45/web/preview-zh.png)、整份重跑与[发票总额重读核对](evidence/phase-45/web/summary-zh.png)。模拟人工确认后，合成开发组目标字段 20/21，另有正确审核建议 1 条。新种子复测为 21/21。两组沿用相同生成器。未验证自动判向或真实文档准确率。未新增在线调用，预览包未发布。

[Phase 44](phase-44.md) ADE [步骤输入与调用](evidence/phase-44/web/stage-inputs-zh.png)支持按尝试查看输入、四轴预算、检查点和恢复情况。调用账本修复同次重复发送、取消后发送及迟到写入。主回归 237 项、后续 73 项及 97 项存在重叠，隔离 PostgreSQL 48 项通过。前端单元 18 项、模拟浏览器 33 项、隔离 CPU 浏览器复测 12 项通过。[安装包](evidence/phase-44/package.json)合成四页样本首次解析记录 10 次 OCR，分段新增 0 次。没有新外发或发布。 G22 and G23 remain open. No new live calls.

[Phase 43](phase-43.md) 已增加[金额前缀重读与审核](evidence/phase-43/web/prefix.png)，分段后仍能在审核项内核对原始页。[合成开发评测](evidence/phase-43/web/mixed-dpi.png)的 250 DPI 纯视觉结果维持 29/30，唯一缺失项在另测时获得正确建议，自动放行 0 笔。后端合并运行中断后分组复测 658 + 92 项通过，隔离 PostgreSQL 6 项、前端单元 18 项、CPU 浏览器 12 项通过，调整文案后另测 CPU 2 项和评测页 7 项通过。[预览包安装复测](evidence/phase-43/package.json)通过。没有新增真实调用、独立精度结论或发布。 Scoped review suggestions are excluded from automatic field scores.

[Phase 42](phase-42.md) 分段版本已接入原上传队列、[步骤对照](evidence/phase-42/web/batch.png)和[版本对比](evidence/phase-42/web/versions.png)。批量下载可检查新版本并导出分段单据和行项目。后端 747 项及有重叠的后续 93 项、隔离 PostgreSQL 6 项、前端单元 18 项、浏览器 CPU 11 项和模拟 46 项通过。[安装包复测](evidence/phase-42/package.json)核对两张合成收据的 10 个主字段和 6 行共 24 个明细单元格。未新增真实外发、内部样本或独立精度评估，未发布。 Generated receipt checks passed on the installed wheel. No new live calls or release.

[Phase 41](phase-41.md) 多单据 PDF 支持在原文旁确认分段、复用识别内容和生成独立字段。12 页合成开发样本的 30 个目标字段中，文字层自动模式命中 30 个，纯视觉 E09 简体 200 DPI 命中 24 个、250 DPI 命中 29 个，未发现跨单据引用。后端 739 项和后续 110 项有重叠。隔离 PostgreSQL 5 项、前端单元 18 项、浏览器 CPU 10 项和模拟浏览器 35 项通过。[预览包](evidence/phase-41/package.json)及[安装后分段复测](evidence/phase-41/split-wheel.json)通过。[DeepSeek 历史实测](evidence/phase-41/web/deepseek.png)与[分辨率对照](evidence/phase-41/web/mixed-dpi.png)已接入，复跑评测页 7 项通过。未新增 DeepSeek 调用，未发布。 Multiple records can share pinned page evidence. No new live calls or release.

[Phase 40](phase-40.md) 批量自动分类与单页预览已接通。10 份合成开发文档的 21 项目标中，可信文字层自动模式命中 21 项，250 DPI 纯视觉简体 19 项、中英 17 项。后端回归 734 项，后续针对性复测 137 项，范围有重叠。隔离 PostgreSQL 4 项、浏览器 CPU 9 项、模拟浏览器 35 项、前端单元 18 项通过。[预览包验证](evidence/phase-40/package.json)通过。DeepSeek 上一短窗已用完，本阶段只验证受限流程与模拟响应。未发布。 Mixed batches and pinned single-page previews passed local checks. No new live calls or release.

[Phase 39](phase-39.md) 新增设备采购收据模板与本地 JSONL 检索。8 份配对开发样本的视觉读数为 200 DPI 27/31、250 DPI 31/31，完整明细均为 26/26。两个故意错误总计均留置。同一模板族的结果不足以推广。后端回归 694 项、前端单元 18 项、CPU 浏览器 7 项、模拟浏览器 35 项通过。[预览包](evidence/phase-39/package.json)及[安装后收据检索](evidence/phase-39/receipt-wheel.json)通过。未发布。

[Phase 38](phase-38.md) 已接入逐页属性分析、能力选路、表格对齐、原 PDF 局部高清重读和带复核标记的 JSONL。工作台可载入 5 份合成 PDF。E01 两轮单页推理结束，E02、E03、E04 未验证。未重启任何服务。修复表格去线误伤，独立的 12 张开发发票正确单元格 289/342 → 318/342。主回归 1550 项通过，后续 107 项针对性回归通过。[预览包](evidence/phase-38/package.json)通过隔离安装与 CPU 批量检查。未发布。

[Phase 37](phase-37.md) 合同金额大小写分别绑定原文证据，冲突或无法读出时保留原文并暂停规范值输出。20 组合成金额中大写可读 6 组，仍需改进。

[Phase 36](phase-36.md) 上传批次可横向对比九个 ADE 步骤的状态、执行时间与重试，点选节点可定位到具体尝试。审核进度独立显示。合成 CPU 和模拟浏览器已验证，未发布。

[Phase 35](phase-35.md) 批次下载可附加中英文 Excel 汇总表，覆盖待审核项、字段、原图引用和版本。已验证疑似金额漏位在独立复核前留空，复核后保留原始读数。

[Phase 34](phase-34.md) 金额漏位支持按批次筛选、双人复核和切换下一份。隔离 PostgreSQL 16.2 回归分组执行，90 项通过，已清理临时测试库。未发布。

[Phase 33](phase-33.md) 修复智能体对可定位的疑似金额漏位执行一次有预算的本地重读。42 份合成合同中 34 个金额规范化匹配，8 个保留空值并给出正确复核建议。审核建议未计入自动得分。混合批次与重新登录已验证。

[Phase 32](phase-32.md) 工作台支持原图放大核对。识别、提取、校验和提交传递金额漏位风险，复提和 Excel 均保留空值。四批合成扫描件 CER 从 5.48% 降至 4.58%，关键字段得分持平。

[Phase 31](phase-31.md) 新上传文档持久保存批次归属。支持重新登录后恢复批次、查看历史、切换文件和按最新任务导出。迁移 0019 未应用于线上环境。

[Phase 30](phase-30.md) 批次可选择异常文件重跑，保留旧任务并按次记录。离线安装包验证了取消后恢复、重复回执和合并导出。生产门槛未变。

[Phase 29](phase-29.md) 表格重读限制合并区域，工作台显示输入与目标。三组合成批次字符错误率 8.34% → 5.59%，关键字段规范化匹配保持 55/56。

[Phase 28](phase-28.md) 缺失关键字段可按原文行和未识别区域补录。双人核对值与依据，无法确认时保留缺失。已复现遮挡边缘的数字误读，未启用自动补值。

[Phase 27](phase-27.md) 批次内可按文件选择文字层策略。多智能体交接覆盖同页多个分歧，审核回执绑定各来源读法。离线 CPU 样例验证了不完整取证被拒绝。

[Phase 26](phase-26.md) 工作台展示 ADE 角色、工具授权、逐页合流和分歧。可信文字层平票优先策略在 18 份合成混合 PDF 上完成配对验证。扫描件批次仍有一个遮挡金额缺失。

[Phase 25](phase-25.md) 双人审核生效后，原始值和更正值分别保留来源位置，导出支持追溯。

审核面板可逐项核对正文和附件中的冲突金额，按页定位候选，并填入更正草稿。[Phase 24](phase-24.md)

采购合同已增加预付款、其他款项和交付日期的归属检查，字段列表可直接查看来源页。四份多页合成合同的八项值及页码检查通过。[Phase 23](phase-23.md)

原图点击按引用区域反查字段，评测页显示定位交并比。本机授权合同覆盖、合成样例 DeepSeek 对照和验证范围见 [Phase 22](phase-22.md)。

任务中心可筛出当前版本待审核文件。字段工作台可定位缺失关键字段，并兼容通过 API 直接指定字段的历史结果。[Phase 21](phase-21.md)

混合批次支持逐文件选择 OCR 语言，已验证重试、运行记录和离线 CPU 结果。[Phase 20](phase-20.md)

批量导入和历史任务列表可按文件查看处理阶段，点击进度可进入对应时间线。离线 CPU 批次复核覆盖 11 份文件、13 页和 108 个导出字段。[Phase 19](phase-19.md)

工作台支持核对运行证据，采购合同扫描件通过本地 CPU 识别和隔离重放。[Phase 18](phase-18.md)

批量导入队列支持按结果版本打包下载。固定合成批次的 11 份文件、108 个导出字段已逐项核对；混排合同空格修正后的整页字符错误率由 10.52% 降至 8.66%。[Phase 17](phase-17.md)

可在原图核对局部重读的动作、证据变化和剩余预算；整行替换会核对已有数字。[Phase 16](phase-16.md)

任务搜索覆盖当前工作区历史文件，重新解析保留已有模板快照和运行选项。11 份合成文件已验证新版本及字段证据。[Phase 15](phase-15.md)

逐页过程可从覆盖缺口定位原图，修复了高分辨率坐标重复放大。[Phase 14](phase-14.md)

混合批次已按实际引擎选择 OCR 语言，评测擂台可定位错漏字段与证据页。相同 11 份合成文件上，关键字段规范化匹配由双语条件的 17/24 提升至自动条件的 23/24。[Phase 13](phase-13.md)

批量队列可直接定位到每份文件的待审核项。最新逐字段证据验证和评测口径见 [Phase 12](phase-12.md)。

混合文件预览支持混合文件批量提交、逐文件模板和状态回查。11 份冻结合成文件通过批量路径验证。[Phase 11 批量解析](phase-11.md)

表格投影、导出与重读验证见 [Phase 10](phase-10.md)。

上一阶段支持在全局审核队列核对原图、追溯人工更正并导出。金额符号已增加校验。冻结留出集的关键字段规范化匹配为 23/24，严格匹配为 15/24。[Phase 9 审核与评测](phase-9.md)

OCR 评测与首次启动见 [Phase 8 金额、证据与审核](phase-8.md)。

上阶段进度见 [Phase 7 工作台、OCR 与本地预览包](phase-7.md)。已跑通用户导入、处理步骤、证据核对、审核与多格式导出，并在冻结合成样本上完成语言配置对照。发布许可和生产准确率验收仍在进行。下文按时间保留历史记录。

2026-12-10 · 服务器 Cursor 施工交接 / Cursor handoff for server development

本目录为设计与施工交接包。此处核对到现有 Git 基线 `bfb9184`，修改前工作区干净；未发现产品源码。服务器环境、真实 OCR 合同、模型资源及生产效果均待获准验证。/ The local checkout has an existing Git baseline and a clean pre-edit worktree. Application source is pending. Server capabilities and production quality await authorized verification.

| Evidence item / 证据项 | Status / 当前状态 |
|---|---|
| 产品规格与工程范围 / Product and scope | [中文 PRD](../../PRD.md) · [English PRD](../../PRD.en.md) · [ADR](../adr/0001-ade-design-decisions.md) |
| 追踪基线 / Tracking baseline | [Requirements](../../REQUIREMENTS.csv) · [Traceability](../requirements-traceability.csv). 所有实施项 PLANNED / All implementation rows PLANNED |
| OCR 目录与公开调研 / Local OCR notes and public research | [来源账本 / Reference ledger](../design/research-and-open-source.md). 微信正文不可读取 / The 14 WeChat articles were inaccessible |
| 真实引擎合同、GPU 实测、生产影响 / Live OCR contracts, GPU and production impact | BLOCKED pending explicit, isolated approval. 服务现状为用户报告 / Deployment inventory is operator-reported |
| 产品测试、准确率、校准、SLO / Product tests, accuracy, calibration and SLOs | NOT_RUN. 未实现，无可执行应用或真实评测 / Application code and benchmark runs are pending |
| G1–G23 / Release gates | NOT_RUN. G5/G14 的未授权真实现网部分，以及 G18 的未授权真实样本部分为 BLOCKED。 自动接受关闭是验收要求 / Disable auto-acceptance pending evidence |
| DeepSeek 账号、凭证和图片验证 / DeepSeek account and image verification | 官方文档已核对。真实 Key 未读取或使用，账号与实时合约未验证 / Public docs checked; key not used and account UNVERIFIED |
| 发布、部署、现网改动 / Publish, deploy or production changes | No execution / 未执行 |
| 本轮设计输入 / Design inputs | [LandingAI 资源与方法论采用](../design/landingai-resource-adoption.md) · [运行时](../design/agent-runtime.md) · [记忆和技能](../design/agent-memory-and-skills.md) |

## 规格校验 / Specification checks

上一次规格交接运行 `python3 /private/tmp/omniocr-ade-check-docs.py`，退出码 0。对照变更前临时快照，保留 141 个历史 ID，`ocr/` 12 个文件逐字节一致，根矩阵与追踪副本一致。检查 174 个唯一 ID、32 个 CV 场景、14 项发布门槛、本地 Markdown 链接、JSON 示例及统计示例计算。临时快照和校验脚本只用于本次交接检查。
The local documentation check exited 0. It verified historical IDs, unchanged source file bytes, the traceability copy, references, JSON examples and the zero-error risk example. No implementation status was promoted.

### 本轮 FR-27–32 / Current FR-27–32 revision

`python3 /private/tmp/omniocr-runtime-check.py` 首次退出 1，发现官方资源专项缺父编号 FR-32 的正文引用。修正后同命令退出 0。检测了 18 个 Markdown、100 个本地链接、3 个 JSON 示例及三份规范的 G15–G17 引用。变更前的 174 条记录逐条保持一致，新加 38 条 PLANNED，共 212 条。OCR 与方法论目录共 2,578 个文件哈希一致。校验脚本及快照存放于本次会话的临时目录。
The first documentation check found a missing parent requirement reference. The repeated check exited 0 after correction. All 38 additions are PLANNED. This evidence applies to specification integrity; runtime, authorization, OCR accuracy and benchmark checks remain unexecuted.

### OCR 资料复查 / OCR source coverage recheck

以用户确认补齐后的 12 个 OCR 文件为准。11 个有正文，其中 1/5、2/6 两组逐字节相同，另外 `plan.md` 含 14 条外链。已逐份映射至现有需求并补齐验证专项，源文件未改写。14 条微信链接仍未获取正文或可核对的摘要，记 UNVERIFIED。212 条追踪记录及实施状态无变化。/ Verified the 12-file inventory, mapped the nine distinct substantive notes and the external link list, and refined acceptance without promoting implementation status. [逐项映射 / Note coverage](../design/research-and-open-source.md#ocr-资料追踪--ocr-source-coverage)

规格检查 `python3 /private/tmp/omniocr-ocr-final-check.py` 退出 0，核对 12 份 OCR 来源的引用与哈希、现有 212 项需求、19 份项目 Markdown、121 个本地链接和 3 个 JSON 示例。应用与真实 OCR 未执行。/ The documentation check passed for the current source inventory and unchanged implementation matrix. No runtime validation was performed.

### DeepSeek、前端和系统复审 / DeepSeek, UI, and system handoff

本次新增 FR-33–35、G18–G20 的 22 条 PLANNED，合计 234 条。先前 212 条逐条保持。

`python3 /private/tmp/omniocr-handoff-check.py` 初次检查发现专项缺独立父需求编号，修正后复跑退出 0。检查了历史来源哈希、19 项新增功能/子项与 3 项发布门槛的对应、Markdown 本地链接、JSON 合同例子、设计令牌对比度。截图、浏览器可访问、在线 DeepSeek 合同、OCR 识别效果和现网影响需在相应环境执行。 / Documentation integrity and selected color pairs passed. Runtime, screenshots, account capabilities and production impact remain unverified.

### OpenCV 与文档分型提准 / OpenCV and document profile review

新增 CV33–42、FR-36 和 G21，保留 234 条历史记录，新增 18 条 PLANNED，总计 252 条。新增和遗留 CV 共 42 类，每项有明确优先级。分型提准专项管理 14 种文档族或输入特征，其中允许同一页命中多个风险标签。实际收益按冻结样本、配对实验和获准范围验证。

`python3 /private/tmp/omniocr-accuracy-check.py` 的最终结果退出 0，检查规格交叉引用、42 类 CV 优先级、14 组路线和 2,579 个 OCR 及方法论源文件哈希。没有运行 OpenCV/OCR 识别，没有标记任何准确率、真实接入或 G21 为通过。/ The design check passed. G21, actual recognition, protected-slice statistics and production effects remain unverified.

### 智能体上下文与多代理编排 / Agent context and orchestration

新增 FR-37/38 和 G22–G23，共 17 条 PLANNED，累计 269 条。维持 252 条原有记录和 OCR/方法论源文件。规范 [上下文工程](../design/agent-context-management.md) 和 [编排、合流与恢复](../design/agent-orchestration-design.md) 均已接入中英文 PRD、施工计划和发布审计。

`python3 /private/tmp/omniocr-context-check.py` 最终退出 0。保留 2,579 个 OCR/方法论来源哈希一致，检查了 26 个项目 Markdown、195 个本地链接、6 个 JSON 示例、需求父子映射和新增门槛。未运行产品系统、实际模型、撤销或崩溃注入，G22/G23 仍待实现与验证。/ Document integrity verified. Runtime contexts, dispatch, and fault recovery remain untested.

## 接续点 / Resume

在服务器的已批准目录核对当前树及 Git 状态。按 [Cursor 服务器施工交接](../../CURSOR_BUILD.md) 生成并保存计划，记下实际计划路径，然后按 [施工计划](../implementation-plan.md) 开展 Phase 0/1。先跑本地合成样本的上传→解析→证据→导出链。记录 scope、命令、实际退出码和资源；保持真实能力 UNVERIFIED，直到逐项有证据。后续每阶段按 [审计模板](../../AUDIT_TEMPLATE.md) 新增 `phase-N.md` 和 JSON，并继续维护此文件。/ Inspect the approved server checkout, record the saved plan path and implement the local synthetic vertical slice. Record scope, commands and exits. No product or live engine tests were executed for this handoff.

## 施工记录 / Implementation log (2026-12-10, Cursor agent)

- 基线更正 / Baseline correction：上文记载 `bfb9184`；本服务器实际 `git rev-parse --short HEAD` 为 `6917f0c`（单一提交 `first commit`），施工前工作区干净。原文保留。
- 施工计划路径 / Saved plan：`$HOME/.cursor/plans/omniocr-hub_v4_施工_0efa1a48.plan.md`（不修改）。
- 授权范围 / Scope：见 [scope-ledger.md](scope-ledger.md)。
- 阶段证据 / Phase evidence：`docs/audit/phase-N.md` 与 `phase-N.json`，切片账本 `docs/requirements-slices.csv`，校验 `uv run python tools/check_traceability.py`。

### Phase 1 完成 / Phase 1 closed (2026-12-10)

- 提交：`e4ec07a`、`3316e16`、`992f256`、`f4afb62`、`954c655` 及本审计提交（仅本地，未推送）。
- `make check`（含项目 PG 参数）exit 0：254 passed / 2 skipped（SQLite 侧的 PG-only 用例）；`tools/phase1_evidence.sh` 35 组全部 exit 0。详见 [phase-1.md](phase-1.md)、[phase-1.json](phase-1.json)、`evidence/phase-1/`。
- VERIFIED：FR-21.1、FR-22.1、FR-22.2、FR-27.1、FR-27.3、FR-28.2、FR-29.1、FR-33.1（offline）、FR-33.2（offline）、FR-35.1、FR-35.2、FR-37.1；FR-28.1 仅 IMPLEMENTED（ToolResult 引用字段随 FR-28.3）；FR-08 保持 PLANNED、切片 VERIFIED。切片账本 27 行。
- offline_real：Tesseract 4.1.1 在合成 dev 种子 1000–1002 上 strict CER 0.160/0.145/0.079（dev 选择 psm=4，非 test 结论）。authorized_live：NOT_RUN。
- 运行前提：`ops/pg/pg_ctl.sh start` 启动项目 PG；`export OMNIOCR_PG_DSN="postgresql+psycopg://omniocr_owner@/omniocr?host=$PWD/var/pg/sock"` 后 PG 参数用例才会运行。

## 接续点 / Resume (after Phase 1)

从 Phase 2 开始：FR-02 全量（格式、分类、渲染几何、可搜索 PDF）、FR-03 与 CV01–42 非实验项（四类 fixture + 回映 + `docs/algorithms/cv-register.md`）、FR-14（原子粒度与证据完整性）、FR-24.1、FR-36.1、FR-32.1。A1–A8 未批准时相关真实部分标 BLOCKED，离线工作继续。

### Phase 2 完成 / Phase 2 closed (2026-12-10)

- 提交：Phase 2 本地提交（基线 `9ae5b43`，未推送）。
- `make check`（含项目 PG 参数）exit 0：726 passed / 2 skipped；`tools/phase2_evidence.sh` 60 组全部 exit 0。详见 [phase-2.md](phase-2.md)、[phase-2.json](phase-2.json)、`evidence/phase-2/`。
- VERIFIED：FR-02.1、FR-02.3、FR-14.1、FR-14.2、FR-14.5、FR-32.1、FR-36.1，以及 13 个 decode/guard/diagnostic CV 项；切片 `FR-14.6#S-P2`。
- IMPLEMENTED（有测试、未全量接入主流程或缺子能力）：FR-02.2（原生文本层未进流水线）、FR-02.4（背压/并发随 FR-38）、FR-02.5（字体嵌入未做）、FR-03 与 27 个增强 CV（默认停用，消融 NOT_RUN）、FR-14.3/14.4/14.6/14.7/14.8、FR-24.1（候选门控随 P3）。CV13/CV32 为 P2 实验项保持 PLANNED。
- 只有 mock 范围；offline_real/authorized_live：NOT_RUN。开放项 P2-F7–F10 移交 Phase 3。

## 接续点 / Resume (after Phase 2)

从 Phase 3 开始：引擎/路由/融合/校准/修复，以及 FR-27/28/31/33.4-5/35.3/36.2-4/37/38 编排恢复；同时接入原生文本层候选与去重（P2-F7）、纯文本对齐与视觉元素生产者（P2-F8）、有界调度/背压（P2-F9）、CV 增强 dev 消融（P2-F10）。

### Phase 3 完成 / Phase 3 closed (2026-12-11)

- 提交：`88bd012`、`59338c0`、`9b5272f`、`bc223f4`、`91fd2ff`、`7c1644b`、`b8a87fb`、`8ea5453`、`061d8da` 及本审计提交（仅本地，未推送）。
- `make check`（含项目 PG 参数）exit 0：1001 passed / 3 skipped；`tools/phase3_evidence.sh` 33 组全部 exit 0。详见 [phase-3.md](phase-3.md)、[phase-3.json](phase-3.json)、`evidence/phase-3/`。
- VERIFIED：FR-01.1–01.3、FR-04、FR-05、FR-06、FR-07、FR-15.2–15.6、FR-21.2、FR-21.3、FR-22.3、FR-24.2、FR-25.2、FR-27.2、FR-27.4、FR-28.3、FR-31.1、FR-31.2、FR-35.3、FR-36.2、FR-36.3、FR-38.1、FR-38.3、FR-38.4、FR-38.6；切片 `FR-21.2#A-P3`、`FR-21.3#A-P3`。
- IMPLEMENTED：FR-01.4（P2 仅配置）、FR-15.1（检测评测 NOT_RUN）、FR-24.3（部署校准待 A2）、FR-27.5（波次未并发派发）、FR-33.4/33.5（合同 UNVERIFIED，A4 NOT_RUN）、FR-36.4、FR-37.2/37.4/37.5、FR-38.2（库级）。P2-F9 已关闭；开放 P3-F6/F7、P2-F7/F8/F10、P1-F13/F14。
- 只有 mock 范围；offline_real/authorized_live：NOT_RUN。DeepSeek 未外发，Key 未读取。

## 接续点 / Resume (after Phase 3)

从 Phase 4 开始：Schema/抽取/关系图、技能合同、长表、Schema 漂移、DeepSeek chat fixture、按需取证（FR-37.3）、人工交接与局部失效（FR-38.5）；同时把上下文装配/继任计划接入 runner（P3-F7）、原生文本层候选（P2-F7）、纯文本对齐与视觉元素生产者（P2-F8）、ToolResult 建模（P1-F13）。PG 运行：`ops/pg/pg_ctl.sh start` 后设置 `OMNIOCR_PG_DSN`。

### Phase 4 完成 / Phase 4 closed (2026-12-11)

- 提交：`df79a3f`、`a1fcb9d`、`14d40f4`、`fec1088`、`aba1062`、`bc57d63` 及本审计提交（仅本地，未推送）。
- `make check`（含项目 PG 参数）exit 0：1170 passed / 3 skipped；`tools/phase4_evidence.sh` 27 组全部 exit 0。详见 [phase-4.md](phase-4.md)、[phase-4.json](phase-4.json)、`evidence/phase-4/`。
- VERIFIED：FR-16.1/16.2/16.3/16.5/16.6、FR-17.2–17.8、FR-18.1–18.7、FR-30.1/30.2、FR-32.2/32.3、FR-37.3、FR-38.5。IMPLEMENTED：FR-17.1（视觉路线 NOT_RUN）、FR-18.8（UI 在 Phase 5）、FR-33.3（图像 ROI 未实现）、父项 FR-16/17/18。FR-16.4 保持 PLANNED（Phase 5）。
- 范围：mock（全部测试）；offline_real（E01 Tesseract 合成发票、A2 内部文档行为计数）；authorized_live（A4 DeepSeek chat 合成合同 120/120，累计 185 次、≤¥2.19）。内部文档未外发、未修改。
- 修复 High：P4-F1（地址块归属）、P4-F7（购销方同名 "名称"，A2 内部发票发现）。开放：P4-F5（E09 表格行跨格）、P4-F6（金额杂字符）、P4-F8（竖排区段提示未识别），以及 P3-F6/F7、P2-F7/F8/F10、P1-F13/F14。

## 接续点 / Resume (after Phase 4)

从 Phase 5 开始：API 操作端点与 SDK/CLI（FR-09/11/28.4/32.4–32.5）、双语工作台含 Schema Studio 与 Graph Inspector（FR-10/16.4/18.8/23/34）、企业治理（FR-22.4–22.6）、数据工厂与评测统计（FR-12/19/20/24.4/36.5）、记忆与技能治理（FR-29.2–29.5、FR-30.3–30.5）、分类/拆分（FR-21.4）、编排评测（FR-31.3/37.6/38.7）、DeepSeek 离线套件（FR-33.6）、Playwright E2E；同时关闭 P4-F5/F6/F8 与遗留 P3-F6/F7、P2-F7/F8/F10、P1-F13/F14。A2/A4 窗口至 2026-12-25；内部评测：`uv run python tools/internal_eval.py`（只输出计数）。

### Phase 5 完成 / Phase 5 closed (2026-12-11)

- 提交：`17eeb7d` … `4608dc5`（两个窗口并行，仅本地提交）、修复 `5729003` 及本审计提交（未推送、未部署）。
- `make check`（含项目 PG 参数）exit 0：1338 passed / 3 skipped；`make web-check` exit 0（vitest 7、build、Playwright 8）；`tools/phase5_evidence.sh` 68 组全部 exit 0。详见 [phase-5.md](phase-5.md)、[phase-5.json](phase-5.json)、`evidence/phase-5/`。
- VERIFIED：FR-09/09.1–09.8、FR-11、FR-19.1/19.2/19.4/19.5/19.7、FR-20.1/20.7/20.9、FR-21.4、FR-22.4–22.6、FR-23/23.1–23.4、FR-24.4、FR-28.4、FR-29.2–29.5、FR-30.3/30.4、FR-32.4/32.5、FR-33.6、FR-34.1–34.4、FR-36.5、FR-37.6；前序遗留 FR-02.2、FR-14.7、FR-27.5、FR-28.1、NFR-06。
- IMPLEMENTED（写明阻断）：FR-19.3/19.6、FR-20.2–20.6/20.8、FR-30.5、FR-31.3、FR-32.6、FR-38.7、FR-37.2/37.5、FR-03、FR-16.4、FR-18.8，及父项 FR-10/12/16/18/19/20/30/32/34。矩阵 VERIFIED 135 / IMPLEMENTED 78 / PLANNED 56。
- 范围：mock（全部测试与 E2E）；offline_real（E09 合成评测、长表/裁剪、上下文策略、CV 消融、pilot 数据集 345 页）；authorized_live 无新增。关键字段自动放行 0。
- 关闭：P4-F5（行召回 0→1.0）、P4-F6（total 0/8→8/8）、P3-F6、P2-F7、P2-F10、P1-F13、P1-F14；新发现 P5-F1–F5 已修复（含 P5-F5 跨页续接 recall 0→1.0），P5-F6 记录、P5-F7 已缓解。开放：P3-F7（部分）、P2-F8、P4-F8。

## 接续点 / Resume (after Phase 5)

从 Phase 6 开始：NFR 全量、G1–G23 逐条判定（证据不足标 NOT_RUN/BLOCKED）、供应链与许可清单、备份/恢复演练、FR-34.5 视觉/性能/无障碍验收、`release.md`；不部署、不推送。遗留：P3-F7、P2-F8、P4-F8，FR-16.4 树状编辑、FR-18.8 三向跳转、FR-30.5 案例视图。运行：`ops/pg/pg_ctl.sh start`，`export OMNIOCR_PG_DSN="postgresql+psycopg://omniocr_owner@/omniocr?host=$PWD/var/pg/sock"`；Web 命令需 `PATH=/snap/bin:$PATH`。

### Phase 6 完成 / Phase 6 closed (2026-12-11)

- 提交：`2177036` … `0e02806`（两个窗口并行，仅本地提交）及本审计提交；未推送、未部署、未发布。
- `tools/phase6_evidence.sh` 20 组全部 exit 0（NFR-08 首跑因 npm audit TLS 断连 exit 2，`ONLY=NFR-08` 复跑 exit 0）；FR-13 行 `make lint type trace coverage` 1404 passed / 3 skipped，核心覆盖 90.0%、全局 92.24%；Web：Vitest 7、Playwright 11、axe WCAG 2.2 AA 0 违规。详见 [phase-6.md](phase-6.md)、[phase-6.json](phase-6.json)、[release.md](release.md)、`evidence/phase-6/`。
- VERIFIED：NFR-02/03/04/05/07、FR-08、FR-13、FR-25.3、FR-26.1、FR-31.4、FR-35.4、FR-36.6；父项 FR-21/22/27/28/29。IMPLEMENTED：NFR-01（容器隔离未验证）、NFR-08（许可待批）、NFR-09（性能 FAIL）、FR-26.2/26.3、FR-34.5（人工 AT NOT_RUN）、FR-35.5。FR-25.1 BLOCKED（A1）。矩阵 VERIFIED 157 / IMPLEMENTED 94 / BLOCKED 9 / NOT_RUN 7 / PLANNED 2（CV13/CV32，P2）。
- Phase 6 历史记录（当前以[发布检查](release.md)为准） · G1–G23：PASS 5（G11/G12/G15/G16/G17，限所注范围）· FAIL 3（G3/G5/G8）· BLOCKED 8 · NOT_RUN 7。结论 preview，不是生产候选；关键字段自动放行 0。
- 开放：P6-F5（NFR-09：balanced p95 2.34× 基线、fast 开销 +114%）、P3-F7、P2-F8、P4-F8。

## 接续点 / Resume (after Phase 6)

计划 Phase 0–6 已完成离线施工。后续需批准：A8（许可、推送、发布）；生产声明需 A1、A2 标注集、A5、A7。无需批准即可继续的工程项：P6-F5 性能、P3-F7 装配接入全部阶段（G22）、FR-38.2 继任计划接入 runner（G23）、P2-F8、P4-F8、FR-16.4/18.8/30.5。复跑单行证据：`ONLY=<id> bash tools/phase6_evidence.sh`（需 PG DSN 与 Web PATH）。
