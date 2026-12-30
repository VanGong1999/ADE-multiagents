## 变更 / Change

<!-- 做了什么、为什么 / what and why -->

## 需求与范围 / Requirements and scope

- 需求 ID / IDs:
- 范围 / Scope: mock / offline_real / live (approval ref: )

## 验证 / Verification

<!-- 实际运行的命令与结果 / commands actually run and their results -->

- [ ] `make check`
- [ ] `make web-check`（改动前端时 / for web changes）
- [ ] `make supply-chain`（改动依赖时 / for dependency changes）
- [ ] 新行为有测试，缺陷有复现测试 / tests for new behaviour, a reproduction for fixes
- [ ] 追踪表按实际退出码更新 / traceability updated from real exit codes
- [ ] 无内部数据、地址、密钥 / no internal data, addresses or secrets
- [ ] 迁移含 downgrade / migrations include a downgrade
