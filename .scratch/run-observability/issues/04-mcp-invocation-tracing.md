# 04: MCP 审计与跨服务关联

Status: done

Blocked by: 03 工具调用审计

## 交付目标

业务预查与模型经静态或 Nacos 绑定调用 MCP 时，能逐次关联服务端记录。Agent 本地拦截与服务端收到后拒绝可区分。同名并发、连接复用及错误回执均不会串号。

## 分工与接口

04 实施者沿用 03 的许可与审计语义，在实际会话内复核工具契约、授权与活动状态。按设计 §6.3 统一使用 MCP-05/06 的单次调用协议，追踪用 `app/run_id`、`app/invocation_id`，受保护调用另用 `app/delegation`。同步业务接入指南、示例及原有测试断言，只写新键，不引入旧键回退或第二套签发逻辑。

在静态与 Nacos 路径按可信服务和工具原名解析 `BusinessApp.mcp_result_meta_aliases`。成功只读选定字段，失败按 §6.3 的白名单映射标准错误码。分别保留 Agent 派发、MCP 回执与源端状态。使用可控端点，不改 MCP 服务端。向 08 交接去除委托和业务正文的消息样例。

**规格依据**　[故事 3、16–21、23–25、28–30](../spec.md#user-stories) · [决策 1](../spec.md#1-模板自动采集普通用户沿用原有入口) · [决策 4](../spec.md#4-独立工具审计与故障处理) · [决策 5](../spec.md#5-追溯实际使用的资源) · [决策 6](../spec.md#6-跨服务关联) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.1 业务与部署接口](../design.md#21-业务与部署接口) · [3.1 标识和可见范围](../design.md#31-标识和可见范围) · [3.3 状态与一致性](../design.md#33-状态与一致性) · [5.4 资源使用记录](../design.md#54-资源使用记录) · [6.1 谁负责一次调用](../design.md#61-谁负责一次调用) · [6.2 授权、派发和回执](../design.md#62-授权派发和回执) · [6.3 MCP 单次调用契约](../design.md#63-mcp-单次调用契约) · [8 内部约束与实施顺序](../design.md#8-内部约束与实施顺序)

## 验收

本单汇总 D03、I05。向 07 提供两种 MCP 来源的记录，向 08 提供 Agent 侧实测契约。

- [x] **A03、C01、C04、C05、I05 · 两种来源**　从现有 API 发起预查和模型调用，覆盖允许、拒绝、契约变化、预写故障与发送前停止。未获许可时工具实收为零。沿用 01 的目录用例，静态和 Nacos 返回未注册名称时无原文泄露，合法工具可用。
- [x] **D02、D03、I05 · 逐次关联**　重复及并发调用同名工具，核对来源、版本、原名和两项追踪键。对照默认 `result_meta.request_id`、显式声明的别名 `metadata.request_id` 及失败的 `app/tool_error`。混入同名业务字段、非法或缺失请求号，确认只读约定位置，不回退或遍历。复用 HTTP 请求号仍能逐笔关联。结合 03 的直连结果核对 D03。
- [x] **C02、C03、I05 · 隔离与错序**　并发租约交错返回，串行复用客户端。预写中轮换委托，仅发送最终有效委托，撤回则本地拒绝。公开调用省略委托，握手、目录、参数和共享请求头无追踪或委托。变更追踪号不改变授权。按调用号匹配业务单号，复核失败不向业务钩子交付回执。
- [x] **C06、I05 · 失联**　端点完成模拟写入后丢失回执或超时，保留调用号和待核实状态。对照端点计数，确认既不因重新发现服务而重放，也不自动切换端点重试。
- [x] **C04、I05 · 两端判定**　同为 `not_sent` 时区分 `UNAUTHENTICATED`、`INVALID_ARGUMENT`、`ACCESS_DENIED` 与 `INTERNAL_ERROR`。同为 `ACCESS_DENIED` 时分别保留 `not_sent` 和 `completed`。`DEPENDENCY_TIMEOUT` 与 `unknown` 可并存。未知码不入库，不丢合法请求号和状态。审计或授权失败不触发端点离线、切换或重发，连接及授权绑定正常释放。

## 验证记录

2026-12-22，Windows、Python 3.13.9、项目锁定依赖。使用隔离 SQLite、可控模型与注册中心、模拟 HTTP 和本机回环 MCP 端点。工作树 `backend/` 中用主仓 `.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short --show-capture=no --disable-warnings` 选例。以下路径相对 `tests/framework/`。

- `459c138` 已合入 02。运行 `test_catalog.py`、`test_nacos.py`、`test_mcp_acceptance.py`、`test_mcp_transport.py`、`test_tool_results.py::McpToolResultTests`、`test_integrated_results.py::StructuredToolIntegrationTests`、`test_history_access.py::test_removed_mcp_binding_blocks_inference_or_commit`、`test_structured_results.py::RequestSelectionTests::test_same_named_mcp_cannot_enter_the_structured_model_catalog`、`fast/test_imports.py::ImportPolicy::test_repository`。118 项及 70 个子测试通过，1 条警告。
- `378fb31` 已合入 05。复验 `test_skill_scripts.py::test_script_deadline_reports_safe_failure_without_retry[lost_input]`、`test_mcp_transport.py::test_mcp_metadata_is_per_invocation_even_on_shared_http_clients`，以及 `test_mcp_acceptance.py::AcceptanceTests` 的 `test_failed_business_call_is_not_replayed_on_recovery`、`test_next_run_restores_only_registered_and_compatible_tools`、`test_prequery_and_model_recheck_final_grant_and_block_without_audit`、`test_failure_code_request_and_upstream_state_are_independent`。6 项及 12 个子测试通过，1 条警告。脚本输入放行不确定和 MCP 回执各自保留。

### 判据与交接

- **两种来源**　业务隐藏预查和模型共用两种绑定。拒绝、契约漂移、预写失败或确认丢失、预写中停止以及未装配授权审计时实收为零。未注册或契约不匹配的工具名未进入受限记录与目录日志，获准工具仍可用。
- **逐次关联**　向 07 交接的静态来源记录为 `static / equipment / NULL / status`，Nacos 为 `nacos / equipment / 1.2 / status`。均按运行号与调用号匹配。默认与别名只取指定位置，缺失或非法时留空。结合 [03 的直连实测](03-tool-invocation-audit.md#验证记录) 覆盖 D03。
- **隔离与错序**　同名业务调用按 2、1、3 返回，前两次租约独立，第三次复用第二个客户端。HTTP 请求号均为 `shared`，各笔 MCP 请求号及业务单号按调用号匹配。追踪号各异，权限仍按原来源、发起方与参数判断。握手、目录、参数及共享头没有携带追踪和委托。仅发送最终委托，撤回时拒发，公开调用无委托。结果复核失败时保留成功事实，钩子无回执。
- **失联**　模拟操作完成后断开，存在同版本备用端点且重新发现服务，实收仍为一次。超时保留 `dispatched / unknown / timeout`。结果写入失败保留 `uncertain / pending`。均未自动重放。
- **两端判定**　四种标准错误对应同一 `not_sent`，`ACCESS_DENIED` 可对应 `not_sent` 或 `completed`，`DEPENDENCY_TIMEOUT` 可对应 `unknown`。未知错误码不入库，合法请求号与状态仍可读。授权和审计故障未使服务下线。HTTP 与 SSE 退出会话后保持本地异常类型，后续调用正常。

向 08 提供以下脱敏字段片段，运行号和调用号用示意值替换，已删除委托、业务参数及正文。仅作 Agent 侧契约核对。真实服务 J01 归 08，本单未连接真实服务。

```json
{"method":"tools/call","params":{"name":"status","_meta":{"app/run_id":"run-1","app/invocation_id":"call-1"}}}
```

```json
{"structuredContent":{"result_meta":{"request_id":"tool-1"}}}
```

```json
{"isError":true,"_meta":{"app/tool_error":{"request_id":"deny.1","code":"ACCESS_DENIED","execution_state":"not_sent"}}}
```
