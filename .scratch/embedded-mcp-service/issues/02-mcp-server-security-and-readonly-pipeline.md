# 02: 工具编译、`/mcp` 安全隔离与只读七阶段调用管线

Status: done

Blocked by: 01: 内置 MCP 声明、配置预检、Alembic 0010 迁移与持久化存储端口

## What to build

打通内置 `/mcp` Streamable HTTP 服务端的端到端只读调用闭环，使业务团队声明一次进程内只读工具即可安全、隔离地共享给其他 Agent 或开发工具消费：

1. **同源工具编译与契约强校验**：在启动阶段将 `BusinessApp.exposed_mcp_tools`（支持同时引用 `local_tools` 与纯集成函数，或使用 `ExposedMCPTool` 包装）编译为标准工具清单——自动剥离 `@direct_tool(resource=...)` 仅位置客户端首参并验证资源已登记、启动期直接拒绝暴露旧式 `@direct_tool(http=factory)` 函数、递归核验严格返回模型（`extra="forbid"`、禁裸 `dict`/`Any`、顶层必含 `ResultMeta`）、拒绝未配工具级 `authorize` 且应用无 `BusinessApp.access` 的配置，并生成顶层 `additionalProperties: false` 的 `inputSchema`、`outputSchema` 与标准读写注解。
2. **精确 `/mcp` 挂载、传输隔离与健康摘要**：基于仓内 `mcp==2.3.0` 公开低阶服务接口与会话管理器，仅在开启开关时以精确路径 `/mcp` 挂载（零 307 尾斜杠重定向），完全绕开面向用户的 `RequestAccess` 中间件与浏览器 Cookie；独立安装 `/mcp*` 安全中间件强制常量时间服务间 Bearer 校验（401 + `WWW-Authenticate: Bearer`，仅 `local` 回环可省）、结合 SDK 传输安全设置实施 Host（421）与 Origin（403）DNS 重绑定防护、清洗 HTTP `X-Request-ID` 且与工具公开 `request_id` 隔离，并对 SDK/传输层错误日志实施脱敏；扩展 `/api/health` 输出非敏感 `mcp_service` 摘要并联动停机就绪 503。
3. **全环境委托验签、授权桥接与只读七阶段管线**：在所有环境（含 `local` 与 `AGENT_AUTH_MODE=development`）强制校验 `params._meta["app/delegation"]` HS256 JWT（支持多 `iss` 白名单、精确 `aud`、TTL/时钟偏差及自定义 `mcp_delegation_verifier`）；校验原始参数严格输入、核对 `required_scopes`、默认将用户委托桥接至 `BusinessApp.access.decide`（工具级 `authorize` 优先）并强制服务账号只读必须经显式批准且 `result_scope["public_only"] is True`；执行期绑定 `app_resources_context`、`integration_call_context`（含 `before_http` 只读防写标记守卫与对账头上下文）、`tool_identity`、`current_mcp_access_context` 并注入受控 `HttpClient`；支持 `OutputPolicy` 不变量复核、紧凑 UTF-8 字节计量与 `ListResult` 二分前缀裁剪（`size_limit`、保留可信 `total`、仅当 `page_info is not None` 时重置游标）、可选 `summary_builder` 超限丢弃、15 项 `PublicErrorCode` + `_meta["app/tool_error"]` 失败信封、`log_tool_audit` 独立落盘，以及接入 `ExecutionSupervisor` 在共享 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内排空在途 `/mcp` 调用。

## 规格与设计依据

