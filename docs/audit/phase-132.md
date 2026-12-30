# Phase 132 · 同一份样本的真实首读与可复验错误

## OCR 对照

[诊断脚本](../../tools/check_cpu_readings.py) 仅使用七份生成的样张。它创建临时工作区，通过正常接口提交，列出金额、交易方、原始行与修复标记。执行 `uv run python tools/check_cpu_readings.py`，需本地中英文 Tesseract 及参考字体。不要把该脚本用作真实文件的日志入口。

| 样本 | macOS arm64 5.5.5 | Ubuntu x86_64 5.3.4 | 验收要求 |
|---|---|---|---|
| 直接生成的 PDF | 半L07,340.19 | 107,340.19 | 正确首读仍要求审核。出现歧义时保留原文，检查局部重读、权限和凭据过期 |
| 倾斜 JPEG | 闻L118,169.14 | 站L18,169.14 | 不能凭形似数字的字母补 1。重读与尾数不兼容时不建议数值 |
| 印章干扰 | 半1L8,600.00 | 半18,600.00 | 内部多出字符与丢弃前缀分别检查。存在金额草稿时只能由人确认 |
| 低分公司名 | 人达电气有限公司 | 人i达电气有限公司 | 核对低分词框，不能把两个字符的差异伪装成单字符修复 |
| 表格候选 | Consulting Services | Consulting services | 保留实际被替换的行，逐字核对最终 11 格及空白格 |

保留旧错误的测试分支，另跑未注入的真实引擎。模拟故障仅改写指定合成样本的首读，标记 mock，新增字符没有伪造置信分。初版模拟把金额整行合并为一个词，导致裁剪缺少独立金额词框。现按原始词偏移修改，保留实测坐标。没有为匹配测试更改生产识别、金额计算、证据或审核策略。

## 验证记录

- [初次 Linux 回归](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51261159583) 6 项失败。改为 [Debian 容器](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51264508650) 后同样出现 6 项 OCR 差异，另有 root 文件归属、仓库提交信息等问题。已恢复普通用户，无权限例外。
- [合成样张诊断](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51267711414/job/158364760455) 与 [故障模拟修正前](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51268195729/job/158366351761) 的失败记录保留。[修正后](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51268647130/job/158367826524) Ubuntu 定向 16 项通过，macOS 定向 15 项通过。两平台真实与合成分支的数量不同。
- 本机从 7869620 启动完整离线套件，期间只新增诊断脚本、CI 和测试，产品源码未改变。2,555 项通过，16 项跳过，116 项未选择。单独启用 SSD 上的 PP-OCRv5 Mobile 和 MinerU Basic，六个测试文件 14 项通过，其中含 13 个先前未启用模型的用例，另有 3 个 PostgreSQL 参数因未配置跳过。涵盖同源重读、低内存拒绝、扫描件修订、批量、跨页发票和金额前缀。两轮存在重叠，不能相加作为总通过数。
- 不含在线模型调用或生产数据。安全扫描仍受 [Pillow 公告](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) 阻断，未推送制品或发布版本。

## macOS 覆盖率

[主进程](evidence/phase-132/parent.json)单独统计时核心模块 86.19%，低于 90% 门槛。按 [Phase 101](phase-101.md) 的隔离子进程统计方法复跑固定分组。68 项通过，1 项未选择。只合入 329 份解析工作进程的代码命中，不重复累计用例。最终[覆盖率](evidence/phase-132/coverage.json)为核心 91.11%、整体 91.64%，通过原门槛。保留原始结果和[执行记录](phase-132.json)。

## Linux 发布检查

[首次全套](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51268647130/job/158367827132) 2,556 项通过，131 项跳过。主进程只统计到解析模块的部分执行，核心覆盖率 86.76%，作业失败。提交 4855eeb 将子进程统计接入 make coverage。全套仍走正常启动方式，仅补测强制走现有独立解释器后备路径。保留隔离参数、资源限制、环境、工作目录、原始覆盖率文件和所有测试门槛。测试不读取任何私有原件。

[提交 4855eeb 的检查](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51272299622) 有三个作业通过，一个失败。

| 作业 | 结果 | 证据 |
|---|---|---|
| [Python](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51272299622/job/158379753873) | 通过 | 2,558 项通过、131 项跳过。隔离解析补测 68 项通过、1 项未选择，335 个进程记录。核心覆盖率 91.70%，整体 91.83% |
| [OCR 定向](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51272299622/job/158379753930) | 通过 | 16 项通过，真实首读与模拟首读分别执行 |
| [Web](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51272299622/job/158379753384) | 通过 | 80 项前端单测，79 项浏览器测试 |
| [依赖与供应链](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51272299622/job/158379753795) | 阻断 | Pillow 13.0.0 命中 GHSA-rr9w-vmjp-9cg9，扫描未列出已修复版本。npm 未报告漏洞。没有忽略公告 |

测试数量包含重叠范围，不能直接相加。没有独立标注的真实合同准确率结论。正式发布还需解决依赖风险及许可审核。
