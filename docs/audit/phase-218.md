# Phase 218 · Mac 预览包依赖核验

[设计决定](../adr/0136-lockfile-licences.md) · [摘要复算](evidence/phase-218/audit.json) · [离线核对方法](../licenses/README.md) · [安装包](evidence/phase-218/package.json)

## 核对范围

从 uv.lock 列明的 PyPI 地址取回六份 wheel，先校验文件 SHA-256，再读取归档中的 METADATA。仅提交版本、文件名、摘要和许可声明。补齐 colorama、greenlet、tzdata，以及 Paddle 的可选依赖 flatbuffers、onnxruntime、protobuf。未安装这些下载文件，未使用用户文档。

- 旧版在两项运行时依赖缺失时仍退出 0。新版 150 条依赖记录均含许可和摘要，运行时 47 条中 43 条通过自动许可策略，4 条待人工确认，未知 0 条。
- 独立按两个锁文件重建名称、版本、算法和摘要的多重集合，逐项等于 CycloneDX 的 463 条 SHA-256 与 90 条 SHA-512。两次生成的三个清单文件逐字节一致。
- 新增测试首次执行 5 项失败。修复后许可、前端资源及启动器相关回归 30 项通过。Ruff、格式、两个打包脚本的 mypy 通过。
- 本轮单独核对 [GitHub 公告 GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)，Pillow 13.0.0 仍受影响，公告未列已修复版本。未重新执行全量在线漏洞扫描。项目许可和第三方人工复核未获批准，保留[发布限制](release.md)。Linux 与外部模型调用未运行。
- 预览包构建重新生成清单并通过对照。39 项安装依赖兼容性检查、安装后 CPU 批处理和四份制品的摘要检查通过。