- **规格依据**：[用户故事 1–5、12–14、16–18、20、23](../spec.md#user-stories) · [实现决策 1–4、6、7（健康与停机）](../spec.md#implementation-decisions) · [验收清单 EM02、EM03、EM04、EM06（只读审计）、EM09（停机排空）](../spec.md#验收清单)
- **设计依据**：[§2.1 `/mcp` 挂载与安全接缝](../design.md#21-mcp-挂载方式与安全中间件接缝) · [§2.3 工具编译与管线](../design.md#23-工具编译与入站调用管线深度模块-mcptoolruntime) · [§3.1–3.2 新增与改动模块](../design.md#3-目标目录改动落点与单向依赖矩阵) · [§5.2 健康契约](../design.md#52-apihealth-增量字段与就绪判定) · [数据结构 §2–3 审计与 15 项错误映射](../design.md#3-15-项错误信封与异常映射) · [关键流程 1 与 3](../design.md#1-入站-mcp-toolscall-七阶段执行时序)

### 对后续工单的交接契约

- 向 `03` 提供已跑通的 `compile_exposed_tools`、`MCPToolRuntime`（7 阶段执行骨架、原始 JSON `args_digest`、上下文与 `before_http`/`on_write_dispatch` 挂载点）及 `MCPServiceHandle`，供其直接接入写确认消费、自动回执工具与双实例自环回归。
- 向 `04` 提供规范化工具契约输出、`MCPServiceHandle` 启停/健康挂点（`nacos_status` 更新入口）与 `/api/health` 的 `mcp_service` 摘要。

## 验收

本单承接 `EM02`、`EM03`、`EM04`、`EM06`（只读审计）与 `EM09`（停机排空）。

- [x] **路径隔离与传输安全防护（EM02）**：开启 `/mcp` 后精确响应 `POST/GET/DELETE /mcp` 且无 307 重定向；携带浏览器 Cookie 无法绕过 Bearer 校验；缺/错 Bearer 返回 HTTP 401 + `WWW-Authenticate: Bearer`（仅 `local` 回环可省）；非法 `Host` 返回 421、非法 `Origin` 返回 403；HTTP `X-Request-ID` 与 `result_meta.request_id` 严格分离。
  - 验证：`pytest -q tests/framework/test_mcp_service_server.py tests/framework/test_api_prefix.py`（通过；覆盖 `test_default_disabled_health_reports_mcp_service_disabled`、`test_mcp_path_isolation_bearer_cookie_host_origin_and_request_id`、`test_mcp_streamable_http_end_to_end_security_auth_audit_and_zero_jwt_log_leak`）。
- [x] **全环境委托验签、授权桥接与服务账号红线（EM03）**：即使在 `APP_ENV=local` 且 `AGENT_AUTH_MODE=development` 下，缺失、过期、错 `aud`、错 `iss` 或篡改签名的 `app/delegation` 均返回 `UNAUTHENTICATED`（`not_sent`）；验证多签发方白名单、回退 `MCP_DELEGATION_SECRET` 与自定义 `mcp_delegation_verifier`；验证 `required_scopes`、用户委托桥接 `AccessPolicy.decide`（工具级 `authorize` 优先）以及服务账号只读仅在显式 `public_only=True` 时放行。
  - 验证：`pytest -q tests/framework/fast/test_mcp_service_rules.py tests/framework/test_mcp_service_server.py`（通过；覆盖 `test_hs256_delegation_verifier_validates_claims_issuers_alg_ttl_and_skew`、`test_mcp_tool_runtime_7_stage_pipeline_auth_bridge_service_redline_and_audit`、`test_mcp_streamable_http_end_to_end_security_auth_audit_and_zero_jwt_log_leak`、`test_mcp_custom_delegation_verifier_without_shared_secret`）。
- [x] **同源编译、`@direct_tool(resource=...)` 注入、严格输入、裁剪与 15 错误信封（EM04）**：验证 `exposed_mcp_tools` 支持引用 `local_tools` 与纯集成函数；验证 `@direct_tool(resource=...)` 自动剥离仅位置客户端首参并在调用期注入受控 `HttpClient` 且旧式 `@direct_tool(http=factory)` 在启动期被拒绝；验证未知顶层键与错基础类型返回 `INVALID_ARGUMENT`（不回显输入值）；验证 `OutputPolicy` 篡改元数据/条数被拦截为 `INTERNAL_ERROR`；验证列表字节二分裁剪标记 `size_limit`、保留可信 `total`、仅在 `page_info is not None` 时重置游标（非分页列表保持 `page_info=None`）、单条超限返回 `OUTPUT_TOO_LARGE` 与 `summary_builder` 超限丢弃；验证错误以 `isError=true` + `_meta["app/tool_error"]` 返回 15 项 `PublicErrorCode` 与 `UpstreamExecutionState`，日志零 JWT 泄露。
  - 验证：`pytest -q tests/framework/fast/test_imports.py tests/framework/fast/test_mcp_service_rules.py tests/framework/test_mcp_service_server.py`（通过；覆盖 `ImportPolicy` 103 subtests、`test_validation_strict_return_models_direct_tool_stripping_and_input_precheck`、`test_results_output_policy_truncation_summary_and_15_error_envelopes`、`test_compile_exposed_tools_validates_all_startup_invariants`、`test_startup_rejects_legacy_direct_tool_http_and_missing_auth_policy`、`test_mcp_strict_input_and_list_truncation_over_streamable_http`）。
- [x] **只读审计落盘与共享停机排空（EM06、EM09）**：验证每次入站只读调用落盘 `log_tool_audit`（含 `source='mcp_inbound'`、调用方关联标识、本地唯一 `invocation_id`、本端 `request_id`、授权/结果与 `upstream_state`）；验证收到停机信号后 `/api/health` 立即返回 503、拒绝新入站调用并在共享 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内排空在途 `/mcp` 调用后优雅关闭。
  - 验证：`pytest -q tests/framework/test_mcp_service_server.py tests/framework/test_mcp_service_store.py tests/framework/test_shutdown.py tests/framework/test_integration_resources.py tests/framework/test_service.py`（114 passed, 2 skipped [Linux-only on Windows], 103 subtests passed）。
