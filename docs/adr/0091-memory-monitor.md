# ADR 0091 · 进程内存监控依赖

Office 转换器仅在 macOS 启用。MinerU CPU 适配器则在主应用进程中导入 psutil，监控独立推理进程的常驻内存，不能只在模型环境中安装。将 psutil 保留为应用运行依赖，去除平台限定。版本和资源上限均不变。依赖缺失时不允许跳过内存监控。

The host process monitors the MinerU worker. Keep psutil in the host environment even when inference runs in a separate virtual environment.
