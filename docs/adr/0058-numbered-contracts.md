# 0058 · 多页采购合同的自动识别

在导入页选「自动选模板」，PDF 文字层设为自动。打开结果的「字段 → 自动分类」，点每个页码核对原件。自动合并支持以下两种有明确分页依据的合同。

- 首页有一个完整合同编号、甲乙方及合同线索，所有页的「第几页 共几页」与实际位置和文件总页数一致。页码必须全在开头或全在末尾，页首和页尾重复出现时不采用。
- 封面有采购合同标题和合同名称，正文第一页中的完整编号与封面逐字相同，甲乙方都有标识，所有页包含连续的「-第几页-」页脚。最后一页若重复采购人或供应商的盖章信息，核对名称后再连接。

![封面和正文的编号核对](../audit/evidence/phase-89/pages4.png)

出现不同单据、新合同编号、缺页信号或失败页时，这两种规则停止合并。页码只能作为关联证据，不能排除拼接或内容错误。没有可核实页码的扫描件可能提示没有匹配到模板。确认整份文件属于同一笔交易后，手动指定采购合同模板。合订的多份合同请用「单据分段」。

PDF 内嵌的独立标点仅在同一行的邻近范围内合并，并由 PDFium 重新读取整行原文。规则版本 rules/13 可识别带条款序号的大写在前的合同总金额，以及数量、单价、金额表头下与合计同一行的人民币大小写金额。两种金额各自保留原文位置。大写不明或不一致时不提供标准值。金额仍需复核。

若封面和第 2 页合同编号相同，但末页印章遮住了名称，自动分类可能仍然无法确认。此时可在「单据分段」点击「预览合为一份合同」，核对页码和原文。需要调整时点击「恢复建议分段」。确认后点击「按分段提取并新建版本」，复用已识别的文字与坐标。原版本仍然可查。

![手动确认合同分段](../audit/evidence/phase-90/cover.png)

本次自动模板目录摘要已变更。旧版本的原文与结果可以查看。旧任务若提示 TEMPLATE_CATALOG_CHANGED，请重新导入原件以使用新版规则，避免把两种规则下的结果当作同一配置的重放。

## Numbered purchase contracts

Choose automatic template selection and automatic PDF text handling. Inspect each page under Fields. A matching cover and body identifier with sequential footers, or complete page numbers and a matching total page count, can link a contract. Check for separate records before overriding the template. A new template catalog digest prevents replaying an old automatic job under different rules. Import the source again to apply the new catalog.
