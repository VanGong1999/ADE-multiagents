# ADR 0036 · 合同字段边界与真实文档评测

## 抽取与复核

采购合同规则 `rules/7` 支持“本合同总价为”、含税金额、签订时间和标签下方的独立金额或日期。上、下行沿用相同的原文截取规则。预计签约日期、空白年月日占位符和引用合同金额的比例条款不作为实际值。保留不完整的日历读数供审核。明确的同行小写数字与括号内大写各有独立引文，换算不相符或无法读取时不返回标准值。数字和大写都不能替对方补字。

复核页在缺失字段下展示最多六个相关页。排序优先同一行及同一父级下一行的金额或完整日期线索，对预付款、税率、预计日期降序处理。单击「查看上下两行」按原子 ID 和当前页重新请求前后各两行，结果最多五行。黄色标示关键词，绿色标示字面金额或日期格式。颜色只辅助定位，不表示已核实金额归属或日历有效性。返回时重新执行原搜索。只有显式选择某行或圈定缺字区域后，才允许提交补录。上下文查询不替代最终的证据收据。

## 内部评测

在获准的本机隔离环境中准备 A2 清单，核对范围、文件摘要和时限。按清单摘要排序，每类至多 100 份。仅评测合同可运行下列命令。

```sh
python tools/internal_eval.py --invoices 0 --contracts 4 --recovery
```

默认在本地 var/internal 目录新建汇总文件。每次使用独立 SQLite 数据库，忽略部署环境的数据库连接串。关闭 PDF 原生文本层，启用扫描恢复时使用 E09、250 DPI、自动语言选择。结果保留任务状态、字段可用性、冲突、证据覆盖和关键字段自动放行数，禁止用这些计数计算真实准确率。

可选参数 `--contract-labels` 指向本地人工标注 JSON。根对象按清单 SHA-256 索引。每个值是非空对象，键限于 `amount`、`sign_date`、`contract_no`、`party_a`、`party_b`、`signer`。使用字符串填写经核对的值，以 null 表示人工确认原件没有此字段，未标注的字段省略。金额使用人民币元，日期使用年月日。拒绝清单以外的标注、重复键和空白字符串。不要将模型或历史自动识别结果作为人工标签。标注、清单和文档都不能随包发布。

只有带标注的记录有 human_reference。correct 按字段类型规范化比较，strict_correct 对比人工字符串与系统返回的标准值。located_uncontested_correct 还要求来源区间与原文一致、带定位框且无字段冲突。缺失修订同样计入漏检。角色、几何框精度和关键业务风险仍需独立标注与校准。

The review context uses a fresh page-scoped lookup. Only a separate explicit selection can authorize a correction. Human reference scoring is optional, local and limited to explicitly labeled fields.
