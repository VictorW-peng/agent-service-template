# 04: 跨工具联用与双库恢复

Status: ready-for-agent

Blocked by: 02 结构化终稿全流程、03 四类工具结果统一筛选

## 交付目标

业务应用在同一次运行内组合不同来源的工具，交付可归档的结构化终稿。重启后用户仍能查询、补读和继续追问。已完成的业务操作不会因恢复而再次执行，未完成的结果不会被误用。

## 分工与接口

由 04 实施者负责验证 02 和 03 在同一次运行中的联动行为。先核对 `RunToolBinding`、`RunToolkit` 和 `Attempt` 对内部输出工具与业务工具的分派，确认两条线都沿用 01 的历史规则。再扩展已有进程重启验证，实际运行两种存储并记录差异。联合用例必须同时经过 02 的终稿和回调流程、03 的工具结果处理流程。

联合用例只在隔离测试应用中注册临时类型、工具与回调。无需示例应用、正式业务写入、额外前端页面或真实模型。默认助手不依赖测试定义。

**规格依据**　[用户故事 6–7、9–20、22–26](../spec.md#user-stories) · [验收清单](../spec.md#验收清单)

**设计依据**　[1.2 归属与依赖](../design.md#12-文件归属与依赖) · [4 存储与历史兼容](../design.md#4-持久化与历史兼容) · [5 结构化运行](../design.md#5-一次结构化运行如何交付) · [6 工具结果处理](../design.md#6-一次工具调用如何生成两份结果) · [7.1 验收覆盖](../design.md#71-用户故事决策和可观察结果) · [7.3 验证顺序](../design.md#73-实施时的验证顺序)

## 验收

- [x] **C08 · 联合交付**　通过一次运行组合本地或直连工具与 MCP 工具，另组用例覆盖其余接入方式。使用已知总数的测试记录，核对模型所用统计值覆盖全部获准记录，公开详情仅含选定明细，回调与查询取得同一合法终稿。分清两侧工具结果和正式终稿，内部输出调用不可见。
- [x] **A08、A09、I02 · 故障窗口**　保留原有中断用例，另在成功交付后、候选已保存且必要回调未完成、工具已开始但尚未公开结果时分别终止测试进程。重启后核对成功对象可读、未确认运行标记中断、追问起点正确，模型、工具和归档无自动重放。
- [x] **B03 · SQLite**　不设置 `STORE_TEST_POSTGRESQL_URL`，在同一新格式工作区和应用身份下实际执行保存、进程重启及故障窗口。逐次对照文本与结构化运行详情、会话历史、补读事件、追问输入和执行次数。确认实际使用 SQLite。
- [x] **B04 · PostgreSQL**　将 `STORE_TEST_POSTGRESQL_URL` 指向已获准且已迁移的专用 PostgreSQL 测试库，独立运行相同场景，记录实际后端和结果，对照 B03。缺少测试库时保持未勾选并说明原因，不以其他存储或模拟结果代替。
- [x] **B01、B02、I03 · 追问和回放**　重启后变更类型与筛选规则，核对已交付对象和公开工具结果原样可读，追问只使用上次成功的模型可见内容。重试按当前规则重新授权，类型下线仍能查询。实时、补读、历史和恢复数据无被排除的字段。
- [x] **A10、I05 · 默认助手回归**　脱离测试业务应用和示例目录启动默认助手，输出类型为空，无新增示例工具、回调、业务表、业务写入和部署依赖。对话与追问仍可用，导入约束检查通过。
- [x] **I01、I04 · 整体验收**　核对锁定 AgentScope 版本的原生校验与工具授权回归、存储迁移和旧记录兼容结果。运行完整后端测试，按规格逐项核对 22 项行为验收及设计的 5 项内部检查。仅凭前置工单状态不能判定通过。

## 验证记录

验收日期：2026-12-19；实施：impl-04；分支 `ticket/04-integrated-results-and-recovery`；集成分支 tip 与基线 `d2a32b5`（收尾前确认未前进）。环境：Windows；Python 3.13.9；uv 0.9.26；`uv run --locked` 锁定 AgentScope 2.0.12、Pydantic 2.14.4；SQLite 文件存储格式 2；获准专用 PostgreSQL 15.0.17 测试库。连接凭据不记录。真实模型联调未执行（规格补充项）。

实际命令与结果（在 `backend/`）：

- `uv run --locked python -m unittest discover -s tests` → `Ran 413 tests in 314.299s`，`OK (skipped=6)`（未设置 `STORE_TEST_POSTGRESQL_URL`，仅既有 PostgreSQL 条件用例跳过）
- `uv run --locked python -m unittest discover -s tests -p test_integrated_results.py` → `Ran 2 tests`，OK。
- `uv run --locked python tests/check_restart.py`（不设置 `STORE_TEST_POSTGRESQL_URL`）→ 8 窗口逐次输出 `sqlite` 并 `PASS`（原 `accepted`/`partial`/`preview`/`sdk-saved`/`committed`，新增 `delivered`/`candidate`/`filtered`）。
- PostgreSQL（设置 `STORE_TEST_POSTGRESQL_URL` 为主仓库 `.env` 的 `POSTGRESQL_DATABASE_URL` 值，不输出该值）：`uv run --locked python -m app.migrate` → 退出 0；查询确认 `agent_app.alembic_version = 0004_run_results`、`agentscope.alembic_version = 0005_voice_profiles`、`server_version_num=150017`，`agent_app.t_run.output_type text`、`structured_output jsonb` 均可空。`test_store_postgres.py` → 4 tests OK（69.640s）；`test_storage_startup.py` → 8 tests OK（76.009s）；`test_business_database.py` → 6 tests OK（17.672s，含临时业务 schema 迁移）；`uv run --locked python tests/check_restart.py` → 8 窗口（accepted、partial、preview、sdk-saved、committed、delivered、candidate、filtered）全部输出 `postgresql` 并 `PASS`（exit 0，分批/并行实际执行）。

逐项记录：

### C08 · 联合交付（通过）

新增 `backend/tests/framework/test_integrated_results.py`，均走真实 AgentScope 流式服务、工具分派、持久化与 HTTP 查询：

- `StructuredToolIntegrationTests.test_structured_run_combines_local_and_nacos_mcp_tools`：同一次结构化运行并发调用本地 `local_records` 与 Nacos MCP `read`；12 条已知记录，模型请求中出现两份全量统计（`"total":12`、`"high":4`、`"checksum":78`），请求消息不含私有标记；公开 `tool.finished`/运行详情仅含选定明细：本地 `{"items":[{"id":11,"level":"low"},{"id":12,"level":"high"}]}`、MCP `{"items":[{"id":12}]}`；`after_result`、`GET /api/runs/{id}`、会话查询得到同一 `{"total":12,"high":4,"note":"aggregate-complete"}`；无 `tool.output`、无 `GenerateStructuredOutput`/校验文本、`/api/app` 的公开工具不含内部工具。
- `StructuredToolIntegrationTests.test_structured_run_combines_direct_and_static_mcp_tools`：同一次结构化运行组合 `@direct_tool` `direct_records` 与静态 MCP `read`，同样核对全量统计（两个 `checksum:78`）、公开仅 id 11/12（或 12）、同一终稿、内部过程不可见，覆盖其余接入方式。

未发现需要修改产品代码的 02/03 联用汇合缺陷；联用测试 + 全量回归通过。

### A08、A09、I02 · 故障窗口（通过）

`backend/tests/check_restart.py` 保留原 5 窗口，新增 3 个真实进程硬停窗口；每窗口依次执行创建、first-restart、second-restart，并比较调用记录（`calls`）与停机前一致：

- `delivered`：重试成功交付带筛选工具结果的结构化终稿后硬停。重启后 `status=completed`、终稿与公开工具输出原样、`context_head_run_id=rid`；全量 SSE 回读事件与停机前逐条相等；追问模型请求含一份“上一轮结构化结果”、无内部工具/私有标记。
- `candidate`：`after_result` 已进入并阻塞（只记录 `callback-started:rid`，无 `archive:rid`），候选经 stage_output 已保存但公开仍 `running`/`structured_output=null`。重启后 `status=interrupted`、对象为 null、`context_head_run_id` 仍为上一成功 `head`、无候选标记；无回调、模型、工具重放。
- `filtered`：启用规则的 `records` 工具已开始但结果未收齐/未发布（只看到 `tool.started` 记录，运行 `running`，无 output/output_status）。重启后 `status=interrupted`、工具 `status=unknown`、`output_status`/`output` 为 null、追问起点仍为 `head`，会话/事件/详情均无 `excluded-private-restart-marker`，调用次数不变。
- 旧 5 窗口保持原断言并通过；所有窗口重启后均经 SSE 回读整段会话（按 session cursor 分页接续），两次重启的事件序列一致，逐个 `run.ended` 状态正确。

### B03 · SQLite（通过）

不设置 `STORE_TEST_POSTGRESQL_URL` 时 `check_restart.py` 每个阶段的输出均为 `sqlite`，8 窗口全 PASS；覆盖文本/结构化终稿、两侧工具结果、历史、补读、追问、中断，无重放。`test_sqlite_storage.py` 7 项（格式 2 创建/同格式重启/旧格式原样保留）随全量通过。

### B04 · PostgreSQL（通过）

同一 worktree、同一获准 PostgreSQL 专用测试库上按相同命令独立补跑 `uv run --locked python tests/check_restart.py`：8 窗口（accepted、partial、preview、sdk-saved、committed、delivered、candidate、filtered）全部实际输出 `postgresql` 并 `PASS`（exit 0，分批/并行执行）。各窗口同样核对详情、会话、SSE 回读（含 cursor 接续）、追问、调用次数与无模型/工具/归档重放；结果与 B03 一致。

### B01、B02、I03 · 追问和回放（通过）

- `test_structured_results.FollowUpTests` 2 项、`RetryTests.test_retry_uses_the_current_same_named_schema_and_keeps_the_old_object`、`test_output_types.OutputTypeHttpTests.test_retry_rejects_a_retired_output_type_without_creating_a_run` 随全量通过；`check_restart delivered` 验证重启后追问使用上次成功终稿且无内部工具，`candidate`/`filtered` 回到上一成功文本。
- `test_tool_results.VisibilityAndReplayTests`、`test_store` 的旧版/新版/缺失受理事件合并门禁、`test_live_stream.test_only_public_fields_cross_sse_boundary` 随全量通过；`check_restart` 的重启回读/私有标记核对见上。

### A10、I05 · 默认助手回归（通过）

`test_imports.py` 4 项 OK；`test_output_types.OutputTypeDiscoveryTests` 默认应用 `output_types == []` 且两应用互不影响；既有默认助手对话、查询、重启用例随全量通过。未改 `app/business`、示例目录、依赖或默认注册。

### I01、I04 · 整体验收（通过）

- 锁定 AgentScope 2.0.12：`StrictValidationTests` 4 项、`TrustedToolTests` 7 项、`CallbackTests` 5 项、`DeliveryTests` 3 项、`IncompleteRunTests` 5 项、`CandidateTransactionTests` 8 项随全量通过；全量回归覆盖所有既有行为。
- 迁移：`test_store_migrations`（`0004` 仅新增可空两列、父修订 `0003_run_context`、SDK head 仍 `0005_voice_profiles`）、`test_run_context_migration.RunResultsMigrationTests`（SQLite 模拟 0003→0004 后旧文本/工具/重试链/游标可读）、`test_sqlite_storage` 通过；实际 PG 上 `uv run --locked python -m app.migrate` 退出 0（内置 upgrade + verify），查询确认版本与两列可空；PG 存储/启动/业务 schema 迁移测试通过。
- 规格 22 项 A01–C08 与设计 5 项 I01–I05 已在 spec.md/design.md 逐项勾选并写明证据、版本、命令与结果；未验证仅剩真实模型联调（补充项）。

未验证：真实模型联调未执行（规格允许的补充项）；其余无未通过或跳过项（未设置 `STORE_TEST_POSTGRESQL_URL` 的常规全量测试中既有 6 项 PG 条件跳过，已通过上述设置变量的专项命令单独验证）。
