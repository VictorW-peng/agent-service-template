# 03: 四类工具结果统一筛选

Status: ready-for-agent

Blocked by: 01 输出类型发现与历史兼容

## 交付目标

同一次模型工具调用可向模型提供获准的摘要，向用户提供不同的公开工具结果。四种接入方式共用规则。调用方可以分别判断执行成功与否、结果是否可见或完整。未启用规则的工具和业务预查沿用已有行为。

## 分工与接口

由 03 实施者负责 `BusinessApp.tool_results`、`ToolResultRule`、模型可见结果、公开工具结果及两侧错误处理。先在普通本地函数打通筛选到查询的完整路径，再将直连和两种 MCP 接到同一处理逻辑。工具结果收齐后、进入 SDK 的事件与持久化之前完成转换。业务只通过公开声明接入。

复用 01 的开始事件标记、来源判定和历史合并规则。与 02 共用 `RunToolBinding`、`RunToolkit` 和 `Attempt`，本单只处理已授权的业务工具，不能把内部输出工具当业务调用。通过普通文本运行即可验证，无需等待 02。

**规格依据**　[用户故事 17–26](../spec.md#user-stories) · [验收清单](../spec.md#验收清单)

**设计依据**　[2 业务开发接口](../design.md#2-业务开发接口) · [4.1 工具记录](../design.md#41-工具记录) · [6.1 绑定与执行适配](../design.md#61-绑定与执行适配) · [6.2 转换和限长](../design.md#62-转换和限长) · [6.3 状态与事件时序](../design.md#63-执行状态公开展示与事件时序)

## 验收

- [x] **C01 · 规则注册与四类工具**　分别让模型调用普通本地函数、HTTP／SDK 直连、静态 MCP 和 Nacos MCP。按函数引用或服务名加工具名匹配已授权目标。验证仅配置模型侧、独立转换、显式共用三种模式。模型侧缺失、异步选择函数、签名不符或非法长度配置在启动时被拒。共用时只转换一次。不同应用的规则互不影响。
- [x] **C01、C03 · 本地函数**　覆盖同步、异步和分段返回，字典与列表在 SDK 文本化之前交给选择函数。第一段含私有标记时仍能看到调用状态，结束前没有结果泄露。取消、异常或错误终块不能把部分数据当成功结果。
- [x] **C02 · 直连和预查**　验证未启用新规则的直连函数继续使用 `public_result`，同时声明时只执行新规则。函数身份、原始入参、客户端范围及时限仍受检查。主动预查可取得获准的完整值，默认隐藏，显式 `summarize` 时仅公开指定摘要。旧工具的流式展示不变。
- [x] **C04 · MCP 双重返回与授权**　两种 MCP 均能读取 `structuredContent` 与 `content`，优先选取有效结构、按需补充文本。重复字段不自动拼接，未选中的私有标记不透传。模拟同名冲突、定义改变和发送前撤权，核对规则没有新增调用权限。
- [x] **C05 · 两侧独立限长**　分别验证业务摘要后合规、文本过长、JSON 过大与 SDK 令牌上限。文本截取后提示不完整，JSON 超限整份不发送。核对实际模型消息和公开记录，防止 SDK 再次截出残缺对象，公开侧限制不改变模型统计范围。
- [x] **C06 · 转换失败**　分别令一侧、两侧及共用转换失败。核对另一侧有效结果保留，失败侧有安全反馈，下游只执行一次。无原始值、异常原文或原始元数据外泄。转换失败不把查询成功改记为调用失败。
- [x] **C07 · 执行与展示状态**　对照空数组、含空数组的对象、拒绝访问、调用失败、超时和主动隐藏。核对 `status` 独立于 `output_status`，查询与事件中能区分 `available`、`hidden`、`truncated`、`too_large` 和 `conversion_failed`。执行失败时展示状态和 `output` 均为 `null`。无数据与无法核实不能混淆。
- [x] **C03、I03 · 可见范围与回放**　为原值、模型摘要、公开明细和元数据放置不同标记。检查并发、重复调用 ID、缺失结束事件及重连补读。筛选结果只在 `tool.finished` 展示一次。只有开始记录时终态为 `unknown`，查询和回放不得从 SDK 补回隐藏字段。模型请求、SDK 消息与状态、超长结果文件均不含被排除的原始内容。变更规则后旧记录不变，读取与补读不重新调用下游。

## 验证记录

用隔离测试应用和可控的外部响应，比较模型收到的消息、下游请求次数、工具执行记录、SSE 实时与补读、运行和会话查询。记录四类工具各自的证据，注明哪些数据允许模型向用户复述。04 负责结构化终稿与多来源工具的联用及重启复验。

### 执行与结果（2026-12-19，实施者 impl-03，分支 `ticket/03-tool-result-visibility`，基线 `cac702a`）

环境：Windows、Python 3.13、`uv sync --locked`、AgentScope 2.0.12、SQLite 测试夹具（`support.runs.with_model` 的真实 AgentScope 流式服务/存储/SSE）。

- `cd backend && uv run --locked python -m unittest discover -s tests` → `Ran 367 tests in 292.085s, OK (skipped=6)`（合并前，f5b4fad）；6 项跳过均为既有 PostgreSQL 专项（未设置 `STORE_TEST_POSTGRESQL_URL`）。
- 合入集成分支 tip **e3c569e** 后重跑：`Ran 411 tests in 293.938s, OK (skipped=6)`；`framework.test_tool_results framework.test_structured_results` 82 OK，`test_imports` 4 OK。合并后首次全量 411 中仅有 `test_timeouts.TimeoutTests.test_interrupted_stream_drains_preview_before_ending_and_keeps_last_good_context` 的 `closed.wait(5)` 偶发超时一次；该用例单跑通过、`test_timeouts` 模块 16 OK、全量重跑 411 OK，未改该测试或相关 timeout 代码。
- 新增 `tests/framework/test_tool_results.py`，单独运行 `python -m unittest discover -s tests -p test_tool_results.py` → 38 tests OK。`test_imports` 4 tests OK。
- 所有证据通过 HTTP 运行/会话查询、SSE 回放（`support.runs.replay`）、可控模型请求中实际收到的 `messages` 以及下游调用计数比对；未新增调试 API。

逐项证据（测试均在 `tests/framework/test_tool_results.py`，除特别注明）：

- **C01**：`RuleValidationTests`（缺失 model（含仅 public）、异步/签名不符/非法长度均 `ValueError` 并指出 `app.business.application.tool_results[...]`，选择函数不执行）；`LocalToolResultTests`、`DirectToolResultTests`、`McpToolResultTests` 四类工具均覆盖 only-model→`hidden`、独立两侧、`public="same"` 只转换一次并独立限长；`test_apps_have_independent_rule_registries` 两个应用规则互不影响；`test_sync_async_and_generator_values_reach_selectors_before_text_conversion` 覆盖同步/异步/生成器选择函数收到的 `list`/`tuple`/原值。
- **C01、C03 本地**：`test_local_sync_model_only_hides_public_result`、`test_sync_async_and_generator_values_reach_selectors_before_text_conversion`、`test_blocked_generator_publishes_status_but_no_partial_result`（首段私有标记后阻塞：运行查询可见 `running`，无 `tool.output`，结束仅一次 `tool.finished`）、`test_exception_and_error_chunk_discard_partial_generator_values`（异常/错误终块丢弃片段并关闭生成器，状态 `error`/`denied`）、`test_stop_during_streamed_generator_does_not_publish_partial_result`（取消后 `stopped`、无部分结果）。
- **C02**：`test_direct_rule_supersedes_public_result_and_keeps_argument_checks`（新旧同声明只走新规则，`public_result` 不被调用；错误参数 `invalid_arguments`）、`test_direct_rule_failure_statuses_are_safe`、`test_direct_without_rule_keeps_existing_public_result_behavior`（旧直连 `public_result` 不变）、`test_business_precheck_returns_full_value_hides_by_default_and_summarizes`（预查返回完整值、默认无工具事件、仅显式 `summarize` 发布摘要）。既有 `test_direct` / `test_committed_stream` 全量通过验证旧流式展示不变。
- **C04**：`test_nacos_mcp_structured_and_content_are_available_without_auto_concatenation`（Nacos 同时读 `structured_content` 与 `content`，无拼接、私有不透传）、`test_static_mcp_reads_content_when_structured_is_absent_and_same_mode`（静态 MCP 在无 structured 时用 content）、`test_mcp_definition_change_and_same_name_conflict_do_not_grant_calls`（定义改变不调用且状态 `error`）、`test_same_name_conflict_and_rule_for_unapproved_tool_do_not_authorize`（同名冲突、规则不扩大授权）、`test_model_then_revocation_blocks_filtered_mcp_call`（选中后、发送前撤权 → `denied`、零调用）。
- **C05**：`test_text_character_limits_are_independent_and_marked_incomplete`（模型/公开独立截断且模型侧带“截断/不完整”提示）、`test_json_character_limit_sends_no_partial_object`（两侧 `too_large`、模型只收安全提示）、`test_model_token_budget_truncates_text_and_sdk_does_not_truncate_again`（`tool_result_limit=20` 下前缀+提示≤预算，实际消息无 SDK `<<<TRUNCATED>>>`）、`test_model_json_token_overflow_becomes_safe_notice`（模型 JSON 令牌超限改安全提示，公开侧仍完整）、`test_tiny_token_budget_fails_run_without_leaking_raw_values_or_files`（安全提示也放不下时运行失败，工作区文件无原始标记）。
- **C06**：`test_conversion_failures_are_isolated_and_keep_call_success`（分别公开侧失败、两侧失败、模型侧失败；成功侧保留；`status=success` 不改为调用失败；下游各一次；无原始值/异常原文）、`test_shared_conversion_failure_marks_both_sides_failed`（`same` 共享转换失败两侧均 `conversion_failed`）、`test_invalid_selector_return_types_are_conversion_failures`（NaN/inf/None/空白/元组等非法返回）。
- **C07**：`test_empty_results_are_available_and_failures_have_null_display_fields`（`[]` 与含空数组对象为 `available`；失败状态时 `output_status`/`output` 为 null）、`test_direct_rule_failure_statuses_are_safe`（`timeout`/`error`）、`test_model_then_revocation_blocks_filtered_mcp_call`（`denied`）、`test_local_preflight_invalid_arguments_is_safe_for_filtered_tools`（`invalid_arguments`）。五种 `output_status` 均在实际查询与 `tool.finished` 事件中出现：available / hidden / truncated / too_large / conversion_failed。
- **C03、I03**：`test_markers_are_confined_to_their_allowed_side_across_queries_and_replay`（原值/元数据/分段/公开明细/模型摘要五类标记；比对模型请求、运行与会话查询、SSE 回放与游标补读、SDK 存储的消息和状态、工作区文件；`tool.finished` 只出现一次、无 `tool.output`、无内部标记外泄）、`test_concurrent_and_duplicate_call_ids_keep_separate_outcomes`（并发及同一回复重复 call ID 各自 outcome）、`test_begin_only_terminal_is_unknown_and_sdk_block_never_restores_hidden_output`（仅有 `tool.started` 时终态 `unknown`，SDK 块中的隐藏字段不回填）、`test_rule_change_does_not_alter_history_and_reading_never_calls_downstream`（换规则重启应用后旧运行/会话/回放逐字不变，选择器、下游、模型调用计数不增）。01 的所有 `test_store` 合并门禁负例继续通过。

未覆盖/说明：

- 仅 SQLite 测试夹具；未使用真实模型端点、真实 Nacos/MCP 服务、PostgreSQL 或浏览器 E2E。04 负责结构化终稿与多来源工具的联用、重启复验。
- SDK 以并发 worker 调度函数工具时，`tool.started` 的落库可能晚于工具开始执行（既有行为）；测试以轮询查询等待运行可见状态，验证期间无 `tool.output` 泄露。
- `ToolResultRule` 选择器要求同步调用；异步声明在启动期拒绝。
