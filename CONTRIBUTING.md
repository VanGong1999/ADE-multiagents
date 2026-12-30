# 贡献指南 / Contributing

感谢参与。项目处于预览阶段，源码使用 [MIT 许可](LICENSE)。请确认对贡献内容拥有分发权，勿提交真实业务数据。/ This preview uses the MIT license. Submit only material you can distribute and exclude private data.

## 环境 / Setup

```bash
uv sync --frozen            # Python 3.12，依赖由 uv.lock 锁定
npm --prefix web ci         # 工作台（Node 20.19+）
make pg-start               # 可选：本地配置的隔离 PostgreSQL（Unix socket）
```

## 本地验证 / Local verification

安装、解析、打包和验证都可在本机完成，无需 GitHub Actions。本地运行 `make preview-package` 可验证从源码包和 wheel 安装的工作台。完整发布检查使用 `make -k release-check`，其中依赖漏洞审计需要联网。具体依赖和产物见[开发与质量门禁](WORKBENCH.md#checks)。

仓库工作流保留为维护者手动触发，推送和拉取请求不自动启动它。缺少远程结果不代表本地检查已通过。提交改动时请附上实际运行的命令和未覆盖的范围。

## 每次提交前 / Before every change

1. `make check`：`ruff format --check`、`ruff check`、`mypy`、`pytest -m "not live"`、追踪表检查。
2. 改动前端时 `make web-check`；改动依赖时 `make supply-chain`。
3. 新行为先写失败的测试，再实现；修复 bug 时附复现测试。不要为了覆盖率写空断言，不要为了门槛弱化测试。
4. 需求相关改动在 `docs/requirements-traceability.csv` 更新代码路径、测试与证据；状态只按实际命令和退出码填写（`IMPLEMENTED` 不等于 `VERIFIED`）。

## 硬性规则 / Ground rules

- 只用合成数据或获准公开素材；不提交真实内部文档、OCR 文本、日志、内网地址、端口、密钥或私有配置（`tools/secret_scan.py` 会拦截）。
- 不探测、重启或压测现网服务与 GPU 作业；真实引擎/云调用需单独批准，否则标 `BLOCKED`。
- 子进程只用 argv，禁止 `shell=True`、`eval`、无界循环与假成功。
- 未知接口标 `UNVERIFIED`，不猜现网 schema；原图、候选与历史版本不可覆写；来源缺失保留 `null`。
- 文档与模型输出没有任何工具权限；新增工具须走 broker 授权与预算。

## 首个贡献建议 / Good first contributions

- 新增独立 CV fixture（`omniocr.cv.fixtures`）及正负例测试。
- 为某个 provider adapter 补合同负例（空结果、未知字段、截断、超时）。
- 双语文档的术语与排版检查。

## 提交与评审 / Commits and review

小步提交，提交信息说明"为什么"。Pull request 使用模板，列出测试命令与结果、影响的需求 ID 与范围标签（mock / offline_real / live）。迁移须同时提供 downgrade，并通过 `tests/integration/test_migration_skew.py`。
