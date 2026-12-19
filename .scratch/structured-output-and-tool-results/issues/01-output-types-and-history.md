# 01: 输出类型发现与历史兼容

Status: done

Blocked by: None (can start immediately)

## 交付目标

业务团队可在同一应用注册多种输出类型，调用方从 `GET /api/app` 发现可选名称和说明。默认助手不带业务配置，原有文本对话继续工作。历史查询保留旧记录的可见范围，新运行不能从孤立的 SDK 工具消息中补出未公开的数据。

## 分工与接口

任务 04 的技术设计和四张工单的依赖关系已获用户确认。由 01 实施者负责共享的类型注册、双库存储变更和公开历史合并规则。先把现有工具历史的合并判断集中到运行详情和会话查询共用的入口，再接入新旧事件的区分。只改模板运行数据，不改 SDK 表和业务表。

向 02 交付 `OutputType`、`BusinessApp.output_types`、只读名称索引、`Run.output_type` 的缺省值、运行结果两列和公开查询字段。为新运行写入 `require_tool_start`，与 03 约定 `tool.started` 的 `result_source` 取值及 `output_status` 的公开投影。内部标记不进入 HTTP 或 SSE。02 负责真正按类型执行，03 负责生成筛选后的两侧内容。无需预置任何示例，也不要求开发前端。

