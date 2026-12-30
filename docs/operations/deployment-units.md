# 部署单元、信任边界与所有权 / Deployment units, trust boundaries and ownership (FR-35.1)

当前单机可选[进程监督与原地址恢复](../adr/0092-ade-supervision.md)。启用后父进程保留监听套接字，每次仅一个子进程提供 API 与后台调度。只读备库不通过就绪检查。数据库切换由运维负责。

下表列出逻辑边界。实际启动方式与运行限制以命令行及当前能力清单为准。
Confirm the active capabilities for your own runtime before deployment.

| 单元 Unit | 代码 Code | 进程/边界 Process & boundary | 拥有 Owns | 禁止 Must not | 配额 Quotas | 故障恢复 Recovery |
|---|---|---|---|---|---|---|
| API gateway | `src/omniocr/api/app.py`, `api/errors.py` | uvicorn，`omniocr serve` 默认 `127.0.0.1:0` | API key 鉴权、角色、租户作用域、幂等提交、SSE（短期 HMAC 令牌）、统一错误封套 | 解析不可信文件；持有第三方 Key；跨租户返回 403（统一 404） | 上传字节上限 `limits.max_file_bytes`；SSE `max_seconds ≤ 300` | 无状态；重启后 SSE 以 `Last-Event-ID` 或 `after_seq` 续传 |
| Identity | `identity/service.py` | 进程内库 | principal、API key（HMAC + pepper）、轮换/吊销 | 存明文 key；角色自授 | 每次请求重新校验 key 状态 | 吊销立即生效（下次请求） |
| Metadata store | `storage/models.py`, `storage/db.py`, migrations 0001–0004 | SQLite（WAL）或项目自有 PG 16（Unix socket，ADR-0006） | 20 张租户表；PG 上 RLS ENABLE+FORCE；`omniocr_app` 无 BYPASSRLS | 以缓存/对象 ID 代替 ACL | 由 profile 预算与磁盘准入限制 | 迁移可前滚；PG 数据在 `var/pg` |
| Artifact store | `storage/artifacts.py` | 本地文件系统 `var/artifacts/<tenant>/<sha[:2]>/<sha>` | 内容寻址、stage→verify→commit、目录 0700 / 文件 0400（NFR-05）、`visible`、`parent_artifact_id` 谱系、`data_class` 只收紧 | 未提交对象可读；跨租户共享 blob 路径 | `var_budget_bytes`、文件系统使用率 ≥0.97 拒绝新任务 | 读取时重算 sha256；损坏即报错不返回 |
| Parser sandbox | `intake/sandbox.py`, `intake/sandbox_worker.py` | 子进程 `python -I`，rlimit AS/CPU/FSIZE/NOFILE/CORE + wall timeout，最小环境，审计钩子拒绝 socket/子进程（容器网络命名空间与只读根未验证） | PDF 检查与渲染 | 网络、shell、继承父进程环境 | `max_pages`、`max_pixels`、内存/CPU 上限 | 超时/被杀/崩溃分类为 SANDBOX_*，不可重试的编码直接失败 |
| Work queue | `pipeline/queue.py` | DB 租约（`lease_epoch` 栅栏）、watchdog、outbox、预算账本 | 派发、重试（指数退避）、取消、迟到结果隔离 | 无界重试；无租约发布 | `max_attempts`、`default_job_cost_units` | 过期租约 → 新 attempt；迟到完成记 `node.late_result_ignored` |
| Coordinator & broker | `pipeline/runner.py`, `agent_runtime/*` | worker 线程或 CLI 进程内 | 固定计划、固定版本代理、工具账本（含 attempt）、ContextManifest | 文档/模型/用户来源的工具请求（`origin_*_has_no_authority`） | 每代理每 attempt 调用上限、预算预留 | 每次效果前重新授权；拒绝也持久化 |
| OCR providers | `engines/fixture.py`, `engines/tesseract.py` | Tesseract 为 argv 子进程，`OMP_THREAD_LIMIT=1`，超时 | 原始观测、原生分数（原始量纲） | 伪造坐标/概率 | `per_external_engine` 并发、超时 | 失败分类为 EngineError；页级 partial |
| Derivation cache | `storage/cache.py` | 进程内有界 LRU | 键含 tenant/workspace/stage/source sha/snapshot/data_class | 作为权威数据；授权前查询 | `max_entries`（默认 256） | 丢失只影响延迟；可按租户失效 |
| Egress gateway | `egress/*`, `engines/deepseek/chat.py` | 仅在获批时构造真实 transport；默认 `RefuseTransport` | 提供方注册表、`credential_ref`、样本登记、谱系判定、审计 | 发送私有/未知谱系；返回或记录 Key；跟随重定向 | 审批窗口内调用数、请求字节、图片数 | 超时记 UNKNOWN_DELIVERY 并计入额度，不自动重发 |
| Exports | `exports/service.py` | 进程内 | JSON/Markdown/CSV/evidence/zip（清单哈希） | 导出未提交修订；路径穿越 | 按 job/revision/format 幂等 | 导出物可从修订重建 |
| CLI | `cli/main.py` | 本地进程 | doctor/inspect/parse/serve/dataset/eval | 非回环或固定端口（无 A5） | `--max-steps`、`--timeout` | 退出码区分成功/拒绝/未终态 |

## 信任边界 / Trust boundaries

1. 浏览器/CLI → API：只接受 Bearer API key 或短期流令牌；租户由 key 决定，请求体中的租户字段无效。
2. API → 解析器：不可信字节只在沙箱子进程中解析。
3. Worker → 工具：每个效果经 broker 授权并写账本；文档正文、模型输出、记忆不授予权限。
4. Worker → 出站：先策略判定再 I/O；判定依据审批文件、注册表、样本哈希与谱系，而非对象标签。
5. 存储 → 读者：`visible=false` 的派生物对 API 不可见，与不存在同为 404。

## 未覆盖 / Not covered in Phase 1

- 多机部署、TLS 终止、备份恢复演练（FR-35.4，Phase 6）。
- 故障矩阵与容量测量（FR-35.3，Phase 3）。
- 删除 tombstone 链路（FR-35.2）：已实现 tombstone-before-read——`DELETE /api/v1/documents/{id}` 在一个事务内标记文档、其全部作业产物（源件、渲染、原始响应、IR、导出）并递增作业 `authorization_epoch`，随后所有读路径 404、在途 worker 被栅栏、同幂等键重放 409（`src/omniocr/intake/retention.py`，`tests/security/test_tombstone.py`）。物理清除（blob purge、留存期、法律保全）仍为 NOT_RUN，归 Phase 5 治理。
- Deletion (FR-35.2): tombstone-before-read is implemented; physical purge / retention / legal hold remain NOT_RUN (Phase 5).
