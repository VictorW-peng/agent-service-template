# 02: 结构化终稿全流程

Status: ready-for-agent

Blocked by: 01 输出类型发现与历史兼容

## 交付目标

调用方每次提问可选择已注册的输出类型。模型仅返回合法对象时也能完成，业务系统能从运行详情和会话历史取得同一份终稿。只有结果可靠保存且必要业务步骤成功后才交付。支持直接追问对象内容、重试历史问题和按原样查看旧结果。

## 分工与接口

由 02 实施者负责运行受理、AgentScope 原生输出适配、候选对象保存、统一结果回调、追问与重试。先打通无回调的纯对象运行，再接入回调和恢复场景。沿用 01 的类型索引、运行记录和公开事件规则。

与 03 共用 `RunToolBinding`、`RunToolkit` 和 `Attempt`。02 负责内置输出工具的识别、原生调用和公开事件排除，在业务工具分派前区分内部调用。03 负责业务工具的可见结果，双方不得以工具名绕过授权。用隔离测试应用和现有业务工具测试替身完成本单验证，无需依赖 03 的筛选规则。

**规格依据**　[用户故事 1、4–16](../spec.md#user-stories) · [验收清单](../spec.md#验收清单)

**设计依据**　[2 业务开发接口](../design.md#2-业务开发接口) · [3 HTTP 与运行契约](../design.md#3-http-与运行契约) · [5 交付流程](../design.md#5-一次结构化运行如何交付) · [5.2 严格校验](../design.md#52-严格校验及-sdk-版本适配) · [5.3 保存与终态](../design.md#53-保存回调与终态) · [5.4 追问与重试](../design.md#54-追问与重试)

## 验收

- [x] **A01、A02 · 请求选择**　同一会话切换两个已注册类型再省略类型。核对 `Run.output_type`、预查、提示词、模型请求和返回结果。显式 `null`、空白、错误类型、未知名称和外部 Schema 均返回 422，不创建运行、不调用下游。省略类型时仍须有非空最终正文，空白或工具前引导语不能成功或归档。
- [x] **A03、A04 · 终稿来源**　走真实 Agent Service 流式路径，分别验证纯对象、符合声明的空对象及文字加对象。核对当前回复的成功回执、保存状态和两处查询。纯对象的 `answer` 为空字符串，真实文字仍可流式阅读。正文 JSON、业务工具 JSON、旧对象和 SDK 占位文字不能冒充终稿。
- [x] **A05、I01 · 严格校验**　单独测试数字字符串、额外字段、嵌套错误、缺少必填项和错误参数。即使 SDK 预检尝试修复，也要让可信内置工具按原始参数执行 Pydantic 严格校验。确认原生纠错在同次回复内完成、可选项和默认值生效，不重启运行或重复预查。直至限额耗尽仍不合格时不交付。
- [x] **A06、I01 · 可信工具**　对照正常工具选择、内置工具强制选择、同名替换、结构替换、中间件收窄权限、跨会话与下一轮文本。只有当前结构对应的受信实例可以执行。业务授权不扩大，内部调用、参数、错误与纠正过程在工具发现、事件、详情和历史中均不可见。
- [x] **A07 · 回调兼容**　新增只读 `RunResult` 和 `RunHooks.after_result`。覆盖文本与结构化运行各自的四种绑定组合。不兼容或双绑定在业务预查和模型调用前被拒。有效回调仅执行一次，嵌套修改不能改变已保存对象、查询或追问。旧 `after_saved` 继续接收文本。
- [x] **A08、I02 · 保存与交付**　暂停必要回调，验证前置保存已确认、正文可见、结构化对象仍不可见。分别让归档成功、必要归档失败及可选失败被业务处理。收到 `run.ended` 后核对成功终态、正式对象和追问起点同步生效。保存信号和候选值不进入 SSE。
- [x] **A09、I02 · 异常与幂等**　对候选保存和终态提交分别模拟提交前失败、提交确认丢失、重复或冲突写入、停止竞争及中断。模型流截断、超时、回复或状态保存失败等导致前置保存未确认时，不执行回调。只重试可识别的幂等提交，不能重放业务写入。每次运行最多提交一次终态。失败、停止、中断时清空候选列，不公开对象，不推进成功起点。会话删除后不可读。
- [x] **B01 · 追问**　让纯对象包含多个条目及默认值，省略类型追问第二项并取得文本回答。检查模型实际请求只包含一份正确的上轮结果，保留业务工具结果和真实正文。失败尝试和内部纠错内容不改变追问依据。
- [x] **B02 · 重试与变更**　修改同名结构再重试旧问题，沿用原类型名、业务对象和原对话起点，重新授权及预查，采用当前结构并生成新运行。类型下线后历史原样可查，重试返回 409 且不调用模型。

## 验证记录

验证日期：2026-12-19。环境：Windows，Python 3.13.9，`uv sync --locked` 锁定 AgentScope 2.0.12；SQLite 临时库、真实 AgentScope 流式 Agent Service 循环与保存后回调，模型边界用可控流式响应。

实际命令与结果（在 `backend/`）：

- `.venv\Scripts\python.exe -m unittest discover -s tests` → `Ran 373 tests in 312.318s`，`OK (skipped=6)`。
- `.venv\Scripts\python.exe -m unittest discover -s tests -p test_structured_results.py` → `Ran 44 tests`，`OK`。新增用例全部在本文件；其余既有回归通过。

按验收项的证据（测试均在 `backend/tests/framework/test_structured_results.py`，另注明者除外）：

- **A01、A02 · 请求选择** — `RequestSelectionTests.test_switching_types_in_one_session_changes_schema_prompt_precheck_and_result`：同一会话 device_status → analysis → 省略类型，核对 `Run.output_type` 进入 bind 预查、`update_prompt` 进入请求、工具 schema 与返回对象切换，文本追问无内置工具。422 拒绝（未知名称、显式 null、空白、错误类型、外部 Schema 不建运行不调下游）沿用并回归通过 01 的 `test_output_types.py`；文本空正文/工具前引导语规则沿用 `test_archive.py` 的对应用例并通过。
- **A03、A04 · 终稿来源** — `StructuredResultTests.test_pure_object_reply_completes_without_public_text`（纯对象 `answer==""`、两处查询一致、无占位文字、SSE 无内部工具）、`AnswerShapeTests.test_text_and_object_share_one_validated_result`（真实文字仍流式）、`...test_empty_object_is_a_successful_structured_result`（`{}` 成功）、`...test_text_json_tool_json_and_old_object_cannot_replace_a_receipt`（正文 JSON、业务工具 JSON、旧对象均不能充当终稿，失败运行对象为 null 且追问起点不变），`AttributionTests.test_two_different_successful_candidates_in_one_reply_are_ambiguous`（同回复两个不同成功候选 → 失败不交付）。
- **A05、I01 · 严格校验** — `StrictValidationTests.test_original_arguments_skip_sdk_repair_and_the_same_reply_corrects`：数字字符串经 SDK 预检修复路径后仍由可信内置工具按原始参数做 Pydantic strict 校验（后续模型消息含 `alarm_count`/`ValidationError`），随后额外字段、缺必填项被拒由后续模型消息的 `Input validation failed` 核对；第 4 次合法对象同一次回复成功（4 次请求、`prechecks==["device_status"]`、回调恰一次）。`...test_nested_extra_field...` 嵌套额外字段被拒后默认值 `note=None, tags={}` 生效；`...test_invalid_json_arguments...` 截断 JSON 得到安全反馈后纠正；`...test_invalid_arguments_until_the_limit_never_deliver` 限额耗尽不交付。
- **A06、I01 · 可信工具** — `TrustedToolTests.test_forced_output_tool_choice_uses_the_trusted_schema`（SDK 强制 tool_choice 只含内置工具）、`...test_same_name_replacement_and_schema_replacement_are_rejected`（同名假工具与改 schema 在模型调用前被拒）、`...test_business_middleware_cannot_select_a_different_schema`、`...test_middleware_can_narrow_tools_without_gaining_the_internal_one`、`...test_unapproved_tools_stay_denied_during_a_structured_run`、`...test_structured_binding_does_not_leak_into_another_session_or_next_text_turn`（跨会话/下一轮文本）、`...test_tool_discovery_and_prompt_exclude_the_internal_output_tool`；`RequestSelectionTests.test_reserved_local_name_is_rejected_when_output_types_are_declared`、`...test_same_named_mcp_cannot_enter_the_structured_model_catalog`；`FollowUpTests` 确认追问请求不再出现内置工具或纠错文本。内部调用、参数、错误、纠正全程不进入工具发现、SSE 补读、运行详情或会话历史。
- **A07 · 回调兼容** — `CallbackTests` 五项：结构化仅 `after_saved` 不相容、双绑定冲突（文本与结构化）均在预查中间件和模型调用前失败；`after_result` 只读 `RunResult`、冻结、嵌套修改不改变已保存对象/查询、仅执行一次；文本 `after_result` 的 `structured_output` 为 null；`after_saved` 继续接收文本；非异步/错误参数个数的 `after_result` 被拒。`docs/business-agent.md` 增补了从 `after_saved` 改为 `after_result` 的步骤。
- **A08、I02 · 保存与交付** — `DeliveryTests.test_object_is_hidden_while_the_required_callback_runs_and_delivered_only_after_success`：回调暂停时查询正文可见、对象 null、追问起点 null、候选已内部保存（running→完成后 public 才可见），`run.ended` 后对象与 `context_head_run_id` 同步生效，SSE 无 `reply.saved`/候选值；`...test_required_callback_failure_clears_the_candidate_and_keeps_the_previous_head` 必要归档失败 → failed、候选清空、不推进；`...test_optional_callback_failure_handled_by_the_business_still_completes` 可选失败业务处理后完成。
- **A09、I02 · 异常与幂等** — `IncompleteRunTests` 五项（流截断、回调期超时、状态保存失败、终稿保存失败、回调期停止）：均 failed/stopped、`structured_output` 为 null、不执行回调、不推进起点；`AttributionTests.test_reply_save_failure_skips_the_callback_and_delivery` 回复保存失败同样不回调。`CandidateTransactionTests` 八项覆盖 `stage_output` 的公开不可见/幂等/冲突/错误回复/文本运行拒绝、无候选或文本残留候选时 `finish(completed)` 不得成功、重复/冲突终态只写一次 `run.ended`、已提交停止优先并清候选、`recover()` 收为 interrupted 并清候选、丢失提交确认时只重试同一写入、`_write` 提交前失败不留候选、删除后不可读。服务关闭/取消路径由既有 `test_shutdown.py`、`test_committed_stream.py` 全量回归通过。
- **B01 · 追问** — `FollowUpTests.test_object_follow_up_uses_one_clean_result_and_keeps_tools_and_text`：含多个条目与默认值的纯对象之后省略类型追问，模型请求只出现一次“上一轮结构化结果”的完整对象，保留业务工具结果与真实说明文字，不含内置工具、结构化提示、校验错误；`...test_failed_attempt_and_a_correction_do_not_change_the_follow_up_basis`：插入失败运行后仍从最近成功对象追问，失败正文不进入依据。
- **B02 · 重试与变更** — `RetryTests.test_retry_uses_the_current_same_named_schema_and_keeps_the_old_object`：同名结构变更后重试，沿用原问题/上下文/类型名，重新授权（authorize 2 次）与预查（bind 预查 2 次），模型请求使用当前字段（`severity`），旧运行对象原样保留；类型下线后历史仍可读，重试 409 且无模型调用。

未验证/边界：
- 跨进程重启与 PostgreSQL 复验归 04（本单只在 SQLite 临时库与进程内验证，不勾选 04 的项）；真实模型联调未执行，属于规格允许的补充项。
- `after_result` 强制为可接收一个结果的异步可调用；旧 `after_saved` 保持原有兼容（包含返回 awaitable 的同步函数），仅静态校验其可接收一个参数。
- 与 03 的工具结果筛选联用（C 系列）不在本单验证，交 04 联调。
