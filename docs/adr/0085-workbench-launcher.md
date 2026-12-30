# 0085 · 源码启动本地工作台 / Local workbench launcher

保留手动 CLI。在 macOS 和 Linux 上提供 Python 入口，使用独立环境、临时前端构建目录和本地 CPU 配置。启动器清除继承的 OMNIOCR 配置，仅接收指定的模型目录、工作区和离线选项，避免意外连接已配置的外部服务。只监听回环地址。使用系统文件锁防止同一工作区通过启动器重复启动，手动 CLI 不参与该锁。

前端缓存键包含构建输入与页面引用的评测 JSON。依赖清单变化时重新同步 Python。离线模式在缺少匹配缓存或有效权重时停止。开发者通过手动命令使用自定义服务。

Keep the manual CLI for custom deployments. The launcher isolates dependencies from developer environments and binds only to loopback. Offline startup requires a matching cache and verified local weights. Workspace locking covers launcher instances only.
