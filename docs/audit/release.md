# 发布检查 / Release readiness

> 以下是工作台合并前的历史记录。发布状态和测试结果仅适用于记录中的版本。

**0.1.0.dev0 · 本地预览**　可按[工作台手册](../../WORKBENCH.md)在本机安装。分支已推送，尚未发布正式制品。GitHub Actions 为可选项。本机使用 `make trace` 核对本表与[追踪表](../requirements-traceability.csv)，使用 `make -k release-check` 运行工程检查。文档与工程检查通过均不代表批准发布。

PASS 5 · FAIL 3 · BLOCKED 9 · NOT_RUN 6

- **质量证据**　G3、G5、G8 保留历史实测未达标记录。下表的 Phase 6 数值仅对应当时的模型和样本。[低分辨率双路批次](phase-260.md)及[日期与数量复测](phase-261.md)、[Mac E04 合成开发批次](phase-219.md)、[Mac 全文批量验收](phase-199.md)、[双引擎对照](phase-176.md)和[真实合同来源筛查](phase-175.md)不能替代独立准确率与校准验收。关键字段继续人工复核。
- **安装包**　[当前本地包验证](evidence/phase-266/package.json)覆盖两条构建路径、前端资源、隔离导入、模拟解析及导出。[macOS 离线恢复](phase-180.md)通过。未验证 Linux 服务器部署。
- **公开分发**　[项目许可](../licenses/README.md)待权利方确认。锁定的 Pillow 13.0.0 仍在 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) 影响范围。2026-12-26 核对时公告未列修复版本。隔离进程禁止导入 ImageMath，依赖审计继续保留。
- **证据范围**　PASS 仅适用于逐项列出的范围。FAIL 表示已有测量低于目标。BLOCKED 表示缺少通过所需的外部条件或独立证据。NOT_RUN 表示尚未完成整项验收。

## 1. G1–G23 逐条判定 / Gate verdicts

