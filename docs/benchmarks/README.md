# 评测与复现 / Evaluation and reproduction

[中文首页](../../README.md) · [English home](../../README.en.md)

## 样本 / Fixtures

内置评测视图使用合成文档。`docs/audit/evidence/` 中保留生成研究视图所需的合成对照记录及复现脚本。文件夹编号用于定位对应实验。历史采样记录只说明当时条件下的读数，不为当前部署提供授权或校准。

The benchmark UI uses synthetic documents. The numbered directories in `docs/audit/evidence/` contain inputs for the study views and reproduction scripts. Historical observations carry no service authorization or calibration for a new deployment.

## 复现顺序 / Reproduction steps

准备 README 中的 CPU 环境，从仓库根目录执行。使用新的版本号和输出目录，避免混入此前结果。
Prepare the CPU environment in the README and run from the repository root. Use a fresh version and output directory for each new experiment.

```bash
uv run --frozen omniocr dataset build --profile augment12 \
  --root var/datasets --name augment12 --version 1 --seed 57
OMP_THREAD_LIMIT=2 uv run --frozen python tools/evaluate_augment12.py var/augment12-run
```

核对内置视图与保存的对照数据时使用以下命令。它们读取现有记录，不会向模型服务提交文件。
To compare the bundled views with their recorded controls, use the following commands. They read existing records without sending files to a provider.

```bash
uv run --frozen python tools/build_extraction_study.py --check
uv run --frozen python tools/build_combined_study.py --check
```

## 实验设计 / Experiment design

| 分组 / Group | 退化方式 / Transformations | 问题 / Question |
| --- | --- | --- |
| 清晰度 / Detail | Gaussian blur, motion blur, JPEG compression, downsampling | 小数点、金额尾数和编号是否丢失？ Do decimal points, trailing digits and identifiers survive? |
| 几何 / Geometry | Rotation, perspective transform | 文字框能否映射回原页？ Do boxes still map to the source page? |
| 光照 / Lighting | Gaussian noise, shadow, low contrast | 是否增加空读、粘连或误读？ Are omissions, merges or substitutions more frequent? |
| 覆盖 / Obstructions | Occlusion, watermark, stamp | 被遮挡的值是否进入复核？ Do obscured values reach review? |

用同一原件生成的所有变体组成一组，整组进入开发、校准或测试中的一个分区。保留原始高分辨率文档、渲染参数、变换和版本。分开统计原生文字层、图像识别和模型提议。配对对照中每次只改变一个策略，记录无返回和超时。

Keep all derivatives of a source in one split. Retain the highest-resolution original, rendering parameters, transformations and versions. Score native text, OCR and model proposals separately. Change one policy per comparison and include timeouts and missing results.

## 解读结果 / Read the results

- **文本 / Text**　分别报告字符错误、空页和阅读顺序错误。Report character errors, empty pages and reading-order errors separately.
- **字段 / Fields**　保留严格匹配、规范化匹配、来源定位、角色和缺失状态。Separate literal matches, normalized matches, evidence location, role and missing values.
- **复核 / Review**　统计送审率、错误自动接受、无法辨认项与人工修正量。Track referral rate, false acceptance, illegible fields and correction workload.
- **运行成本 / Cost**　比较每页耗时、引擎次数、重读和峰值资源。Record latency per page, engine calls, rereads and peak resource use.

[组合退化](../adr/0028-combined-scan.md)的第二组记录见[旧策略](../audit/evidence/phase-56/confirmation-legacy.json)和[新策略](../audit/evidence/phase-56/confirmation-current.json)。96 是字段机会数，共享两份合成原件。The 96 field observations share two synthetic source documents. For business evaluation, use independently annotated documents and preserve the original first-pass results.

[Independent reference labels](../adr/0091-contract-references.md) · [Scan recovery](../adr/0026-scan-recovery.md) · [Image transformations](../adr/0025-augment12.md)

## 历史性能记录 / Historical performance

[XFUND 中文表单逐框评测 / Chinese form accuracy](../audit/phase-162.md) 单独记录了公开数据、两种引擎配置、计算方法与离线可视化复现命令。

[macOS 预检与完整流程对照](../audit/phase-177.md)使用 Tesseract 5.5.5。以下历史性能数字都是**本机、合成数据、离线 CPU**（`offline_real`，E09 Tesseract 4.1.1）的实测，不是 SLO，也不代表生产硬件或真实内部文档。未经业务批准不得对外宣称。/ Host-specific offline measurements; no SLO is claimed.

## 复现 / Reproduce

