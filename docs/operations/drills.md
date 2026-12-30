# 演练与回退手册 / Drills and rollback runbook (FR-25.3, FR-35.4, NFR-07)

所有演练在隔离的 `var/`、合成数据和本地配置的 PG（Unix socket `var/pg/sock`）上执行；不接触现网端口、GPU 作业或生产数据。生产 RPO/RTO 由运维批准后填写，未验证不宣称。

| 演练 / Drill | 入口 / Entry | 测试 / Test | 期望 / Expectation |
|---|---|---|---|
| 工作进程持租约死亡 | 队列、watchdog、`GET /api/v1/metrics` | `tests/integration/test_ops_drills.py` | 积压期间 `queue_watermark` 告警可见；租约过期后 watchdog 重新排队；每个作业恰好一个 revision；死进程迟到提交被栅栏拒绝（`LateResult`）；排空后告警清除。 |
| DB 断连、磁盘压力、死信 | API、队列 | `tests/integration/test_fault_matrix.py` | 恢复一次、不重复提交；存储压力拒新作业但完成已受理作业；死信带错误码，重跑为新授权运行。 |
| 恶意输入 | 上传、沙箱 | `tests/security/test_malicious_inputs.py` | 像素炸弹 `IMAGE_TOO_LARGE`、主动内容只报告不执行，作业失败不重试。 |
| 迁移前后版本 | `build_context` → `migrate` | `tests/integration/test_migration_skew.py` | 回退一步再升级结果不变；全链可降到空库再升；DB 比代码新时拒绝启动（`SCHEMA_AHEAD`）且不改库。SQLite 与 PG 均执行。 |
| 备份恢复 | SQLite 快照、独立删除账本 | `tests/integration/test_snapshot_recovery.py`、`tests/integration/test_lifecycle.py::test_restore_drill_reapplies_ledger_before_ready` | 恢复旧备份后先重放删除账本，就绪前返回 `RESTORE_LEDGER_PENDING`；恢复后结果与原始一致。 |
| 漂移收缩 | verify/repair 阶段 | `tests/integration/test_drift_fallback.py` | 见 `rollout.md`。 |

## SQLite 备份与恢复 / SQLite backup and restore

适用于当前版本的单机 SQLite 工作区。先将实例摘流，等任务终结，再停止这个工作区的写入、清理和后台调度。确认没有配置 `OMNIOCR_DSN`。恢复使用本地账本路径，不能设置 `OMNIOCR_DELETION_LEDGER`。共享识别服务无需变更。

1. 单独保管持续更新的删除账本，默认路径为 `$SOURCE/ledger/deletions.jsonl`。只有确认是**从未删除过任何文档或记忆**的新实例时，才可预先用下列命令初始化空文件。遗失账本时停止恢复，不能补一个空文件代替。
2. 在受保护的存储上指定源目录 `SOURCE`、全新的备份目录 `ARCHIVE` 和恢复目录 `RESTORED`。三个目录互不嵌套。备份含原件、保留期内的文件、身份数据和审核内容，应使用与原件相同的加密、访问和到期销毁策略。单独托管 CLI 密钥和运行配置。
3. 记录备份回执中的 `manifest_sha256` 到独立可信位置。校验与恢复时从该位置取回 `PIN`，不要从待校验文件临时生成。使用本实例**最新**的独立账本作为 `LATEST`，禁止只拿备份当天的副本。

```bash
umask 077
# Optional only for a new workspace with no deletions
mkdir -p "$SOURCE/ledger"
(set -C && : > "$SOURCE/ledger/deletions.jsonl")
```

```bash
omniocr lifecycle backup --var "$SOURCE" --out "$ARCHIVE"
# Supply PIN from the independently stored backup receipt
omniocr lifecycle verify-backup --snapshot "$ARCHIVE" --sha256 "$PIN"
omniocr lifecycle restore --snapshot "$ARCHIVE" --sha256 "$PIN" \
  --ledger "$LATEST" --var "$RESTORED"
omniocr lifecycle status --var "$RESTORED"
```

每一步仅在上一条命令退出码为 0 后执行。错误码 6 代表拒绝，检查返回的 `error`。现有目标目录不会被覆盖。恢复命令会在私有临时目录中校验数据库与文件，重放删除，再检查剩余文件后才交付新目录。恢复后默认使用新目录下的账本，切换时须让独立保管流程跟随它，并停用旧写入端。发生异常时保留原实例与独立账本，隔离失败目录并重新核对来源。

