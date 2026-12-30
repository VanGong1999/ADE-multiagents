# 许可与供应链 / Licences and supply chain (NFR-08, FR-26.2)

`make supply-chain` 依次检查：锁文件一致（`uv lock --check`、`npm ci --dry-run`）、许可策略（`tools/sbom.py --check`）、秘密与内网地址扫描（`tools/secret_scan.py`）、漏洞扫描（`tools/vuln_scan.sh`：pip-audit 运行时 Python 树、npm audit 全部 web 树）。生成物：

- `sbom.cdx.json`：CycloneDX 1.5，含版本、purl、Python SHA-256 与 npm SHA-512；无时间戳，同一锁文件两次生成字节一致。
- `inventory.json`、`THIRD_PARTY.md`：逐包许可、运行时/开发范围与策略结论。

## 项目许可 / Project licence

项目源码使用 [MIT 许可](../../LICENSE)。第三方软件、模型、字体和业务文档的权利由各自许可及使用授权决定。/ Project code is licensed under MIT. Third-party components retain their own terms.

[WEB_NOTICES.txt](WEB_NOTICES.txt) 随两种制品附上工作台五个运行依赖的许可全文。变更锁文件后，从已锁定的 npm 安装目录调用 `tools.release_manifest.web_notices()` 更新并复核。

## 需人工审核的运行时依赖 / Runtime dependencies needing review

| 包 | 许可 | 说明 |
|---|---|---|
| certifi | MPL-2.0 | 文件级弱 copyleft；未修改分发即可，保留许可文本。 |
| psycopg / psycopg-binary | LGPL-3.0-only | 仅 `pg` extra；动态链接使用、未修改；二进制轮子附带 libpq（PostgreSQL 许可）与 OpenSSL（Apache-2.0）。 |
| pypdfium2 | (Apache-2.0 OR BSD-3-Clause) AND LicenseRef-PdfiumThirdParty | PDFium 自带第三方组件（FreeType、libjpeg-turbo、OpenJPEG、lcms2、zlib 等）各自许可，分发时随轮子保留 `LICENSES/`。 |

开发依赖 `@axe-core/playwright`、`axe-core`（MPL-2.0）只用于 Playwright 无障碍扫描，不进入构建产物或运行时。

以上为工程判断，发布前仍需法务/权利方批准（见 `docs/audit/release.md`）。
## 离线元数据核对 / Offline metadata checks

[锁定安装包记录](wheel-metadata.json)覆盖本机缺少的平台条件依赖 colorama、greenlet、tzdata 以及 Paddle 可选依赖 onnxruntime、flatbuffers、protobuf。每项注明版本、文件名、锁定摘要、METADATA 摘要和许可字段。其他 Python 包从版本匹配的开发环境读取。运行时许可未知、依赖版本不符或锁定摘要变化时，检查失败。记录代表所列安装包的声明，不涵盖其他平台二进制文件的额外条款。

在仓库根目录按文件名从 uv.lock 找到对应的官方 wheel，将六个文件放在同一个目录。运行 `python tools/sbom.py --check --verify-wheels /path/to/wheels --out var/verified-inventory` 可离线复核。脚本先核验整个文件，再读取归档元数据，不安装或运行包内代码。更新依赖时，先检查新版本许可，更新相应记录，再生成清单。预览包构建会比对重新生成的三份文件，发现过期即停止。

## 字体、模型与数据 / Fonts, models and data

源码包和 wheel 均包含项目生成的 `src/omniocr/intake/ocr_metrics.ttf`，仅为可搜索 PDF 的不可见文字层提供占位字形度量。构建脚本为 `tools/build_ocr_metrics.py`。界面使用系统字体回退。预览包不附 OCR 模型权重或本地合同原件。

## 浏览器依赖 / Web dependencies

[前端许可全文](../../web/public/assets/THIRD_PARTY.txt)随界面分发，可从工作台侧栏打开。更新依赖后先在 web 目录运行 `npm ci`，再从仓库根目录运行 `python3 web/bundle.py --notices`、`npm --prefix web run build`。构建时按锁文件检查 npm 运行时依赖的名称、版本及许可全文。遇到缺失许可文件时需要检查包内实际许可路径。

`ppocr` 选装依赖已纳入运行时 SBOM 和漏洞扫描清单。E10 在本机读取[独立校验的 ONNX 文件](../adr/0055-local-ppocr.md)，分发包不带模型。真实开发样本和识别原文不随测试或制品发布。
