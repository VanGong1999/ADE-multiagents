# 0080 · 上传时配置正文分流 / Body-based routing

批量上传的文件名可能只是流水号。采用可选的双标签规则，复用首轮 OCR，允许同页不同文本行，禁止跨引擎或跨页拼出一条命中。任务接收时锁定模板版本和摘要。正文只能匹配既定选项，不能发布模板或授予工具权限。

合并后检查证据行，核对文档边界。仅对内置采购合同允许严格的连续页例外。首页必须有双方、签订日期与地点，每页前八行必须有唯一且相同的完整合同编号。再次出现签订地点、票据或执照特征时拦截。签章页同时有签订日期、法定代表人与统一社会信用代码时，允许忽略单独的弱执照信号。缺页、裁切和相同编号的重复附件仍需人工检查。修复可撤回选择，不能自动提升或改选。

Rules reuse first readings and pin an existing schema. A matching pair must survive transcript fusion and boundary checks. Repeated contract headers are a conservative continuity heuristic. Review the evidence before relying on extracted values. No extra OCR call or pre-OCR image classifier is involved.
