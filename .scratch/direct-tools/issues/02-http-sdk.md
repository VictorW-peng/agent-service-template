# 02: HTTP／SDK 直连与安全输出

Status: done

Blocked by: None (can start immediately)

实施负责人为 `http`（`codex/direct-tools-02`）。与 01 共用应用生命周期、`RunToolkit`、`TemplateAgent._handle_error_tool_call` 和 `Invocation`。本单负责直连分支和按来源发布摘要，集成时统一预检入口。

## 交付目标

业务开发人员用同一个直连函数调用 HTTP 服务或厂商 SDK。业务代码可按函数引用取得完整结果。显式注册后，模型也能选择该函数，模型消息和用户可见记录只使用同一份公开结果。

复用 AgentScope 的 `FunctionTool`、现有运行与调用记录、原生 `httpx.AsyncClient` 和标准库。两种发起方共用参数检查和执行逻辑。本单负责直连函数的 SDK 预检错误处理和按调用来源发布摘要，保留普通函数及 MCP 摘要行为。不新增通用请求封装或函数注册表。

**规格依据**　[用户故事 9–16](../spec.md#user-stories) · [验收 07、08、10 及 09、11 的直连部分](../spec.md#验收清单)

**设计依据**　[直连函数接口](../design.md#直连函数接口) · [客户端如何交给函数](../design.md#客户端如何交给函数) · [关键流程 3–5](../design.md#关键流程) · [实施与回退顺序](../design.md#实施与回退顺序)

## 验收

- [x] **07 两种发起方**　业务代码通过 `run.call_direct` 调用未注册的 `@direct_tool` 函数，模型不可见且不能执行。将同一函数加入 `BusinessApp.local_tools`，缺少 `public_result` 时启动报错，补齐后模型可调用。回归普通本地函数和业务保存后钩子。
- [x] **07 参数边界**　核对模型只见业务参数，保留描述、必填项和默认值。两条路径均检查运行状态、权限和原始参数。伪造客户端、额外字段、无效 JSON 或可被 SDK 修正的错类型均不得到达下游。
- [x] **08 HTTP 示例**　提供最小示例及接入说明，用 `httpx.MockTransport` 核对实际目标、参数和结果。客户端由模板预绑定首参，首次合法调用才创建，同一工厂跨运行复用，不同服务并发不串用认证。绝对地址和重定向跨来源时发送前拒绝，应用退出后客户端已关闭。
- [x] **08、09 SDK 示例与超时**　提供同步和异步 SDK 示例及说明。异步直接等待，同步用 `asyncio.to_thread`。验证单次默认 20 秒、可配置时限和整轮截止时间。让同步调用延迟返回，其他请求和停止操作仍可处理，迟到结果不再发布。示例均不预装到默认助手。
- [x] **09 失败处理**　对 HTTP 和 SDK 注入拒绝、非法参数、超时和下游错误。业务能区分错误类别并决定必需或可选步骤的处理方式。执行前拒绝零调用，进入函数后超时或停止且无回执记为 `unknown`，不自动重放。
- [x] **10 业务结果**　在结果中放入私有标记。业务取得完整值并自行决定模型上下文，默认只留脱敏记录。显式 `summarize` 仅展示选定摘要，摘要无效或抛错时不展示，完整业务结果仍可用。已有 MCP 摘要来源保持正确。
- [x] **10 模型结果**　模型调用成功后仅执行一次 `public_result`，在生成工具消息前完成筛选。对照后续模型输入、实时事件、终稿、运行详情、会话历史和补读。筛选失败、SDK 预检拒绝或下游报错只给安全提示，任何入口均无私有标记或原始异常。
- [x] **11 调用记录**　按 `run_id`、`invocation_id` 对照下游次数和脱敏日志。每次调用各一条开始和结束记录，工具名、发起方、来源 `local` 和状态正确。事件补读不触发新调用，日志不含凭据和私有标记。

### 离线验证记录

2026-12-18，集成分支 `codex/direct-tools`，实现版本 `c4d0711`。以下各项均使用 `backend/` 下的 `uv run --locked python -m unittest discover -s tests`，本特性验收无跳过。另以 `uv run --locked python -` 运行两次离线验收脚本。一次从静态文件经默认入口调用本机 Streamable HTTP 与 SSE 测试端点，各收到一次请求。另一次用交付的 JSON 和 Python 示例、MockTransport 及可控模型在同一轮执行四个工具，两次缺参调用均被拦截，回放未重放，客户端已关闭。未连接外部服务。

全套共 274 项，267 项通过，6 项因未设置 `STORE_TEST_POSTGRESQL_URL` 跳过，1 项报错。`test_stalled_network_resets_only_the_slow_live_reader` 出现 SQLite 嵌套事务错误。在未修改的 `main`（`a16acd5`）用同一虚拟环境设置 `PYTHONPATH=tests` 后运行 `python -B -m unittest framework.test_live_stream`，7 项中同一项报相同错误。未修改存储和事件模块。

- 07　`test_business_only_after_saved`、`test_model_requires_projection_and_finite_timeout`、`test_model_sees_only_projected_results` 验证业务专用、模型注册和公开规则。`test_invalid_declarations_rejected_for_both_callers` 和 HTTP 签名用例验证保留首参、描述、默认值及错误输入拦截。
- 08　`test_http_origin_lifetime_and_model_schema` 验证懒创建、跨运行复用、跨来源请求与重定向拦截、关闭。另用 MockTransport 和示例 SDK 验证目标、认证、业务参数及返回值。
- 09-直连　`test_business_errors_and_summaries`、`test_http_failure_categories_and_no_replay`、`test_blocking_sdk_stop_and_deadline` 和异步迟到结果用例验证错误分类、线程隔离、停止及整轮时限，超时无重放和迟到输出。另用延迟 SDK 实测默认超时约 20 秒。
- 10　`test_business_errors_and_summaries`、`test_model_sees_only_projected_results` 验证业务完整结果与可选摘要独立，模型筛选一次。对照后续消息、实时事件、终稿、详情、历史与补读，筛选失败也未暴露私有标记。
- 11-直连　`test_direct` 核对业务与模型调用的运行标识、调用标识、来源 local、发起方、终态、下游次数及日志脱敏。
