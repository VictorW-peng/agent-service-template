# 评审记录

## 评审摘要

- 特性　structured-output-and-tool-results
- 基线　`c80ca52`；分支 `ticket/review-fixes`
- 本轮　2026-12-19 实施评审发现修复（文档同步、未用 import、判断性 smell、注册校验补漏）
- 复验状态　修复完成，**已通过**。修复提交 `f20aba2` 已合入集成分支（`7f55dec`，合并树与修复分支一致）；全量 417 项通过，PostgreSQL 专项已复验。
- 复验补充　合并后在最终树重跑 PostgreSQL：`test_store_postgres.py` 4 OK；`check_restart.py` 8 窗口均输出 `postgresql` 并 PASS。并发负载下 partial/committed 初次超时，降低并发后分别重跑通过，未改测试。未执行真实模型联调（规格补充项）。

## Spec 轴报告

### Spec-1 文档未覆盖任务 04 新接口与状态 — 已修 · 已通过

1. **`BusinessApp.tool_results` / `ToolResultRule` 未记载。**　[开发指南](../../docs/business-agent.md#分别设置模型和公开工具结果) 新增「分别设置模型和公开工具结果」：键为 `local_tools` 函数或 MCP `(服务名, 工具名)`；`model` 必填，`public` 可为独立选择函数、`"same"` 或 `None`；`"same"` 只转换一次并分别限长；两侧字符上限与模型侧 SDK 令牌预算；文本 `truncated`、JSON `too_large`、隐藏 `hidden`；模型侧/公开侧转换失败隔离及 `conversion_failed`；MCP 读取 `content`/`structured_content`；未启用规则保留原行为、业务预查 `summarize` 语义。同时列出五种 `output_status` 表格，说明 `status` 与 `output_status` 的区别及失败时两字段为空。
2. **`output_type` / `structured_output` / `output_status` 未进入现行接口文档。**　[现行 Agent 服务文档](../../docs/current/agent-service.md#结构化终稿与工具结果状态) 新增「结构化终稿与工具结果状态」并更新业务规则、工具接入和接口表；[README](../../README.md#http-api) 的 HTTP API 表及表后说明补充 `output_type`、`structured_output`、`tools[].output_status`、`GET /api/app` 的 `output_types`、重试沿用原类型与已下线返回 409。另在[功能清单](../../docs/feature-catalog.md)补充「结构化终稿」「工具结果筛选」两行。
3. **ADR 状态过期。**　[现行文档索引](../../docs/current/README.md) 将 ADR 0015、0016 由「已决策，待任务 04 实施」更新为「现行」/「现行，补充 0011」，并在后端模块说明补充这两项能力。
4. **直连函数必须声明 `public_result` 的说法已过期。**　[现行 Agent 服务文档](../../docs/current/agent-service.md#工具接入与结果展示) 与[开发指南](../../docs/business-agent.md#接入工具)改为：直连函数须注册到 `local_tools`，并声明 `public_result` 或在 `BusinessApp.tool_results` 中配置 `ToolResultRule`，两者都未提供时启动失败；未启用规则的工具才沿用原 `public_result`/流式展示。功能清单同步为「提供 `public_result` 或 `ToolResultRule`」。

**证据**　文档改动见 `git diff c80ca52 -- docs README.md`；全量测试中的 `test_imports` 4 项通过，未引入业务层依赖。

### Spec-2 `after_saved` 兼容契约与 `validate_run_hooks` — 兼容保留并做最小运行时改进

- **兼容保留。** [`test_archive.py::test_stop_accepts_a_future_returned_by_the_archive`](../../backend/tests/framework/test_archive.py) 依赖同步 `after_saved` 返回 Future 的既有契约，因此 `validate_run_hooks` 仍只要求 `after_result` 为 `async def`；`after_saved` 仍接受可接收一个正文参数、返回 awaitable 的可调用对象。该兼容测试通过。
- **最小改进。** 运行时调用 `after_saved` 后先判断返回值是否 `isawaitable`，不是时抛 `HookConfigurationError`（公开错误 `callback_invalid`），不再让裸 `TypeError` 落入通用 `agent_error`。新增回归 [`test_after_saved_returning_no_awaitable_is_a_configuration_error`](../../backend/tests/framework/test_archive.py)。该检查只能在调用返回后发生，不改变模型调用前的回调校验。
- **文档准确。** [开发指南](../../docs/business-agent.md#统一结果回调与-runresult) 与[现行服务文档](../../docs/current/agent-service.md#结构化终稿与工具结果状态) 明确：`after_result` 必须是接收一个 `RunResult` 的 `async def`；`after_saved` 保留既有契约（`async def` 或返回 Future 等 awaitable 的同步函数），返回值不是 awaitable 时以 `callback_invalid` 失败。

**证据**　`test_archive.py` 14 项全部通过（含上述兼容测试与新增回归）；`test_structured_results.py` 44 项通过。

## Standards 轴报告

### Standards-3 未使用 import — 已修 · 已通过

- [results.py](../../backend/app/framework/agentscope/results.py) 顶层保留并使用 `FunctionTool`，删除 `filtered_local_tool` 中同名的局部 import。
- [test_structured_results.py](../../backend/tests/framework/test_structured_results.py) 删除 `CandidateTransactionTests.asyncSetUp` 中未使用的 `import sqlalchemy as sa  # noqa: F401`（该文件其他方法仍按需局部 import）。

**证据**　`test_imports.py` 4 项通过；`test_tool_results.py` 38 项、`test_structured_results.py` 44 项通过；全量 417 项通过。

### Standards-4 判断性 smell（务实收敛） — 已修 · 已通过

- **重复规则索引。**　`CompiledToolResults` 与 `RuleIndex` 合并为单一 `ToolResultIndex`（含 `has_local`、`for_local`、`for_target`、`for_invocation`）；`compile_tool_results` 与 `bind_tool_results` 都返回该类型。
- **canonical JSON 重复。**　在[运行契约](../../backend/app/framework/runtime/contracts.py) 新增共享 `canonical_json`（UTF-8、保留非 ASCII、排序键、紧凑分隔、禁止 NaN）；`agentscope/structured.py`、`extensions.py` 的 `RunResult` 快照直接复用；[store.py](../../backend/app/framework/db/store.py) 复用同一序列化并保留原有的 `None`（无效值不可比较）包装。放在 runtime 契约模块符合 `test_imports.py` 的层依赖矩阵，未越层导入 `agentscope`。
- **adapter 收尾重复。**　[results.py](../../backend/app/framework/agentscope/results.py) 新增 `filtered_chunk(rule, attempt, raw, invocation)`，统一「转换 → 记录成功 outcome → 构造成功/错误 ToolChunk」；本地函数、HTTP／SDK 直连、MCP 三个 adapter 的成功收尾改为调用该 helper，行为不变。
- **测试 helper `structured_call` 重复。**　移至 [tests/support/runs.py](../../backend/tests/support/runs.py)，`test_structured_results.py`、`test_integrated_results.py` 与 `check_restart.py` 共用；`check_restart.py` 保留原 `structured-restart` 调用 ID。
- **`output_status` 字面量。**　在 [results.py](../../backend/app/framework/agentscope/results.py) 集中为 `OutputStatus.AVAILABLE / HIDDEN / TRUNCATED / TOO_LARGE / CONVERSION_FAILED` 并在投影逻辑中使用；测试端保留字面量断言（按规格独立核对公开值，不复用实现常量）。
- **`ToolResultRule(Generic[T])`**　保留：它是 [design.md](design.md#2-业务开发接口) 的公开类型签名，不当作重复/死代码删除。

**证据**　`test_tool_results.py` 38 项、`test_integrated_results.py` 2 项、`test_structured_results.py` 44 项、`test_archive.py` 14 项及 `test_imports.py` 4 项均通过；之后仅执行一次全量，结果见下。

### Standards 轴：`test_timeouts` 偶发失败 — 未改测试，独立专项通过

Standards 评审在并行评审负载下曾报告 `test_timeouts` 中 `closed.wait(5)` 偶发失败。未改弱或跳过该测试。按要求单独复跑：

`uv run --locked python -m unittest discover -s tests -p test_timeouts.py` → `Ran 16 tests in 28.636s`，`OK`（2026-12-19，Windows）。

全量测试中该模块也通过。本轮未复现该偶发失败，保留原断言。

## Lead 高确定性补漏

### Lead-5 `compile_output_types` 接受非法默认值 — 已修 · 已通过

- [outputs.py](../../backend/app/framework/outputs.py) 新增 `_check_default`：对每个有默认值的字段，用 `TypeAdapter(Annotated[annotation, *metadata])` 以 `strict=True` 校验 `default` 及（不依赖 `validated_data` 的）`default_factory()` 返回值；错误信息定位到 `app.business.application.output_types[i].schema.<field>`（嵌套字段位于其字段路径）。同时覆盖字段约束（如 `Field(gt=0)`）与嵌套模型默认值。依赖 `validated_data` 的 `default_factory` 无法在启动时独立求值，保留 Pydantic 运行期校验。
- 新增回归：`test_declared_defaults_must_match_the_strict_field_declaration`（非法默认值、约束默认值、非法 factory、嵌套非法默认值均报错并定位字段）与 `test_valid_declared_defaults_and_factories_are_accepted`；既有递归/嵌套合法默认值用例继续通过。
- [开发指南](../../docs/business-agent.md#结构化终稿) 补充：声明的默认值与 `default_factory` 返回值须满足字段类型和约束，校验失败会指出类型与字段。

**证据**　`test_output_types.py` 17 项通过（含 3 项新增测试）；全量通过。

### Lead-6 根字段 `self` 与 SDK 调用参数冲突 — 已修 · 已通过

- [outputs.py](../../backend/app/framework/outputs.py) 以 `RESERVED_ROOT_FIELDS = ("_agent_state", "self")` 检查根 JSON Schema 的 `properties`（即按别名生成的根字段），拒绝两者并将错误定位到输出类型字段，如 `...output_types[0].schema.self`；`_agent_state` 的错误也改为带字段后缀，仍包含原有定位信息。
- 新增回归：`test_sdk_call_reserved_root_fields_are_rejected_at_the_output_type_field`，覆盖直接声明 `self` 与用别名声明 `_agent_state` 两种根字段。

**证据**　`test_output_types.py` 17 项通过；全量通过。

## 最终验证

环境：Windows；`backend/` 下 `uv.lock` 锁定环境；Python 3.13.9；未设置 `STORE_TEST_POSTGRESQL_URL`。

- 最终全量（本 worktree 只执行一次）：`uv run --locked python -m unittest discover -s tests` → **`Ran 417 tests in 299.576s`，`OK (skipped=6)`**，退出码 0（实际耗时 306917 ms）。417 = 既有 413 项 + 本轮新增 4 项回归；6 项跳过为未配置专用 PostgreSQL 测试库的既有条件用例，行为未弱化。
- 相关专项（全量前）：`test_output_types.py` 17 OK；`test_tool_results.py` 38 OK；`test_integrated_results.py` 2 OK；`test_structured_results.py` 44 OK；`test_archive.py` 14 OK；`test_timeouts.py` 16 OK；`test_imports.py` 4 OK。
- 修复后 PostgreSQL 复验（lead，合并后）：`test_store_postgres.py` 4 OK；`check_restart.py` 8 窗口（accepted、partial、preview、sdk-saved、committed、delivered、candidate、filtered）均输出 `postgresql` 并 PASS；并发负载导致 partial/committed 初次超时，分别在降低并发后重跑通过，未改测试。
- 未执行真实模型联调（规格列为补充项）。评审修复阶段未修改工单 Status；最终收尾由 lead 将规格与四张工单标为 `done`，未 push。

