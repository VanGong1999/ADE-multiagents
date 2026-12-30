# Phase 195 · 本地安装包与交付检查

[设计决定](../adr/0113-preview-integrity.md) · [安装与 CPU 验收数据](evidence/phase-195/package.json)

## 构建和安装

- `npm --prefix web run build`、`npm --prefix web test -- --maxWorkers=2` 退出 0。115 项测试通过。修正许可生成目录后重新记录并验证资源摘要。前端许可页包含五项 npm 运行时依赖。
- `pytest -q tests/unit/test_web_bundle.py tests/unit/test_workbench_launcher.py tests/unit/test_secret_scan.py` 退出 0，19 项通过。Ruff 和 mypy 通过。
- `tools/check_preview_package.py --cpu-batch` 首次在 macOS 字体回退后未复现预期金额漏位。传入参考字体，保持原有金额与复核断言，重跑退出 0。隔离安装后实测合成合同、发票、小字金额、分页、旋转收据和批量导出。该结果只覆盖合成样本。
- 本机安装环境检查 39 个依赖，直接打包与源码包构建的 wheel 相同。两个归档和依赖清单均通过 `shasum -a 256 -c SHA256SUMS`。本机另将三个文件与校验清单装入 ZIP，再次打开核对成员、CRC 和各项摘要。

## 公开发布条件

`uv lock --check --offline`、`tools/sbom.py --check` 退出 0，再生成的清单与版本库一致。150 项组件中有 47 项运行时依赖，41 项策略允许、4 项待复核、2 项本机未安装。项目许可尚未决定。

`bash tools/vuln_scan.sh` 退出 1。npm audit 为零，pip-audit 报告 Pillow 13.0.0 的 [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)，无列出的修复版本。未排除此公告。仍为本地预览，未发正式制品，未运行外部 OCR 和 Linux 验收。
