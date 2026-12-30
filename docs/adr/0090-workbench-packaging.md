# ADR 0090 · 分发包必须带有对应版本的工作台

直接从 Git 构建 wheel 时，未跟踪的 web/dist 可能为空。开发安装仍允许先安装 Python 依赖。其他 Hatch 构建先核对 Vite 构建记录、入口脚本与样式、界面源文件、引用的评测 JSON 和产物清单。校验在源码包内也执行，防止遗漏编译所需文件。

记录只用于发现过期或不完整的本地构建，不能证明发布者身份。CI 从干净源码重建，比较两条构建路径的 wheel 字节，核对每个界面文件并在隔离安装后登录、解析和导出。漏洞扫描独立执行，任一失败仍阻止正式发布。

Editable installs can precede the web build. Distribution builds require matching inputs and outputs. The digest is a freshness check, not a signature.
