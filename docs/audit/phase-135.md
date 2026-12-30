# Phase 135 · 从请求双引擎到核对实际来源

## 复现与修复

在本机 CPU 工作台加载同一份 `generate(3)` 合成合同，选择双引擎审计，保留其他默认选项。原版返回成功，但首次识别只产生 PDF_TEXT，路由没有选择 OCR 引擎。原因是工作区默认对可信文字层走快速路径。修复后工作台在双引擎审计中默认提交 verify。相同页面记录了 PDF_TEXT、E04 和 E09，两个引擎均未命中缓存。详见[口径](../adr/0072-visual-crosscheck.md)与[脱敏记录](evidence/phase-135/readings.json)。

## 混合批次

全新安装后，用 Chrome 选择合成合同 PDF、物资表格 PDF、库存 PNG。改第二份为自动读取后，提示只影响一份，点击提示改回核对。逐份提交，三次 HTTP 202，三个任务各完成九个步骤。对三个不同源文件逐一比对渲染记录中的源摘要、实际路由与首次识别结果。点击合同的页数进入对应识别节点。

![提交前的策略提示](evidence/phase-135/plan.png)

![处理后逐份核对实际来源](evidence/phase-135/batch.png)

每页均有 E04 和 E09 的读数。两份 PDF 还有可信文字层，PNG 没有。三页均有文本分歧，仍需核对。不同引擎的观察项粒度不同，不能用观察项数量比较准确率。未做合同总体准确率估计，未调用外部推理。

## 验证范围

- 模拟和离线回归。先复现两项前端策略失败和一项后端统计缺失。修复后执行 `npm --prefix web test` 共 83 项通过。两组 Chrome 定向测试分别 6 和 3 项通过，双引擎策略一项重叠。退出 0。
- `python -m pytest -q tests/unit/test_page_comparison.py tests/integration/test_native_text_layer.py tests/integration/test_batch_review_queue.py` 退出 0，17 项通过，3 项 PostgreSQL 用例因未配置隔离数据库跳过。追加只读权限断言后单独复跑原生 PDF 用例通过。Ruff、mypy 和前端构建退出 0。
- [安装包检查](evidence/phase-135/package.json)退出 0，构建可复现，安装后依赖兼容，工作台启动返回 200，E01、E04、E09 可用。混合批次另在隔离工作区运行，只使用 E04 和 E09。
- [GitHub 供应链检查](https://github.com/VanGong1999/ADE-multiagents/actions/runs/51279687782/job/158404041412)在 3dc89e4 报告 Pillow 13.0.0 的 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)，未列修复版本。源码检索未发现直接使用 ImageMath，无法排除间接使用。保留检查和发布阻断。项目许可仍待确认，未声称最新提交通过完整 CI。
