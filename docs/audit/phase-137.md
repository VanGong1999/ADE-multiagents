# Phase 137 · 批量导出前后的来源与版本核对

## 用户路径

下载前可检查本次选中的文件、版本、待审核数量及双 OCR 覆盖。切换格式或关闭汇总表不会隐藏已知的待审核项。历史版单独提醒，审核数量未知的文件不会被解释为零。点击页数可回到该任务的首次识别节点。

![实际导出预览](evidence/phase-137/preview.png)

附加 Excel 汇总表时，选择中至少一份文件有真实首读记录，才会在原有表格之后增加「首读来源」。表内逐页记录有读数的来源、识别失败和空结果。通过序号、任务 ID 和版本号对回原文件。分段或历史版本没有自身记录时不借用别的版本。见[导出规则](../adr/0072-visual-crosscheck.md)。

## 已安装工作台验证

在隔离工作区逐份上传三页合成合同、一页物资表和一张库存 PNG。合同手动选自动文字层，其余按双引擎审计默认配置。三次 HTTP 202，三个任务成功。Chrome 分别下载中英文批次 ZIP，核对两份下载的 SHA-256、清单成员及工作簿摘要。逐项比对任务、版本、物理页、非空引擎集合、审核项 ID 及待审核数量。五个任务与页码组合无重无漏，八个待审核项分别来自三份文件（2、3、3）。仅三页有两种独立 OCR 读数。合同后两页仅使用 PDF 文字层。覆盖不表示准确率或审核通过。

用独立读取工具重新打开两份工作簿，核对自动筛选、冻结窗格、无公式及页号顺序。下图为按 A 至 I 列渲染的合成测试数据。J 列为任务 ID，已与清单比对，没有在截图中公开。未测试桌面 Excel 的实际打开行为。

![中文首读来源表](evidence/phase-137/zh.png)

![English first-pass sheet](evidence/phase-137/en.png)

[一致性记录](evidence/phase-137/downloads.json) · [安装包验证](evidence/phase-137/package.json)

## 回归记录

- 初始契约测试因缺少来源表失败。修复后执行 `python -m pytest -q tests/contract/test_api.py -k 'batch or workbook'`，4 项通过，2 项因没有配置隔离 PostgreSQL 跳过。中英文、历史版、当前版、同名文件、缺记录及摘要均有检查。
- `python -m pytest -q tests/unit/test_export_formats.py tests/unit/test_page_comparison.py tests/integration/test_native_text_layer.py tests/integration/test_record_split.py` 28 项通过。覆盖字面文本、同源去重、空读数、失败及分段复用。两次退出 0。
- Ruff、mypy、前端构建和类型检查退出 0。前端 83 项单测通过，Chrome 4 项定向测试通过，含切换提交范围和关闭汇总表后保留待审核提示。
- 本地真实推理使用 E04 和 E09。外部推理 NOT_RUN。未完成全量 CI，项目许可和依赖审计仍阻断正式发布。
