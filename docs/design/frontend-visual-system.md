# 前端视觉规范与验收 / Frontend visual specification and acceptance

适用 / Applies to FR-10/14/15/22/23/30/31/32, FR-34, G19。与 企业工作台与权限 共用信息架构和角色模型。以下为施工规范与布局蓝图。/ This design specifies an original, bilingual, dense evidence workbench. It shares the tenancy and review contracts with the enterprise workbench specification.

## 1. 视觉方向和设计令牌 / Visual direction and design tokens

整体采用浅暖灰工作台、白色数据面、石墨色文字、青绿色操作色。核心视线集中在原图和当前字段。列表用有节制的分隔线、紧凑列、对齐数字和可操作的状态。只在空态或帮助示例使用公开授权素材。文档查看器使用真实合成文档或受权原件，避免装饰图、重复大标题和没有操作含义的编号、徽章与卡片。/ Use warm neutral surfaces, graphite text, and an evergreen action color. The document and current field carry visual weight. Prefer compact tables, aligned values and restrained separators. Embed no fabricated documents or success states.

| Token / 令牌 | Initial design / 设计初值 |
|---|---|
| UI typography / 界面字体 | Inter locally bundled after license review. zh-CN uses system CJK (PingFang SC / Microsoft YaHei / Noto Sans CJK SC); use system sans fallback. IBM Plex Mono or system mono for IDs, versions, JSON and field paths. Money, counters and timestamps use tabular figures. / 字体授权明确，支持系统回退，数字等宽 |
| Type scale / 字级 | 24/32 page title, 18/26 section title, 14/20 normal body, 13/18 table data, 12/16 metadata. Zoom to 200% supports reflow and readable labels. / 紧凑字号与可缩放布局 |
| Palette / 色板 | App `#F4F6F5`, surface `#FFFFFF`, source preview backdrop `#E9EEEC`, primary text `#172522`, secondary `#4F615A`, divider `#DAE3DF`, action `#08716A`, focus `#145CB8` with outline. Night mode is an optional separate token set and must pass the same contrast tests. / 深色模式另行实测 |
| Semantics / 状态 | Success with icon, green and label; needs review amber, explicit reason and accessible text; error red; disabled and unverified gray with distinct text; evidence selection blue with label. Contrast must be measured on actual component states. / 状态以文字和图标辅助颜色 |
| Sizing / 尺寸 | 4/8 px spacing scale, top bar 52–56 px, list row 34 px compact or 42 px comfortable, 44 px major controls on touch. Retain accessible pointer target spacing at compact density. Major data panels have 6–8 px radius; drawers use subtle separators and elevation. / 可切换紧凑度，移动端扩大触控 |
| Icons and motion / 图标与动效 | One consistent line icon family with descriptive text on main actions. Loading and transitions preserve focus, respect reduced motion and avoid repetitive animation. / 单一图标风格，遵循减少动效偏好 |

