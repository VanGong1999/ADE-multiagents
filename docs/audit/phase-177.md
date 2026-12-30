# Phase 177 · 本地发布检查与 PDF 预检

[发布表](release.md)的 G9 与总数已按追踪表修正。运行 `make trace` 可在本地发现遗漏、重复、判定不一致及汇总错误。普通推送不会触发 GitHub Actions。部署无需启用工作流。

## macOS arm64 · 离线 CPU

[预检数据和完整作业指标](evidence/phase-177/performance.json)使用 Python 3.12.11。预检通过独立沙箱进程依次检查相同的 10 份单页合成 PDF（generate 种子 5000–5009），计时覆盖 run_worker。先测旧版再测新版。逐份比较排序后 JSON 的 SHA-256，10 份全部相同。省去 OpenCV 初始化后，预检中位数从 343 ms 降至 183 ms。该比较只检查元数据一致性，不测文字正确率。

完整作业使用 Tesseract 5.5.5、200 dpi、chi_sim+eng，关闭原生文本和字段提取。运行 `python tools/perf_bench.py --out var/benchmarks/local.json --warm 5 --cold 1`。下表为每组 5 份预热后单页 PDF 的 p95（毫秒）。

| 路径 | 修改前 | 修改后 |
|---|---:|---:|
| 直接渲染和识别 | 718 | 1179 |
| fast | 1685 | 2507 |
| balanced | 2407 | 4143 |

两轮基线也有较大波动。修改后整条流程用时更长，无法据此认定整体提速。fast 额外开销 112.6%（目标 ≤15%），balanced 为基线的 3.512 倍（目标 ≤2）。G5 仍未通过。渲染和识别是主要耗时阶段。未降低分辨率、放宽阈值或移除进程隔离。

[设计记录](../adr/0095-pdf-inspect-startup.md) · [安装包验证](evidence/phase-177/package.json)。本轮没有调用外部服务，Linux 服务器测试按用户要求留待后续。

## 验证

- mock · 工作台登录、模拟解析、导出验证通过。两条打包路径生成一致的 wheel，核对 140 个前端文件，隔离安装后 39 个包依赖检查通过。
- offline_real · PDF、图片输入、沙箱和工具检查共选中 58 项。首次 57 项通过，追踪表引用当时尚未写入的本页导致 1 项失败。补齐后重跑 test_tooling.py 全部 9 项通过，追踪检查 0 问题。未运行 zygote、内存和 CPU 限额测试。Ruff、格式、mypy 和前端包一致性检查通过。性能未达标。
- authorized_live · NOT_RUN。未部署或正式发布。