| Gate | 判定 | 依据（证据路径） | 缺口 / 下一步 |
|---|---|---|---|
| G1 CER 相对单引擎基线 −15% | **BLOCKED** | [候选原件已检查](phase-175.md)，尚缺独立标注和冻结测试。参考：合成 test split E09 balanced strict CER 0.133（`evidence/phase-5/eval.json`），非 G1 证据 | A2 标注 + A1 引擎窗口 |
| G2 clean slice / 退化桶不恶化 | **BLOCKED** | 同 G1 | 同 G1 |
| G3 关键字段 EM ≥98%，自动接受错误率 ≤0.5% | **FAIL** | 合成 test split E09：关键字段 EM 0.627（`evidence/phase-5/eval.json`），低于 0.98；自动接受关键字段 0 个（错误率不适用），所有未达标字段进入复核 | 未达标 → 维持全量复核；真实集 BLOCKED（A2 标注） |
| G4 复杂表格 TEDS ≥ 结构基线 +2pp | **BLOCKED** | 无结构基线引擎（A1）与复杂表格真值集；合成规则表 TEDS 只作回归 | A1 + 标注 |
| G5 预算与性能 | **FAIL** | [Mac 噪点页优化后复测](phase-259.md)快速模式额外开销 342.5%，均衡 2.735 倍，两项未达标。[灰度统计复测](phase-257.md)和[子进程启动复测](phase-247.md)保留历史数据。[Mac 双路识别](phase-241.md)和 [E04 输入内存](phase-240.md)未代替 E09 基准。[Mac 图片预检与渲染](phase-227.md)单独计量，未替代 PDF 基准。[Mac PDF 位图复用](phase-217.md) fast +144.0%，balanced 3.191×。[Mac PDF 预检](phase-212.md) fast +133.4%，balanced 2.257×。[Mac 大图解码与完整作业](phase-211.md) fast +114.9%，balanced 2.185×。[普通页按需加载复测](phase-192.md)。历史[前景图复用后复测](phase-183.md) fast +118.1%，balanced 2.27×。[macOS 小样本](phase-177.md) fast +112.6%，balanced 3.512×。以下为 Phase 6 历史记录。预算不超支：PASS（`test_quotas_watchdog.py`、`test_invocation_ledger.py`）；NFR-09：balanced p95 = 2.34× 基线（目标 ≤2.0），fast 编排开销 +114%/+693 ms（目标 ≤15%）（`evidence/phase-6/perf.json`、`NFR-09.txt`；两次独立运行均未达标，前一次 2.21×/+121%）；现网影响 BLOCKED（A1/A5） | 降低沙箱进程与渲染开销，见 [benchmarks](../benchmarks/README.md) |
| G6 安全/完整性/坐标/合同/恢复/许可 | **BLOCKED** | 历史离线检查见 NFR-01–05/07。[依赖清单核验](phase-218.md)通过，安全审计仍受 Pillow 公告阻断，[项目许可及 4 项依赖](../licenses/README.md)待复核 | 依赖修复、许可证确认和复验 |
| G7 Grounding | **NOT_RUN** | 结构部分 PASS：证据引用可解析、ACL、hash/span 一致、零伪造坐标（`tests/security/test_evidence_forgery.py`、`tests/grounding/`）；合成 grounded field P/R 0.994/0.712；[公开表单区域定位](phase-242.md)已测，独立行和单元格定位召回未测 | 真实标注定位集 |
| G8 Extraction EM ≥98% / 覆盖 ≥95% | **FAIL** | 合成 E09：关键字段 EM 0.627、unsupported field rate 0.019（目标 ≤0.005）；E09 发票标量 EM 0.964（8 份）；无可验证证据的关键字段从不自动接受 | [长表发票专项](phase-184.md) 375/375，仅限开发样本。真实集 BLOCKED，独立合成集未达标 |
| G9 Repair 净收益 | **BLOCKED** | [Phase 176 双引擎配对](phase-176.md)覆盖 701 个公开表单区域。旧策略净损失 6 处，v16 与关闭复读持平，减少 10 次局部尝试。 | 尚缺独立冻结集上的正收益证据。已停用该组合下的有害动作。 |
| G10 Relations | **NOT_RUN** | 零容忍项 PASS（非法引用、环、越权边、虚构关系：`tests/relations/`、`test_relation_graph.py`）；合成 KV EM 1.0（32/32）、跨页续接 F1 1.0（n=4，样本不足）；真实集未测 → 关系保持 provisional | 真实标注 |
| G11 Benchmark integrity | **PASS**（offline） | 冻结版本与按来源组隔离 split、可复现构建、篡改检测（`tests/unit/test_dataset_factory.py`）；预注册与保留全部尝试、分母含全部真值、种子化聚类 bootstrap + Holm（`tests/unit/test_eval_framework.py`）；mock/oracle/offline_real 分开标注；未运行实验列 NOT_RUN 不填值；无裁判模型（偏差不适用，已披露） | — |
| G12 企业隔离与审核 | **PASS**（mock） | 工作空间授权、跨租户对象/列表/事件/派生物、凭证撤销、删除与恢复、双人审核、过期版本、配额公平（NFR-02/04 证据、`test_review_handoff.py`、`test_lifecycle.py`、`test_quotas_watchdog.py`） | 真实 IdP（A7） |
| G13 校准放行上界 ≤0.5% | **BLOCKED** | 无获批自动接受策略与带标注校准集（A2 标注）；自动接受默认关闭，关键字段自动放行 0；上界计算与失效逻辑已测（`tests/evaluation/test_upper_bound.py`、`test_rollout_controls.py`） | 标注校准集 |
| G14 现网接入与运维 | **BLOCKED** | A1/A5/A7 未批准；现网服务未探测 | 获批窗口 |
| G15 编排与工具 | **PASS**（offline） | 依赖、权限逐次复核、预算、取消、租约栅栏、幂等、未知送达、缺分支合流、回放无副作用；文档/模型/技能/记忆不能扩权（FR-21/27/28/38 证据、`test_crash_matrix.py`、`test_prompt_injection_denial.py`） | — |
| G16 记忆与技能 | **PASS**（offline） | 来源/作用域/过期/撤销、技能审批与回退、无记忆基线与错误经验样本（错误记忆 12 次有害填充全部未自动放行，越界 0）、split 泄漏防护（FR-29/30 证据、`evidence/phase-5/memory-eval.json`）；UI 案例视图缺（FR-30.5 IMPLEMENTED） | — |
| G17 ADE 增强 | **PASS**（offline 合成） | 投影页清单、长表行召回 ≤10/11–50/>50 行 1.0/0.9875/0.992 无重复/插入、SSE 断线续传、最小上下文（证据召回 1.0）、评测分母（FR-32 证据、`evidence/phase-5/suite-eval.json`、`context-eval.json`）；公开套件未下载（A6） | 真实长文档 |
| G18 DeepSeek | **BLOCKED** | 离线：密钥隔离、来源授权、限额、未知送达、回退 PASS（FR-33.1/33.2/33.6）；在线 chat 文本 A4 合成 120/120；图像/独立 OCR 无可验证端点合同（UNVERIFIED），图像 ROI 路径未实现（FR-33.3） | 验证端点合同 |
| G19 前端视觉与实操 | **NOT_RUN** | 自动部分 PASS：4 视口 × 中英截图无溢出、WCAG 2.2 AA axe 9 页 × 2 语言 0 违规、仅键盘审核、首次可交互 ≤0.4 s、字段到高亮 p95 ≈30 ms、长文档窗口化（真实结果页列表扩展到 600 页）、复审后导出（截图 `evidence/phase-5/web/`，由 Phase 6 复跑覆盖；无障碍与时延 `evidence/phase-6/web/`；用例 `web/e2e/`）；预注册 QA 硬件与手工辅助技术（读屏、缩放）未执行 | 预注册环境 + 人工 AT |
| G20 系统交付与恢复 | **BLOCKED** | 离线端到端 PASS：角色、版本一致、并发/取消、故障回退、删除恢复、迁移回滚与备份恢复演练（`test_migration_skew.py`、`test_ops_drills.py`）；外部合同（A1）与发布审批（A8）阻断 | A1/A8 |
| G21 按文档分型启用 | **NOT_RUN** | 无增强被提升：dev 消融无增益、CV02/CV04/CV39 显著有害，登记不变、默认关闭（`evidence/phase-5/cv-ablation.json`）；真实配对基线需标注 | 真实分型集 |
| G22 上下文证据完整 | **NOT_RUN** | [Phase 44](phase-44.md) 全流程和分段输入、权限、恢复、短预算、退避和调用状态通过局部验收 | 完成视觉实际送达、过期缓存和单位及否定遗漏等组合验收 |
| G23 多代理编排与恢复 | **NOT_RUN** | [Phase 14](phase-14.md) 逐页继任已接入。[Phase 44](phase-44.md) 复测取消、迟到、过期租约、重复发送及恢复 | 动态分支同预算实证及完整故障组合验收 |

