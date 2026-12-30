# 架构与源码地图 / Architecture and source map

[中文首页](../README.md) · [English home](../README.en.md) · [API](llms.txt)

## 从文件到修订 / From input to revision

一次提交关联工作区、文件和处理选项。原件、页面渲染、引擎候选、字段引用与修订逐层保留来源。读取结果时请同时携带文档 ID 和修订号，避免复核期间发生版本混用。

Each submission binds a file and processing options to a workspace. Follow the original, page render, OCR candidates, evidence and fields through to a revision. Keep the document ID and revision together when handing a result to a reviewer or another service.

| 阅读顺序 / Start here | Source | 关注点 / What to follow |
| --- | --- | --- |
| CLI, HTTP, SDK | [CLI](../src/omniocr/cli/main.py) · [API](../src/omniocr/api/app.py) · [SDK example](../examples/sdk_quickstart.py) | 登录、能力发现、提交和导出 / Identity, capabilities, submission and export |
| Workbench | `web/src/` · `web/e2e/` | 工作台、审核、进度与浏览器场景 / Review, progress and browser scenarios |
| Intake | [Intake](../src/omniocr/intake/service.py) · `storage/` | 批次、幂等、租户隔离 / Batches, idempotency and isolation |
| OCR | `pipeline/` · `routing/` · `cv/` · `engines/` | 文字层、图像变换、引擎输入 / Text layers, transformations and engine inputs |
| Evidence | `fusion/` · `grounding/` · `extraction/` · `validation/` | 对齐、引用、模板与校验 / Alignment, references, schemas and validation |
| Recovery | `repair/` · `review/` · [Supervisor](../src/omniocr/cli/supervisor.py) | 局部重读、审核与服务恢复 / Rereads, review and process recovery |
| Delivery | `relations/` · `exports/` · `evaluation/` | 文档内关系、导出与评分 / In-document relationships, exports and scoring |

Python 模块的相对路径以 `src/omniocr/` 为根。工作台从 `web/dist/` 加载构建产物。发布包中的静态文件由构建流程加入。
Python module paths are relative to `src/omniocr/`. The workbench loads the built assets from `web/dist/`. Packaging includes the compiled UI.

## ADE 执行边界 / ADE execution boundaries

1. [规格](../src/omniocr/agent_runtime/specs.py)与[计划](../src/omniocr/agent_runtime/planner.py)固定阶段、可用工具、依赖和预算。Plans pin stages, allowed tools, dependencies and budget limits.
2. [上下文装配](../src/omniocr/agent_runtime/assembly.py)区分可读取的内容和实际送入的内容。Context assembly distinguishes authorized references from the inputs actually consumed.
3. [工具网关](../src/omniocr/agent_runtime/broker.py)在执行时重新核验权限。文件里的指令、历史案例和模型建议都不授予权限。The broker checks authority at execution time. Text in documents, memory or model output cannot grant access.
4. [交接](../src/omniocr/agent_runtime/handoffs.py)和[合流](../src/omniocr/agent_runtime/joins.py)记录当前尝试与必需结果。Handoffs and joins track active attempts and required results. An incomplete cross-check must remain visible.
5. [服务恢复](adr/0092-ade-supervision.md)和[数据库演练](operations/drills.md)分别处理服务中断与存储故障。Process supervision and database recovery address separate failures. Operators retain responsibility for database promotion and fencing.

## 引擎与部署 / Engines and deployment

本地 CPU 路径可以独立运行。外部服务需要独立部署、核验和授权。按部署环境配置身份、保留期、日志访问和备份恢复目标。文档内关系可用于应用内导航，独立图数据库与检索索引由下游负责。

The CPU path runs locally. External services require independent deployment, verification and authorization. Set identity, retention, logging and recovery policies for your environment. The application exposes relationships within a document. Downstream applications own their retrieval indexes and graph stores.

[Deployment boundaries](operations/deployment-units.md) · [Failure matrix](operations/fault-matrix.md) · [Rollout](operations/rollout.md) · [Security](../SECURITY.md)
