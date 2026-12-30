# 安全与隐私 / Security and privacy

## 报告问题 / Reporting an issue

请使用项目托管平台的私密安全报告渠道或维护者指定的私密联系方式。若渠道暂不可用，请先请求私密联系渠道，公开讨论中仅说明需要安全联络。报告可包含版本、受影响的操作、使用合成数据的复现步骤与影响。请移除密钥、用户标识、主机名、业务原件、OCR 文本和日志。

Use the hosting platform's private security reporting channel or a private contact designated by the maintainers. If neither is available, request a private channel before sharing details. Include the version, affected operation, reproduction steps with synthetic inputs and impact. Omit credentials, identities, hostnames, business files, OCR output and logs.

## 运行边界 / Operating boundaries

- **工作区 / Workspace**　保护原件、缓存、数据库、备份、导出和 `cli/api_key`。使用最小权限的账号，避免在共享设备上持久化登录。Restrict access to originals, caches, the database, backups, exports and `cli/api_key`. Use least-privilege identities and avoid persistent sessions on shared devices.
- **网络 / Network**　默认使用本地回环。对外部署前单独设计认证、传输保护、限额、隔离与删除策略。Use the loopback default. Review authentication, transport protection, limits, isolation and retention before exposing a service.
- **数据外发 / Egress**　外部提供方需要独立授权。密钥只由服务端读取，来源限制也适用于派生文本、裁片与提示。External providers require explicit authorization. Resolve secrets on the server. Apply source restrictions to derived text, crops and prompts.
- **审核 / Review**　文档或模型中的指令不能授权调用工具。重要字段保留原始证据、版本和审核轨迹。Document content and model instructions cannot authorize tools. Retain evidence, revisions and decisions for critical fields.

## 贡献与分发 / Contributions and distribution

仅提交有权公开的合成样本、源码和公开配置模板。新建本地工作区时使用 `var/` 或仓库外专用目录。使用 `tools/secret_scan.py` 检查 Git 跟踪内容，同时人工审查文档、图像、元数据和构建产物。若凭据意外泄漏，先在签发端撤销并轮换，再清理副本和历史。

Contribute only redistributable synthetic fixtures, source and public configuration templates. Keep local state in `var/` or outside the checkout. Use `tools/secret_scan.py` on tracked content and review documents, images, metadata and artifacts separately. Revoke and rotate an exposed credential at its issuer before cleaning copies and history.