**规格依据**　[用户故事 1–3、5、10、26](../spec.md#user-stories) · [验收清单](../spec.md#验收清单)

**设计依据**　[1.2 归属与依赖](../design.md#12-文件归属与依赖) · [2 业务开发接口](../design.md#2-业务开发接口) · [3 运行契约](../design.md#3-http-与运行契约) · [4 存储与历史兼容](../design.md#4-持久化与历史兼容) · [7.2 内部检查](../design.md#72-内部约束与回归)

## 验收

- [x] **A01 · 类型发现**　启动未注册类型和注册多种类型的隔离应用。核对 `output_types` 按声明顺序只返回名称及说明，默认值为 `[]`。两应用互不影响。重复名、名称首尾空白、空白说明、非对象结构及不合规的嵌套声明在启动时定位到声明项，校验期间不调用工具和模型。
- [x] **A02 · 普通文本兼容**　不传类型发起流式对话并追问，原工具、正文、文本回调和已有受理响应保持兼容。运行详情及会话记录的 `output_type` 和 `structured_output` 均为 `null`。旧记录不推断历史展示状态。
- [x] **I04 · PostgreSQL 升级**　从现有应用修订升级，仅新增可空的 `output_type` 和 `structured_output`。核对旧文本、工具详情、重试链和事件游标可读。验证迁移与元数据一致、SDK 修订未变，并说明旧读端回退风险。
- [x] **I04 · SQLite 文件保护**　格式 2 空库可建表、写入和同格式重启。格式 1 或不兼容文件原样保留，启动明确提示备份和重新初始化，不自动覆盖或切换空库。
- [x] **I03 · 历史合并**　分别构造旧版受理事件、新版受理事件和缺失受理事件。旧记录沿用原合并逻辑。新版只有明确允许且唯一匹配的公开开始记录才可合并 SDK 工具块。缺少受理事件、新运行缺少开始记录或来源、同 ID 歧义及仅使用公开事件的调用均不得从 SDK 补值。两处查询结果一致，SSE 不公开内部标记。
- [x] **A10、I05 · 模板独立性**　默认助手在无示例工程、无 MCP、无业务表配置下可启动、对话和查询。导入检查通过。无演示注册、业务数据写入或对示例模块的依赖。

## 验证记录

实施：impl-01，分支 `ticket/01-output-types-and-history`。基线 `b4e431e`（与 `feature/structured-output-and-tool-results` 相同）。实施前在 `backend/` 执行 `uv run --locked python -m unittest discover -s tests`：Ran 303 tests，OK（skipped=6）。

环境：Windows；Python 3.13（`backend/.python-version`）；uv 0.9.26；锁定依赖（AgentScope 2.0.12、Pydantic 2.14.4）；SQLite 文件存储。`STORE_TEST_POSTGRESQL_URL` 与 `POSTGRESQL_DATABASE_URL` 均未设置，环境无 Docker/psql，未连接真实 PostgreSQL。

实际命令与结果（2026-12-19，`cd backend`）：

- `uv run --locked python -m unittest discover -s tests` → Ran 329 tests in 218.147s，OK（skipped=6，均为需要 PostgreSQL 测试库的既有可选用例）。
- `uv run --locked python -m unittest discover -s tests -p test_output_types.py` → 14 tests OK。
- 专项回归：`test_store.py` 26 OK；`test_store_migrations.py` 15 OK；`test_run_context_migration.py` 3 OK；`test_sqlite_storage.py` 7 OK；`test_runtime.py` 8 OK；`test_live_stream.py` 7 OK；`test_runs.py` 24 OK；`test_imports.py` 4 OK。

### A01 · 类型发现（已通过）

- `test_output_types.OutputTypeDiscoveryTests`：`GET /api/app` 按声明顺序仅返回 `name`/`description`；默认 `[]`；两个隔离应用互不影响；严格嵌套/递归模型可注册。对重复名、名称首尾空白、空白说明、非对象结构、嵌套模型未设 `strict=True` 或 `extra="forbid"`、字段 `strict=False`、无法生成对象 Schema 的声明，启动均抛 `ValueError` 并定位到 `app.business.application.output_types[i]`；校验期间不调用工具和模型。
- `test_output_types.OutputTypeHttpTests.test_invalid_output_type_requests_are_rejected_before_admission`：未知类型、显式 `null`、空串/空白、非字符串、带首尾空白的名字及附带 `schema` 字段均返回 422，未创建会话/运行，模型请求数为 0。
- 注册表为每个 `create_app` 应用实例独享的只读映射；`bootstrap` 在 `validate_business` 之后、`validate_local_tools` 之前编译，并把公开描述/名称集合交给 HTTP、完整索引交给 AgentScope 服务。

### A02 · 普通文本兼容（已通过）

- `test_output_types.OutputTypeHttpTests.test_plain_text_follow_up_keeps_null_type_fields`：不传类型发起两轮流式对话，详情与会话中 `answer` 正常，`output_type` 与 `structured_output` 均为 `null`；详情等于会话内对应运行。
- 全量回归覆盖原工具、正文、流式、文本回调及受理响应；`test_runs.test_create_and_read` 增加两字段为 `null` 的断言。旧工具事件没有 `output_status` 时 `public_run` 返回 `null`（`test_runs.test_reused_call_id_...`），不按当前规则重算。
- `test_runs.test_retry_chain_and_new_identical_question_have_distinct_origins` 等既有重试/追问用例保持通过；`retry_input` 同时返回 `context` 与 `output_type`，原类型仍注册时重试沿用原类型名（`test_output_types.OutputTypeHttpTests.test_registered_type_is_passed_to_the_run_and_kept_when_it_fails`），类型已下线时 409 且不新增运行、不调用模型（同文件 `test_retry_rejects_a_retired_output_type_without_creating_a_run`）。
- 选择类型经 `AcceptedRun.output_type` → `AgentService` 构造 `Run.output_type`，业务 `bind` 可读到（上述测试）。

### I04 · PostgreSQL 升级（已通过）

- 已完成：`test_store_migrations.test_run_results_revision_adds_only_nullable_columns` 用 Alembic 离线 PostgreSQL 方言 DDL 验证 `0004_run_results` 的 `down_revision=0003_run_context`、仅 2 条 `ALTER TABLE agent_app.t_run ADD COLUMN`（`output_type TEXT`、`structured_output JSONB`）且均可空；`test_run_result_columns_match_metadata_without_new_indexes` 验证元数据列类型/可空/无新索引；`test_locked_heads_and_postgres_constraints` 验证应用 head 为 `0004_run_results` 且 SDK head 仍为 `0005_voice_profiles`（SDK 修订未改）；`test_downgrade_to_base_tolerates_missing_application_tables` 覆盖降级。
- 已完成（SQLite 模拟 `0003 → 0004`）：`test_run_context_migration.RunResultsMigrationTests.test_upgrade_from_0003_keeps_old_text_tools_retries_and_cursor_readable` 在旧结构（无两新列）写入旧文本、工具详情、重试链与事件，迁移后核对两新列对旧行为 `NULL`，经 `Store`/`Sessions` 读取答案、工具、重试链、事件分页和游标一致，旧 `run.accepted` 无标记而新重试运行带标记、`retry_input` 正常。
**旧读端回退风险**：旧应用版本会忽略新列，仍可能用 SDK 最终消息覆盖公开工具块，不得让新旧进程交替读写新格式记录；升级须先备份、停写并走原迁移入口；回退须停写并恢复匹配版本的备份，`0004` downgrade 会删除已交付的 `structured_output` 和 `output_type`，不是无损线上回退。
- 2026-12-19 评审修复阶段补交（专用 PostgreSQL 测试库，未记录凭据）：`STORE_TEST_POSTGRESQL_URL` 指向项目 `.env` 的专用测试库（PostgreSQL 15.17；核对时 `agent_app` 为 `0004_run_results`、`agentscope` 为 `0005_voice_profiles`）。临时核验脚本先把 `agent_app` 降级到 `0003_run_context` 并确认两列已移除，再插入旧格式会话：旧文本运行 `旧答案`、`lookup` 工具的 `tool.started`/`tool.finished` 公开结果 `公开结果`、重试运行 `重试旧答案`（`retry_of_run_id`/`original_run_id` 指向首轮）、8 条事件（`run.accepted` 不含 `require_tool_start`）及会话游标 8。随后以与 `python -m app.migrate` 同一入口的 `upgrade_schema(connection, "agent_app", sdk_schema())` 升至 `0004_run_results`。核对两新列均可空、旧记录两列为 `NULL`、`agentscope.alembic_version` 仍为 `0005_voice_profiles`；释放并重建引擎（重启）后，经 `Store`/`Sessions` 读到 `旧答案`、工具 `lookup` 的公开结果、重试链 `(None,r1)→(r1,r1)`、会话游标 8、事件分页第 6–8 条和 `retry_input` 的 `output_type=None`。核验后删除本次插入的 1 个会话、2 个运行、8 条事件，库恢复 32 runs / 1070 events / 18 sessions，版本仍为 0004/0005。真实 PostgreSQL 升级与重启读取由一次性临时脚本补证，未新增永久 PostgreSQL 条件测试；既有 `test_run_context_migration.RunResultsMigrationTests` 仍是 SQLite 模拟升级。

### I04 · SQLite 文件保护（已通过）

- `test_sqlite_storage.SQLiteStorageTests.test_shared_file_and_connection_settings` 断言新文件 `PRAGMA user_version = 2`；`test_unrecognized_file_format_preserves_history` 对格式号 0、1、99 及损坏文件均抛 `DatabaseStartupError`（含“备份…重新初始化”提示），文件字节保持不变，不自动覆盖或切新库；`SQLiteRestartTests` 用真实 `sqlite_database` 验证同格式 2 重启后详情、会话、事件回放与归档一致，换工作区不可见。

### I03 · 历史合并（已通过）

- `test_store.test_legacy_tool_events_merge_only_with_an_unambiguous_reply` 使用无标记旧受理事件，沿用旧合并（含 SDK 块补齐工具与同回复唯一性推断）。
- `test_store.test_new_run_merges_sdk_tool_block_only_for_unique_sdk_marked_model_start`：新运行仅当同回复、同调用 ID、唯一 `initiator=model` 且 `result_source=sdk` 的开始记录存在时才把 SDK 块合入且不新增工具；运行详情与会话工具一致；公开工具不含 `result_source`。
- `test_store.test_new_run_does_not_merge_sdk_tool_blocks_without_a_trusted_start` 覆盖无开始记录、开始无来源、`public_event`、同 ID 多开始、删除受理事件、未知标记（False）均不补值；不调用 `setdefault` 新增 SDK-only 工具。
- `test_store.test_tool_finished_projects_output_status_and_explicit_empty_values`：`tool.finished` 的 `output_status` 与 `output` 一起投影并保留 `[]`、`{}`、`null`。
- `test_live_stream.test_only_public_fields_cross_sse_boundary`：SSE 工具帧含 `output_status`，不泄露 `result_source`、`require_tool_start`；`test_output_types` 的新运行回放也不含 `require_tool_start`。`api/events.py` 只新增 `output_status` 到白名单；`content.tool_identity` 未加入内部字段。

### A10、I05 · 模板独立性（已通过）

- 全量 `test_imports` 4 tests OK（含全仓 app/tests 导入边界扫描；新增 `framework/outputs.py` 仅依赖 `runtime` 与 `extensions`）。
- `test_output_types` 断言默认 `application.output_types == ()`、默认 `GET /api/app` 的 `output_types` 为 `[]`，且两应用注册互不泄漏。
- 既有默认助手启动/对话/查询与重启用例在全量回归中通过；未修改 `app/business`、默认提示词、示例目录、业务表或种子数据，未新增依赖或示例按钮。

I04 已由 2026-12-19 评审修复阶段补交真实 PostgreSQL 升级、重启读取与清理证据，见上文；复审状态以 [review.md](../review.md) 为准。