目标为 WCAG 2.2 AA。按普通文字 4.5:1、大文字 3:1 和有效的非文字对比检查实际组件，覆盖常态、禁用、悬浮、选中、焦点以及对象叠在浅/深原图上时的操作表现。原图叠框另提供带标签的可访问文本列表。/ Verify real surfaces and control states to WCAG 2.2 AA, with accessible textual overlay alternatives. [WCAG 2.2](https://www.w3.org/TR/WCAG22/)

## 2. 布局和导航 / Layout and navigation

**FR-34.1 原创信息架构 / Original visual hierarchy.** 全局顶栏展示工作区、面包屑、搜索或快捷跳转及标准动作。左侧导航使用任务、文档、审核、评测、管理五类，折叠态保留合适标签和可达名称。不同页面共用 Table、Status、Toolbar、EmptyState、Inspector、ConfirmDialog、EvidencePopover、CompareView、Timeline、PolicyForm、JobProgress 组件。权限由服务端路由和 API 决定。全局搜索/快捷菜单只能取当前授权的视图和对象，避免把敏感文档名、OCR 文本缓存到客户端公共存储。 / Use a shared navigation shell, components and role-aware menus. Authorization remains server-side.

### 1440×900 审核工作台布局 / Desktop workbench wireframe

```text
┌─────────────────────────────────────────────────────────────────────────────────┐
│ Workspace / Review queue / Document    Revision and status     Review · Export │
├──────────────────┬────────────────────────────────┬─────────────────────────────┤
│ Pages / Outline  │ Source page                    │ Fields  Tables  Candidates  │
│ Search, range    │ Zoom · Rotate · Overlay         │ Filter issues / Find field   │
│ 01  thumbnail    │                                │ Label | Value | Evidence      │
│ 02  thumbnail    │   The original page with       │ Selected field and diff       │
│ 03  failed       │   a selected evidence region   │ Issue, origin, review action  │
├──────────────────┴────────────────────────────────┴─────────────────────────────┤
│ Resize/collapse timeline · quality → routing → OCR → verify → review → export   │
└─────────────────────────────────────────────────────────────────────────────────┘
```

宽屏在做证据核对时保留页列表约 220–248 px、右栏 360–440 px、中间画布自适应，栏宽可拖动和键盘调整。全局导航在专注模式折叠。1440×900 的合成复杂页首屏必须同屏看到页码、主要原图区域、字段清单至少 8 行、选中行证据状态、一个主审核动作和处理阶段入口。1024px 左右页列表收纳为抽屉，中间与详情仍可交互。390px 左右用「原图 / 字段 / 过程」切换，保留当前页和选中字段，顶部状态和底部主操作可达。原图缩放及表格局部横向滚动可独立，整站布局不得溢出。 / Keep page navigation, evidence, fields and status in view on desktop. At 1024px collapse page navigation into a drawer. At narrow widths use related tabs, keeping selection and approval context.

## 3. 页面、状态与实际动作 / Surfaces, states and actions

| Entry / 入口 | Visual and behavioral contract / 视觉与交互 |
|---|---|
| Overview + document list / 总览与文档 | 头部仅保留当前范围、时间和实际动作。主展示审核/失败/积压代码、最近任务趋势和具体文档表；支持搜索、结构化筛选、存储授权书签、列显隐、排序、分页，汇总条目可下钻。零样本显示无数据，纠错率无 GT 时不展示。/ Dense list with drill-through, bounded filters, real metrics and empty scenarios. |
| Upload and job center / 导入和任务中心 | 展示文件名/体积/权限范围、预定模式、引擎能力和预算。批量导入明确父子任务选择，取消和重试在已允许状态出现。作业行分开呈现运行、质量和待审状态；用户可以从失败原因切到受权详情。/ Separate upload, progress, review and quality. Batch states, authorization and retries remain explicit. |
| Document and review / 查看器与审核 | 原图为主，页码含物理页与印刷页。字段可显示显示值、原始值、状态、定位粒度和角色来源。原图选区反查字段或校验线索。对原/增强、自动/人工和 revision 对照给准确标记。比较时同步缩放/缩略图；未验证的定位只跳页。变更前后保留可见差异、必要理由、双人审批和回滚。/ Provide two-way document evidence, scoped edits, explicit provenance and version conflict handling. |
| Pipeline and experiments / 过程与实验 | 任务时间线按页和阶段过滤，可打开 provider/变体/候选、处理耗时、分流原因、已用预算和审批引用。Benchmark Arena 采用统一表格/趋势/Pareto 图，区分全量和条件指标、真实与模拟、失败与未运行。对照每字段改进/退化。无人工标签时仅显示可核对覆盖或差异。/ Show scoped attempt evidence, release scopes, fair comparisons and unknown metrics. |
| Schema, Agent and Provider Admin / 模板、智能体及引擎 | 固定使用三栏或主从界面展示版本状态、启用范围、依赖、校验、审核和撤销。provider 列看到官方文档能力、账号已验证能力、许可、用途及告警。Key 只显示已配置/缺失/待轮换状态、代次和更新时间，绝不提供可复制真实值或任意地址。/ Show versioned controls and provide protected metadata without secrets. |

**FR-34.2 精确交互 / Evidence interaction.** 字段选中事件保存 `document_id, revision_id, page_index, locator_id`；异步缩略图或迟到请求必须检查选中 epoch。Overlay 用统一 IR 变换链，PDF.js viewport、页面缩放/旋转/DPR 与 canvas 锚点单独跟踪。右栏支持键盘快速切换字段、进入证据、上一个/下一个待审，快捷键不得在输入框或编辑状态吞键。悬浮预览也可用 focus/按钮触发。选择范围消失、切换 revision 或权限撤销时，说清原因并还原焦点。 / Keep immutable selection identity and guard stale requests. Support keyboard, touch and stable focus. Actual mapping and localization granularity remain visible.

**FR-34.3 UI 状态与安全 / States and client boundary.** 每页具备 skeleton、无记录、加载失败、部分成功、权限不足、离线或事件过期、保存中/已保存、过期版本冲突。SSE 恢复先取快照再按 event ID 去重，只订阅可见任务。保存的筛选不含 Key、客户字段原文或跨租户数据。对工作区切换、退出、撤权，清理缓存、访问中的 blob URL、内部页面状态、未授权结果和事件流。Review 的 `If-Match` 失败时展示新旧差异、保留受授权的草稿和允许的重试动作。 / Use explicit conditions, scoped caching, clean identity boundaries and optimistic concurrency.

## 4. 构建与验收 / Implementation and acceptance

**FR-34.4** 现有技术栈采用 React/TypeScript、PDF.js、共享 design tokens、按需加载渲染器和可访问组件。前端从 OpenAPI 导出或实现类型化请求，建立不含真实文档的状态故事/预览与 Playwright E2E。缩略图、正文画布、字段与日志按需加载；数据列表虚拟化或 cursor 分页并处理键盘焦点。每页规定边界、stub/fixture 到实际接口的替换条件和 fallback。 / Keep contracts consistent across web and API, and test asynchronous data loading and offline synthetic states.

**FR-34.5 / G19** release candidate 必须交付双语页面清单、组件/令牌、生产型状态、真实路径 E2E、视觉基准和可测性能证据。截图使用合成案例，视觉回归复核按截图差异而非通过截图编辑。预注册浏览器、QA 硬件、字体和数据，不用开发机单次感受给 PRD 成绩。局部内存、渲染与体验目标在下表固定条件下验证。无产品时只验文档，G19 实测保持 NOT_RUN。

| Fixture / 用例 | Required evidence / 验收证据 |
|---|---|
| 1440×900、1280×800、1024×768、390×844 × zh-CN/en | 视觉基准截图、关键路径布局无溢出/遮挡、标签易读、焦点连贯。移动端原图/字段/过程切换与复核可执行。/ Responsive snapshots and usable control states. |
| 独立合成盖章制度 / Synthetic policy with stamp and table | 上传→处理→字段→原图框→审核/版本→导出全程可见。四个坐标姿态含 90°、两个 DPR、原图/变体关键锚点与 FR-14 的回映证据对照。/ Source overlay is aligned and revisions remain visible. |
| 数据状态 / Job and field states | 刷新、授权撤销、部分页失败、SSE 断线、无几何/无置信、冲突、禁用选择、长中英文标签和导出受限。/ Cover failure states and privacy boundaries. |
| 200 页合成文档、2000 行字段/任务列表 / Long document and list | 固定 QA 环境报告渲染和滚动、请求数、内存/峰值、响应阶段及 API 延迟。加载中仅渲染可见范围和必要 overscan，页面仍可定位并退出。初始目标在温缓存下切字段至可见高亮 p95 ≤250ms，首次可用交互 ≤2.5s（不含上传与 OCR 耗时）。记录浏览器、设备、缓存条件和未达到情形。/ Measure warm selection and first-interaction targets on a preregistered environment. |
| Accessible review / 无障碍 | 自动扫描关键下钻页，手工验证仅键盘、浏览器放大、焦点恢复、对比、屏幕阅读器证据列表、非颜色状态和 reduced-motion。/ Automated as well as manual coverage. |