```bash
uv sync --locked --extra pg
mkdir -p var/benchmarks
uv run python tools/perf_bench.py --out var/benchmarks/perf.json --warm 20 --cold 3
```

条件：单页合成 PDF（`omniocr.data_factory.synth.generate`，种子 5000–5019 warm、6000–6002 cold），200 dpi，`chi_sim+eng`，`native_text=off`，不抽取字段；每份文档不同，OCR 缓存不命中。cold = 全新上下文（新 var 目录、空缓存）的第一份作业。基线 = pypdfium2 渲染 + 一次直接 `TesseractCliProvider` 调用，无编排；E09 是历史测试环境唯一可调度引擎，因此也是"最佳单引擎"。

## 结果 / Results (2026-12-11, AMD Threadripper PRO 7975WX, 64 logical CPUs, Python 3.12.13)

| 条件 | p50 ms | p95 ms (bootstrap 95% CI) | p99 ms | 页/分 | 引擎调用/页 |
|---|---|---|---|---|---|
| 单引擎基线 | 573 | 607 (581–616) | 614 | 105.6 | 1 |
| fast（完整作业路径） | 1248 | 1300 (1267–1318) | 1315 | 48.1 | 1 |
| balanced | 1259 | 1422 (1282–1511) | 1493 | 46.8 | 1 |

fast 与 balanced 相同是因为本机只有一个可调度引擎（balanced 不会额外派发）。精确值、cold 样本、CPU 秒（自身/引擎子进程）、RSS 高水位（≈180 MB）、磁盘每页（≈0.5 MB）与分阶段中位耗时见 `docs/audit/evidence/phase-6/perf.json`。

## NFR-09 目标判定 / Target verdicts

| 目标 | 实测 | 结论 |
|---|---|---|
| balanced p95 ≤ 2× 最佳单引擎基线 | 2.34×（前一次 2.21×） | **FAIL** |
| fast 额外编排开销 ≤ 15% | +114%（+693 ms；前一次 +121%） | **FAIL** |

分阶段中位耗时（fast）：inspect ≈141 ms，render ≈433 ms，recognize ≈504 ms（与基线引擎调用持平），其余阶段合计 ≈60 ms。开销主要来自：

1. **隔离进程**（NFR-01/ADR-0007）：inspect 与 render 各启动一个受 rlimit 约束、无网络、单线程的子进程，每次 ≈140–200 ms（解释器启动 + pypdfium2/OpenCV 导入）。这是安全要求，不为性能移除。
2. **覆盖证据**（FR-36.3）：render 同时产出墨迹框、规则表线与内容分类，供漏区检测与修复使用。
3. **持久交接**：渲染 PNG 入制品库（哈希、只读）、每阶段一次持久提交与租约栅栏。

处理原则（PRD NFR-09）：不以降低准确率或去掉隔离换取通过。单页 1 秒级的固定开销在多页文档上按页摊薄的部分有限（render 每页一次）；可行的后续方向是常驻的受限渲染工作进程池（需安全复审 ADR）以及将覆盖证据改为按需计算，均未在本轮实施。

## 修复消融 / Repair ablation (G9)

```bash
uv run python tools/phase5_eval.py --conditions tesseract_balanced,tesseract_balanced_norepair \
  --registry docs/audit/evidence/phase-6/experiments.jsonl --out docs/audit/evidence/phase-6/repair-ablation.json
```

smoke@1.0.0（种子 42，36 份/249 个真值字段），E09 balanced，同一输入只切换 `repair: auto|off`；按来源组配对聚类 bootstrap，预注册 `p6-repair-on-vs-off`。

| split | 字段 EM 变化 (95% CI) | CER 变化 (95% CI) | 修复 / 误修 | 调用 |
|---|---|---|---|---|
| test（主结论） | +0.020 (0, 0.056)，inconclusive，7 组 | +0.0023 (0, 0.008)，inconclusive | 2 / 0（72 字段） | 24 → 33 |
| dev（策略选择） | +0.019 (0.004, 0.039) | −0.019 (−0.039, −0.005) | 4 / 0（168 字段） | 52 → 80 |

结论：dev 选定保持修复开启（无误修、证据门控接受）；test 上不宣称收益。B6 对 B5（融合基线）需第二个真实引擎，NOT_RUN。

## 未运行 / Not run

GPU、真实内部样本、多并发吞吐、现网服务对比：需获批窗口与预算（BLOCKED）。公开基准（OmniDocBench 等）需锁定数据许可与版本后另行运行（NOT_RUN）。
