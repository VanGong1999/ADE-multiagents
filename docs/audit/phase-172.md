# Phase 172 · 内存监控与 macOS 启动验证

此前 CI 的 4 个 Office 测试缺少 psutil。复核源码发现 MinerU 在主进程也使用该依赖。[保留进程监控](../adr/0091-memory-monitor.md)，将运行依赖与锁文件对齐并更新 SBOM。未修改模型、内存阈值或 Office 平台限制。

- macOS 独立开发环境在锁定依赖下运行 Office、MinerU 内存和输出测试，26 项通过。3 项需要模型配置的推理测试跳过。未重新测量 OCR 准确率。
- [安装验证](evidence/phase-172/package.json)通过。检查 wheel 的 Requires-Dist 包含无平台限制的 psutil，独立安装后 39 项依赖兼容。使用本机启动脚本副本和临时工作区启动 CPU 工作台，SSD 权重校验通过，随机回环端口返回 HTTP 200，入口 HTML 与编译产物逐字节一致。随后已停止临时服务。
- 服务器验证延后。GitHub Actions 上一提交因账户账单或额度未启动。外部推理 NOT_RUN，项目许可、漏洞审计和独立人工评测仍待解决。
