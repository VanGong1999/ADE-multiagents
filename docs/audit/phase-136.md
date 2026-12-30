# Phase 136 · 按原件页数核对首读覆盖

## 问题与修复

渲染失败的页不会进入首次识别，用引擎结果键数作分母会高估双 OCR 覆盖。现在汇总使用文件检查确认的物理页总数。详情区分可信文字层直读、单路 OCR、独立来源不足、空结果、失败与缺少有效读数。页码链接只在原图可用时启用。[数据口径](../adr/0072-visual-crosscheck.md)

## 本地 CPU 实测

在新[安装包](evidence/phase-136/package.json)上用 Chrome 提交三页合成采购合同。样本为 generate(5, pages=3)，首页添加灰色矩形 JPEG。显式选择双引擎审计和自动文字层策略，保留用户选择。与默认核对模式的区别见 [Phase 135](phase-135.md)。

![识别节点按页查看来源](evidence/phase-136/pages.png)

首读显示双 OCR 1/3 页。第一页为混合页，E04、E09 和 PDF_TEXT 均有真实读数。第二、三页为可信原生文字页，未路由到 OCR。筛选后保留原页码 2 和 3，点击第三页查看原图，恢复显示全部。独立读取工作区已提交结果，核对源文件摘要、九个步骤、物理页序号、路由引擎及各页非空读数。[脱敏核对记录](evidence/phase-136/routes.json)。这项验证覆盖解析策略和定位，不代表字段准确率。

## 回归范围

- `python -m pytest -q tests/unit/test_page_comparison.py tests/integration/test_native_text_layer.py tests/integration/test_page_outcomes.py tests/integration/test_successor_plans.py` 退出 0，30 项通过，2 项 PostgreSQL 用例缺少隔离数据库配置跳过。新增测试覆盖缺页、越界、失败与空读数、同源去重和敏感权限。初版断言把同源引擎有读数的页误删，已改正为分别统计各引擎，只在独立双路计数中去重。
- Ruff、mypy、前端构建、类型检查和 83 项前端单测退出 0。Chrome 定向测试 4 项通过，退出 0。六页浏览器测试模拟多种引擎状态，验证筛选后仍能回到原件第三页。真实三页测试独立进行。
- 预览包构建、安装及启动检查退出 0，E01、E04、E09 可用。在线推理 NOT_RUN，未完成最新全量 CI，依赖审计和项目许可仍阻断正式发布。
