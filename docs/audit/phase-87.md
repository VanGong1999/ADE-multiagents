# Phase 87 · 在 macOS 上验证 PostgreSQL 16

2026-12-20，使用本机已有的 PostgreSQL 16.12 和临时数据目录。只允许 Unix socket，本次没有访问已有数据库。测试退出后确认临时集群目录已清理。

```sh
python tools/check_isolated_postgres.py --bin-dir /opt/homebrew/opt/postgresql@16/bin
python tools/check_isolated_postgres.py --bin-dir /opt/homebrew/opt/postgresql@16/bin --suite contract
```

完整的 PostgreSQL 选择集通过 111 项，跳过 1 项。跳过的是 SQLite 参数对应的 PostgreSQL 行级安全用例，PostgreSQL 参数实际运行。随后单独复验契约通过 6 项。测试收集的其他用例未计入结果。隔离脚本禁用了主机认证和 psql 启动配置，测试初始化异常时也会尝试回收临时数据库。参见[隔离方案](../adr/0006-postgres-isolated-instance.md)和[执行记录](phase-87.json)。未验证外部服务或生产数据库。
