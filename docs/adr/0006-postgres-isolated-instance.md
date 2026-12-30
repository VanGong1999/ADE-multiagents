# 0006 — 项目独占 PostgreSQL 实例 / Project-owned PostgreSQL instance

2026-12-10 · Accepted (用户：“直接按照可以上线的最终标准来”)。

- 二进制：用户级 PG 16，安装于 `.tools/pg`（不使用系统包、共享 docker）。
- 数据：`var/pg`，`listen_addresses=''`，仅 Unix socket（`var/pg/sock`），不占 TCP 端口。
- 角色：`omniocr_owner`（迁移）与 `omniocr_app`（运行时，NOSUPERUSER NOBYPASSRLS）。
- 租户隔离：所有租户表启用并 FORCE RLS，策略 `tenant_id = current_setting('app.tenant_id')`；每个事务 `SET LOCAL app.tenant_id`。
- 管理脚本：`ops/pg/pg_ctl.sh {init,start,stop,status}`；测试通过环境变量 `OMNIOCR_PG_DSN` 启用 `-m pg`。
- 若二进制获取不可行，记录 BLOCKED 并请示，不退回共享服务。

## Phase 34 · 可重复的临时 PostgreSQL 回归

`python tools/check_isolated_postgres.py` 使用仓库下已有的 PostgreSQL 16 二进制和控制脚本。每次在私有临时目录中放置控制脚本副本，让其相对路径指向独立数据目录和 Unix socket。子进程移除继承的 PG 与 OMNIOCR 配置，只接受本次生成的本地 DSN。执行 `pg and not live` 标记的测试后停止临时实例并清理目录。脚本不访问或复用 `var/pg`，不需要 TCP、共享数据库或系统包变更。本机缺少对应二进制时直接报错。

测试进程收到 SIGTERM 时触发退出清理。亦可通过 `--suite contract`、`--suite integration`、`--suite agent`、`--suite security` 分组验证，四组各自创建并销毁测试库。不要把中断前的进度点计入通过数。

## Phase 87 · 本机 PostgreSQL 16 的隔离测试

若已经安装 PostgreSQL 16，可以只指定二进制目录。以下示例适用于安装目录为 /opt/homebrew 的 Apple Silicon Mac。无需启用 Homebrew 服务，也无需指定数据库密码或连接地址。

```sh
.venv/bin/python tools/check_isolated_postgres.py --bin-dir /opt/homebrew/opt/postgresql@16/bin
```

工具核对主版本后，在新的私有临时目录里初始化数据、配置和 Unix socket。它不会连接正在运行的 PostgreSQL。控制脚本不加载 psql 的个人启动配置。测试进程忽略继承的 PG 和 OMNIOCR 环境变量。结束后停掉本次实例并移除临时目录。单项测试基于连接 URL 的数据库名字段选择独立随机数据库，避免依赖原数据库名或查询参数顺序。不要直接向测试夹具传入生产数据库连接。

Supply an existing PostgreSQL 16 bin directory to run the suite without starting or modifying a shared server. The controller creates a private, temporary cluster with no TCP listener and cleans it up after the run.
