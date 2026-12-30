# Phase 188 · 短收据与分段确认

[设计决定](../adr/0106-short-receipts.md) · [合成图片实测](evidence/phase-188/batch.json) · [安装验证](evidence/phase-188/package.json)

复用 [Phase 187](phase-187.md) 的原始 PNG 和两页 TIFF，增加三个对照。macOS CPU 离线运行 E04，五个文件共六页，全部导出包通过 verify-export。CLI 退出码 0，仍有两个 partial，分别等待分段确认和人工选模板。

| 输入 | 原结果 | 新结果 |
| --- | --- | --- |
| PNG，Total 350.00 | NO_SIGNAL | 选中收据，保留 350.00，币种为空 |
| 两页 TIFF | NO_SIGNAL | 两页均识别为收据，等待确认分段 |
| PNG，Total CNY 490.00 | 新增 | 保留原文，币种 CNY |
| PNG，Total USD 620.00 | 新增 | 原文保留 USD，提示币种与模板冲突，单位为空 |
| PNG，只有 Subtotal 550.00 | 新增 | NO_SIGNAL，未填总计 |

Chrome 实测单张收据的中英文提示和原文定位。多页 TIFF 确认两段后分别显示 150.00 和 250.00。核对新版本引用页、定位框和原图引用，确认复用原图，仅运行提取、验证、完成三个阶段。所有短收据缺少完整复算输入，均保留原始读数并暂停采用。以上是合成样本，不推断真实准确率。

- 先行用例 12 失败、10 通过，修改后全部通过。后端定向回归 385 通过、16 未选，另有新增的跨页收据集成用例 1 通过。警告来自 Starlette 测试客户端。
- 前端 113 通过，生产构建、Ruff、格式、mypy、资源核对、双构建和隔离安装通过。
- mock 与 offline_real 使用合成数据。authorized_live 和 Linux 未运行。
