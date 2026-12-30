# 0045 · 项目专用输出目录 / Per-project local output

在项目根目录使用已安装本项目的 Python 环境。以下入口适用于本地普通用户。

```bash
python tools/local_ocr.py workspace init
python tools/local_ocr.py parse a.pdf b.pdf --template purchase_contract --languages chi_sim
python tools/local_ocr.py serve --profile cpu
```

启动器在仓库的父目录创建私有的 `OmniOCR-output`，要求当前账号所有、权限 0700、无软链接。数据库和服务端凭据保存在 `workspace/`，批量解析每次创建独立的 `runs/batch-*/`，每份文档分别导出 `result.json` 和 `export.zip`。工作台上传和处理结果存放在该工作区。浏览器下载位置仍由用户浏览器管理。临时文件使用 `scratch/`，缓存使用 `cache/`。原始输入保持原位。

停止本地任务和工作台后，可按需清理临时文件及缓存。删除工作区会同时丢失本地上传副本、审核历史、数据库和密钥，删除批次目录会丢失导出。不要将该目录加入版本控制或上传到 CI。普通 CLI 及其他项目沿用原来的配置。

## 本项目的 GLM-OCR 清单

在此启动器中，`--out` 和 `--glm-scope` 传入同一个新清单名，文件位于 `OmniOCR-output/scopes/<清单名>/`。授权端口仅由操作员从已核实的配置提供。不要删除有效期内的调用账本。普通 CLI 仍使用路径参数。

```bash
python tools/local_ocr.py glm-scope a.pdf --page 0 --dpi 250 --price-bands --port "$OMNIOCR_GLM_PORT" --out review-01
python tools/local_ocr.py serve --profile authorized-existing --glm-scope review-01
```

## 共享 OCR 服务

不改服务进程、启动账号、系统环境变量或服务端保存路径。MinerU 的 file_parse 会在共享文件系统创建结果树，目录由发起请求的 ADE 客户端指定。只有运维在本项目的授权记录中核实直接写盘的非 root 账号与 ADE 相同，且客户端校验通过，ADE 才能调用该接口。不能确认时保持停用。不要为通过检查更改共享服务。

`mineru_direct_writer_uid` 是本项目服务端授权记录中的整数，表示已经独立核实写盘账号和监听账号一致、直接写入相同文件系统且没有代理或其他账号的写盘进程。不能从上传参数提供。客户端在注册、预留和发送前校验目录及 IPv4 回环监听账号。单靠监听账号无法证明后台实际写入账号，未知部署不适用。拒绝时返回 `MINERU_OUTPUT_OWNERSHIP_UNVERIFIED`。已预留后发现变化会触发原有停用开关。可继续使用 CPU 或独立的 GLM 授权。

## Scope

The opt-in launcher sets process-local paths only. Shared services and other clients keep their configuration. The normal CLI retains its previous storage defaults. The ADE MinerU adapters reject unverified output ownership before sending. Existing deployments with a privileged writer must stay disconnected from ADE. Do not change a shared service to satisfy this check.
