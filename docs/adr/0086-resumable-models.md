# 0086 · 可恢复的模型安装 / Resumable model installation

原安装器先校验临时文件，再复制到正式路径。复制中断会留下损坏的正式文件。新安装器只在指定模型目录写入以预期摘要区分的隐藏临时文件。每次安装逐个文件处理，以 64 KiB 分块，按固定字节数限制传输。对临时文件加锁并拒绝符号链接和多重硬链接。已有正式文件只读，损坏时由使用者移走。

重试从已有偏移请求剩余内容。仅接受区间与总长度完全匹配的 206，或从头开始的完整 200。收到完整文件后重新计算 SHA-256。通过后使用同目录硬链接并移除临时名称。缺少硬链接的移动文件系统使用同目录重命名。使用受信任的本地模型目录，避免安装期间通过其他工具修改目标目录，特别是重命名回退无法排除外部写入竞争。

The installer streams pinned assets into locked sibling files. Retries validate the returned byte range and verify the complete digest before publication. The local-only check never creates directories or an HTTP client. This applies to the two built-in weight manifests. Third-party model servers manage their own downloads.
