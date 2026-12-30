# 故障矩阵 / Fault matrix (FR-35.3)

范围：离线 mock/fixture 与本项目自有的 SQLite/PostgreSQL（ADR-0006，Unix socket）。未触碰任何现网服务、GPU 作业或外部 OCR 进程。容量数字（p95/p99、吞吐）需在获批窗口内实测，本表不填；当前全部为 `null`。
Scope: offline mock/fixture plus the project-owned SQLite/PostgreSQL. No live service, GPU job or external OCR process is touched. Capacity numbers (p95/p99, throughput) require an approved measurement window and stay `null` here.

| 故障 / Fault | 期望 / Expected continuity | 证据 / Test |
|---|---|---|
| PostgreSQL 提交中断、接管与审核锁等待 | 未提交的版本和审核项回滚，旧租约失效，旧审核提交返回 409。Tesseract 两页回执接管无额外派发 | `tests/integration/test_isolated_ade_pg.py` |
| 双页乱序、单侧崩溃、派发前撤权 | 顺序合流、保存另一侧回执，撤权后不派发 | `tests/integration/test_page_pairs.py` |
| 合并跨页表格、恢复检查点或提交前撤权 / authority revoked | 后续读取或提交返回 POLICY_DENIED，无新版，失败保留已有凭据引用 | `tests/integration/test_ade_table_revocation.py` |
| 版本前移、二审及重复请求 / stale review and replay | 保留历史，旧审批失效，先到的一次决定生效或转入二审，同一请求返回原决定 | `tests/integration/test_review_continuity.py` |
| 认领或更正期间重解析 / newer revision while editing | 退出旧版待审队列，旧项只读，查看新版需重新加载证据 | `web/e2e/review-continuity.spec.ts` |
| 多页补识别中断 / interrupted page retry | 复用已落盘结果，阻止不明送达重发，继续未开始页。跨页撤权、取消、截止、错位版本、二次中断受限 | `tests/integration/test_successor_resume.py` |
| 工作进程退出 / worker process exit | 子进程于派发前或收到全部回执后退出，重新启动后 5 页均完成，仅提交一次 | `tests/integration/test_takeover_process.py` |
| 恢复过程可视化 / recovery timeline | 分别定位两次执行和原页，统计复用、发送和拒绝 | `web/e2e/attempt-recovery.spec.ts` |
| 到期与回包交错 / deadline during dispatch | 未发送、已发送和迟到结果分别冻结，租约同时过期不派发重试 | `tests/integration/test_ade_deadline.py` |
| 双引擎并行中断 / peer interruption | 两个模拟适配器各发一次，恢复只复用已存响应，单一来源保留不确定性，旧租约不能再次发布 | `tests/integration/test_wave_recovery.py` |
| 截止后申请复用 / expired reuse | 保留已有结果，阻止本次取用，未重复外发 | `tests/security/test_deepseek_ocr.py::test_deadline_fences_even_a_previously_successful_recording` |
| provider 断开（单页）/ provider disconnect on one page | 物理页保留，作业 `partial`，原因码进复核 / page kept, job partial, review reason | `tests/integration/test_page_outcomes.py::test_failed_page_makes_job_partial_with_review` |
| provider 全部超时 / all engines time out | 有界重试后失败，不无限重放 / bounded retry then failure | `tests/integration/test_page_outcomes.py::test_all_engines_failing_fails_job_after_bounded_retry` |
| provider 持续瞬时错误 / transient error storm | 熔断、半开单次试探、Retry-After 受预算约束 / breaker, half-open trial | `tests/contract/test_breaker.py` |
| 远端超时 / remote timeout | `unknown_delivery` 计费且不重发 / charged, never resent | `tests/integration/test_invocation_ledger.py::test_remote_timeout_is_unknown_delivery_charged_and_never_resent` |
| 队列压力 / queue pressure | 租户/工作区运行上限、租户轮转；准入 429 + Retry-After / caps, fair dispatch, 429 | `tests/integration/test_quotas_watchdog.py` |
| 存储压力 / storage pressure | 新任务 503 `STORAGE_PRESSURE` 可重试，已受理任务完成 / refuse new, finish admitted | `tests/integration/test_fault_matrix.py::test_storage_pressure_refuses_new_work_but_finishes_admitted` |
| 进程崩溃（9 阶段 × 3 点）/ process crash matrix | 同一终态与规范结果、单修订、无悬挂预算与调用 / same result, one revision | `tests/agent/test_crash_matrix.py` |
| DB 提交断连（前/后）/ DB disconnect around commit | 恢复后恰一次修订 / exactly one revision after recovery | `tests/integration/test_fault_matrix.py::test_db_disconnect_at_commit_recovers_once` |
| SQLite 写锁被其他连接持有 / SQLite writer lock held elsewhere | `busy_timeout` 内等待，不丢任务、恰一次修订 / waits within busy_timeout, no loss, one revision | `tests/integration/test_fault_matrix.py::test_sqlite_writer_lock_is_waited_out_not_lost` |
| 重复事件 / duplicate completion, duplicate submit | 栅栏拒绝重复完成；幂等键合并 / fenced, idempotent | `tests/integration/test_lease_fencing.py::test_duplicate_completion_is_rejected`, `tests/integration/test_idempotency.py::test_concurrent_duplicate_submissions_create_one_job` |
| 预算竞态 / reservation race | 1000 种子不超支、不误拒 / no overspend, no false rejection | `tests/agent/test_reservation_seeds.py` |
| SSE cursor 过期 / expired SSE cursor | `EVENT_CURSOR_EXPIRED`，可从快照恢复 / explicit code | `tests/contract/test_api.py::test_sse_cursor_bounds` |
| 活跃 Key 撤销 / active key revoked | 所有路由立即 401 / immediate on every route | `tests/security/test_api_keys.py::test_revocation_is_immediate_on_every_route` |
| 晚到响应 / late result after cancel or lease expiry | 被栅栏丢弃并记事件 / fenced and recorded | `tests/integration/test_cancel_and_late_result.py::test_cancel_while_running_fences_late_result`, `tests/integration/test_lease_fencing.py::test_expired_lease_is_fenced_and_retried` |
| 截止 / 无进展 / deadline, stall | `JOB_DEADLINE_EXCEEDED` / `NO_PROGRESS`，运行中尝试被栅栏 / fenced stop | `tests/integration/test_quotas_watchdog.py` |
| 任务进度断开或数据库暂时不可用 | 等待有限次重连。超过上限后手动重读。数据库恢复后核对账本、原批次任务号和版本，不另建任务 | `tests/integration/test_service_restart_pg.py` · `web/e2e/progress-recovery.spec.ts` |
| 重复签署栏的年份均残缺 | 过程页先看单独列出的签署日期，按页码检查其余位置。高清复读仍需取证，原字段保留缺值 | `tests/integration/test_isolated_date_handoff.py` |
| 均衡模式本机双引擎首读故障或内容页空读 | 查看「过程」中本页接手原因与第二路回执。故障记录保留，核对待审字段。若停用、限流或送达未知，先核对引擎与调用记录 | `tests/integration/test_local_cpu_reserve.py` |
| 手动单引擎上传中断 | 重新选择同一文件恢复未送达项，确认保留原引擎与双页并行设置 | `web/e2e/cpu-standby.cpu.ts` |
| ADE 审核详情中断 | 在同组点击「重试」。返回时取消未完成读取，重新进入后再加载证据。无须重新解析 | `web/e2e/source-detail-recovery.spec.ts` |
| ADE 获取多引擎证据中断 | 重新加载证据，核对原图与各位置。只有回执内同一物理行的完整关联才提供分组显示 | `web/e2e/table-rows.cpu.ts` |
| 审核行不属于本版或同组证据丢失 / source group mismatch | 拒绝不完整或跨版的证据回执，重新加载整组。取证与审核决定仍使用当前审核员的权限。 / Require a fresh, complete receipt for this revision and reviewer. | `tests/integration/test_source_review_route.py`, `web/e2e/source-review-flow.spec.ts`, `web/e2e/source-ocr-group.cpu.ts` |
| 批次回执丢失、旧页面、配额不足 / batch recovery | 沿用请求键核对回执。版本变化跳过，限额或回执不明暂停后续提交。仅对未确认项继续。 / Reuse request keys, skip stale jobs, pause on quota or ambiguity. | `tests/integration/test_batch_recovery_fencing.py`, `tests/integration/test_isolated_ade_pg.py::test_postgres_batch_recovery_from_two_windows`, `web/e2e/batch-receipts.spec.ts` |
| 死信与回放 / dead letter and replay | 仅代码不含 payload；仅 `trace:read`+`jobs:create` 以新 run 回放，原历史不改 / codes only, new run | `tests/integration/test_fault_matrix.py::test_dead_letters_are_coded_and_rerun_is_a_new_authorized_run`, `tests/integration/test_trace_replay.py` |

容量公式（待实测）/ Capacity formula (to be measured): `base_load = pages_per_job × arrival_jobs_per_min × observed_attempts_per_page`；允许量 = min(已批准实测, 策略上限 `concurrency.*`)。