## 版本记录 / History

[Phase 177](phase-177.md) · 校验 23 项判定与追踪表一致。

[Phase 176](phase-176.md) · 双引擎表格复读对照。关闭已观测到负收益的动作，保留初读与人工复核。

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

[Phase 29 预览包复验](phase-29.md) 已验证安装包内的对照样例和 CPU 批量导出。公开发布仍待许可与生产验证。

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

局部重读的原图定位、数字保留检查和最新预览安装验证见 [Phase 16](phase-16.md)。

最新本地预览见 [Phase 15](phase-15.md)，涵盖历史任务搜索和模板变更后的解析复现。

最新预览的逐页覆盖与高分辨率回归见 [Phase 14](phase-14.md)。其中已通过 runner 验证 FR-38.2 的临时故障继任、持续失败与无需重试路径；G23 整体仍待验收。

最新离线预览的语言选择、批量异常核对与安装验证见 [Phase 13](phase-13.md)。

最新批量审核预览见 [Phase 12](phase-12.md)，批量提交见 [Phase 11](phase-11.md)，结构导出见 [Phase 10](phase-10.md)，审核与金额验收见 [Phase 9](phase-9.md)。中文 Tesseract 在 11 份冻结留出文档上关键字段规范化匹配 23/24、严格匹配 15/24。生产门槛仍待真实标注集验收。下表保留 Phase 6 的原始判定。

### Phase 6 历史快照 · 仅描述当期状态

- 版本 `0.1.0.dev0` · 分支 `main` · 2026-12-11 · **结论：preview，不是生产候选。** 未部署、未推送、未发布（A8 未批准）。
- 范围标签：**mock**（全部自动测试与 E2E，合成数据、fixture 引擎、假出站）；**offline_real**（本机 Tesseract 4.1.1 = E09 识别合成渲染；A2 内部文档只做无标注行为计数）；**authorized_live**（仅 A4：DeepSeek chat 合成合同 120/120，累计 ≤¥2.19）。
- 门槛判定规则：PASS 只在要求的证据范围内全部满足时给出；任一子项无证据记 NOT_RUN，有明确批准阻断记 BLOCKED，实测未达标记 FAIL。不以综合分冲抵单项。

### Phase 6 单引擎修复对照原始记录

单引擎修复消融（E09，balanced，修复开/关，同输入，预注册 `p6-repair-on-vs-off`，`evidence/phase-6/repair-ablation.json`）：test split 字段 EM +0.020，CI [0, 0.056]，7 个来源组 → inconclusive；CER +0.0023，CI [0, 0.008] inconclusive；修复 2 个、误修 0/72；调用 24→33（+37.5%）。dev（策略选择）：EM +0.019 CI [0.004, 0.039]、CER −0.019 CI [−0.039, −0.005]，修复 4、误修 0/168。预算耗尽、取消、外部故障状态机测试 PASS（`test_repair.py`、`test_repair_policy.py`）

## 2. NFR 与 Phase 6 需求 / NFRs and phase-6 requirements

见 [phase-6.md](phase-6.md)（逐条状态、命令、退出码与证据文件）。

## 3. 已知限制 / Known limitations

- 性能未达 NFR-09 建议目标（根因：每页两次沙箱子进程、覆盖证据计算、逐阶段持久化），见 [benchmarks](../benchmarks/README.md)。
- 早期单引擎评估已补充[公开表单多引擎评估](phase-176.md)，真实合同仍缺独立人工真值。
- 项目许可证待批准；不得公开发布。
- 覆盖率（Phase 6 证据复跑，`evidence/phase-6/FR-13.txt`）：核心 90.0%（门槛 90%，恰好达标、无余量）、全局 92.24%；`intake` 56.2%，因沙箱 worker 在隔离子进程中运行、未计入覆盖（行为由 `tests/security/test_sandbox*.py` 断言）。
- 手工无障碍验证、预注册 QA 环境、多副本部署、TLS、外部对象存储均未验证。

## 4. 发布前必须的批准 / Approvals required before any release

本地开发分支已获准推送。开源许可和正式发布仍待确认。生产声明还需独立标注、实际服务合同和部署环境验证。历史范围详见 [release-scope.md](release-scope.md)、[scope-ledger.md](scope-ledger.md)。
