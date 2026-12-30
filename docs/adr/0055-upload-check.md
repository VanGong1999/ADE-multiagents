# 0055 · 混合上传时只替换有问题的文件

第一次处理合同、收据和发票时，在本地单引擎的解析设置里点击「应用混合扫描件设置」。它会选择自动模板、开启方向检测和倾斜校正，保留逐份指定的模板和引擎。随后可继续调整。点击提交之前不会发送文件。

![批次里两个文件需要替换，另外两份可提交](../audit/evidence/phase-85/rejected.png)

1. 在导入页拖入文件。浏览器根据文件名、大小和最多 18 字节的开头内容，检查空文件、格式和扩展名是否匹配。没有读取权限时会提示检查磁盘。此检查不判断完整性，文件后半段损坏、加密或页数超限仍可能在解析时失败。
2. 有文件标为「待替换」时，可先点「提交可用文件」。可用文件保持原来的顺序。有问题的文件留在队列里，不占用识别任务。
3. 在同一行点「替换文件」，选择能打开的正确原件。比如文件内容是 PDF 而后缀为 PNG，应选原始 PDF 或真正导出为 PNG。若超过服务端大小限制，先分拆或压缩。替换后会再次检查，重新提交时使用新请求标识。只需处理一部分时，也可直接移除该行。
4. 重新提交只处理尚未成功上传的文件。网络应答丢失时，保持文件和选项不变并重试，会沿用原请求标识。已上传的文件保持原任务，避免重复处理。

## Mixed uploads

Apply mixed scan settings to enable automatic template selection, orientation and deskew. Check each row before submitting. A local header check identifies empty or mislabeled files. Submit the valid files first and replace any rejected files in place. The server still validates the original bytes. A matching header does not guarantee successful decoding.