**开流前另行核对**备份之后的权限撤销、会话和密钥轮换、保全变更及业务写入。抽查未删除文件的审核与导出，确认已删文档返回 404，检查 `/api/v1/health/ready`。账本链仅能检测相对数据库水位的缺失或分叉，无法自行证明操作员提供的是最新副本。旧版本未记录的保留期删除须单独对账。每份过期备份均须按保留策略销毁，恢复不会改写归档。

Drain and stop writes for the selected local workspace. Use a trusted manifest digest and the latest independently retained deletion ledger. An empty ledger is only valid for a workspace with no deletion history. Validate identity revocations, holds and later business changes offline before switching traffic. Secure and expire the archive as sensitive data. Do not mix writers or replay new entries with an older binary.

## 版本回退流程 / Release rollback procedure

1. 升级前完成上面的备份、校验与隔离恢复演练。PostgreSQL 另走运维批准的数据库及对象存储备份流程，独立保存账本。
2. 记录升级前后数据库版本及账本格式。数据库版本超前时程序拒绝启动。含 `tombstone` 事件的账本禁止交给旧版处理，数据库降级不能解决账本不兼容。
3. 回退时先暂停写入。在隔离目录用兼容版本恢复、核对新增业务数据并完成抽查。若无法证明兼容性，保留隔离，避免旧版本读取新数据。
4. 留存回退原因、批准人、备份摘要、恢复时长和就绪结果。

## 未覆盖 / Not covered

可在隔离的 PostgreSQL 环境演练流复制与主备切换。多机部署、网络分区、目标集群选举与生产 RPO/RTO 尚待目标环境演练和签收。

## ADE 事务中断与识别接管 / Private PostgreSQL recovery

在源码检出目录使用本地安装的 PostgreSQL 16 和开发环境。将 `TMPDIR` 指向本项目短路径下的私有目录。脚本在其中新建独立集群，禁用 TCP，只使用自己的 Unix socket，忽略已有数据库环境变量。没有二进制或路径超长时会退出。禁止把中断命令改为针对现有集群执行。

- `python tools/check_isolated_postgres.py --suite recovery` 使用模拟引擎。可附加 `--case publication`、`--case takeover` 或 `--case handoff` 只演练其中一项。
- `python tools/check_isolated_postgres.py --suite recovery --case batch` 让两个窗口同时恢复同一取消任务。使用相同的请求键时应收到 202 和 200，使用不同的键时应收到 202 和 409。两种情况下均只新增一项。用浏览器演练时在批次页点「继续处理」，核对回执中的任务编号与批次历史。若另一个任务已接管，先看最新过程。
- `python tools/check_isolated_postgres.py --suite recovery --case local_cpu` 另需本机 Tesseract 和中英文语言包。新建两页发票，回执持久化后立即中断临时数据库，重建应用并触发过期租约接管。应只调用两次识别，发布一个版本，账本无重复扣费或悬挂预留。

- `python tools/check_isolated_postgres.py --suite recovery --case joint` 使用 Tesseract 和中英文语言包。让两份生成发票在真实服务进程中执行，阻塞识别提交，停临时数据库并终止本次启动的进程。重启后让 60 秒租约自然过期。确认原批次仍为两个任务，三页各有一次识别发送，每份一个版本，复用原回执，账本结清。
- `python tools/check_isolated_postgres.py --suite recovery --case watermark` 在服务进程未重启时演练数据库恢复后水位落后及链头不符。核对暂停、重放和删除结果。
- `python tools/check_isolated_postgres.py --suite recovery --case stream` 在事件订阅期间中断临时数据库。核对存活状态、流内错误、回放序号和恢复订阅。不要记录令牌或完整事件地址。

- `python tools/check_isolated_postgres.py --suite recovery --case failover` 需要项目 PG 目录内的 `pg_basebackup`、本机 Tesseract 和中英文语言包。命令在自己的临时集群启用本地复制，创建物理备库，核对回放位置后停止原主库。依次验证只读 503、监督进程原地址拉起、备库提升与原识别回执复用。仅测试程序有切换权限。操作顺序与边界见[监督模式](../adr/0092-ade-supervision.md)。

结束时检查临时集群已删除。联合中断使用实际租约时钟，较早的单项演练可以注入过期。各项耗时均不代表生产恢复目标。服务恢复后按原任务号读取状态，先核对就绪接口和原始回执。送达未知时不得重新上传以绕过原记录。
