# Agent 模板内置对内 MCP Service 暴露端与同仓协议统一

> **状态　现行**　中间件与传输层分别防护，仅需确认的写入校验 `app/confirmation`。见[入站指南](../current/agent-service.md#内置-mcp-service-暴露端)。

为消除按业务系统（如 MES、FDC）派生独立 MCP 工程带来的薄壳微服务爆炸与双模板维护成本，平台取消独立 MCP 服务模板，将 MCP 收敛为 [Agent 服务模板](../GLOSSARY.md) 内部的双向基础设施组件（[内置 MCP Service](../GLOSSARY.md)）。在保留既有出站 MCP 消费端（[ADR 0003](0003-nacos-sdk-subscriptions.md)、[ADR 0010](0010-mcp-service-sources.md)）的同时，本决策确立模板内嵌可选入站 `/mcp` 暴露端的隔离边界、授权复用、持久化防重放与同仓 Nacos 协议统一方案，并补充 [ADR 0024](0024-run-usage-and-tool-audit.md)、[ADR 0025](0025-tool-operation-confirmation.md) 与 [ADR 0026](0026-write-operation-identity.md)。

## 对内不对终端用户的挂载与安全隔离

内置 MCP 暴露端默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`），基于仓内锁定的 `mcp==2.3.0` 公开低阶服务 API（`mcp.server.lowlevel.Server` 与 `StreamableHTTPSessionManager`）实现，避免侵入 SDK 私有属性。

- **路径与传输**　固定根路径 `/mcp` 独立于 `AGENT_API_PREFIX`，绕开 `RequestAccess`，不读取浏览器 Cookie。浏览器代理禁止转发该路径。`MCPSecurityMiddleware` 依次检查服务可用性（503）、Bearer（401）和精确路径（404）。仅 `local` 回环监听允许省略 `AGENT_MCP_BEARER_TOKEN`。MCP 传输层通过 `TransportSecuritySettings` 校验 Host（421）和 Origin（403）。这些 HTTP 拒绝不进入工具错误信封。
- **调用级凭据**　所有环境的 `tools/call` 都核验 `params._meta` 中的 `app/delegation`。默认验签使用 `AGENT_MCP_DELEGATION_SECRET` 或回退 `MCP_DELEGATION_SECRET`（去除首尾空白后至少 32 字符），核对 `aud` 和 `AGENT_MCP_ALLOWED_ISSUERS`，也可注入 `mcp_delegation_verifier`。写入必须提供 `app/operation_id`，仅需确认的写入另验 `app/confirmation`。暴露需确认的写工具时，即使自定义委托验签器也必须配置共享密钥。
- **装配边界**　内置端点随标准 Agent 应用启动。`exposed_mcp_tools` 可引用未列入 `local_tools` 的集成函数。

## 同源工具声明、授权桥接与写回执强校验

在 `BusinessApp` 增加 `exposed_mcp_tools`（接受已声明策略的本地/直连函数或 `ExposedMCPTool(fn, required_scopes=..., authorize=..., output_policy=..., max_output_bytes=...)`），实现“写一次工具，同时供本 Agent 进程内调用与跨 Agent MCP 共享”：

- **同源工具、受控资源注入与 15 项错误信封**：所有暴露工具启用严格输入校验（拒绝未知顶层字段与非预期类型）、[ADR 0029](0029-system-integration-runtime.md) 的具名严格返回模型与 `ResultMeta`，对 `@direct_tool(resource=...)` 自动剥离仅位置客户端首参并在调用期注入受控 `HttpClient` 与守卫上下文（拒绝直接暴露未托管的旧式 `@direct_tool(http=factory)`），按最终成功响应紧凑 UTF-8 字节上限执行安全前缀裁剪或拒绝，工具执行错误以 `isError=true` 与 `_meta["app/tool_error"]`（复用 `PublicErrorCode` 15 项稳定公共码、`UpstreamExecutionState`、`request_id`、`business_code`）返回。
- **桥接应用授权与服务账号限制**：验证 `app/delegation` 与 `required_scopes` 后，用户委托默认桥接 `BusinessApp.access.decide`（工具级 `authorize` 钩子优先），必要时由 `output_policy` 在授权范围内收窄字段；服务账号（`sub_type="service"`）一律禁止写入，且仅在钩子显式批准并标记 `public_only=True` 时允许公共只读。
- **写工具启动期强校验与自动回执**：凡加入 `exposed_mcp_tools` 的 `WriteOperation` 工具，必须在启动校验阶段配置面向跨应用归属隔离的 `BusinessApp.mcp_receipt_provider`（底层可复用同一系统集成适配器，并提供 `ResultSource` 与带时区 `recorded_at`），缺失则阻止装配。存在暴露写工具时，框架自动在 `/mcp` 注册只读 `get_operation_receipt(operation_id)`，严格按 `(application_id, subject_kind, subject_id, operation_id)` 隔离，无记录与归属不符统一返回 `found=false, receipt=null`。低风险免确认写工具仍必填 `app/operation_id`，需确认写工具强制核对基于 SDK 参数转换前原始 JSON 计算的 `args_digest` 并原子消费 `app/confirmation`。

## 持久化防重放、复用审计与同仓 Nacos 协议统一

- **复用数据库，消除内存限制与重复审计**：入站 `/mcp` 调用不写入绑定本应用会话的 `t_write_operation`，而是通过轻量 Alembic 迁移复用既有 `log_tool_audit`（扩展 `owner_kind` 支持 `service`，记录 `source='mcp_inbound'`、调用方 `app/run_id` / `app/invocation_id`、本端 `request_id` 与 `operation_id`）；一次性 `app/confirmation` 的 `jti` 防重放落库至新增轻量表 `t_mcp_confirmation_jti`（唯一约束原子消费并按过期窗口清理），由数据库保证跨实例防重放。入站调用在执行结束后写审计，失败记告警并保留调用结果。
- **解耦 MCP 契约版本与业务应用版本**：暴露端使用独立的 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION`（开启 Nacos 注册时必填），配合 `scripts/mcp_contract_snapshot.py` 守卫对外工具契约，避免修改提示词或页面升级 `application.json` 时牵连消费方 Agent 的精确版本绑定。
- **同仓统一 Nacos 协议与默认降级**：暴露注册与消费订阅共用 `NACOS_BASE_URL` 配置体系、同源规范化完整 JSON Schema 比对以及统一 Streamable HTTP 端点元数据（`mcp-streamable` + `protocol` / `address` / `port` / `/mcp` `path`）。默认 `AGENT_MCP_NACOS_REQUIRED=false`，Nacos 临时故障或同版本契约冲突时不覆盖远端契约、不阻断主 Agent 对话与进程内工具，仅在 `/api/health` 标记 `mcp_service.nacos_status="error"|"conflict"`（`/mcp` 仍可静态直连）；显式开启 `AGENT_MCP_NACOS_REQUIRED=true` 时在注册失败或冲突时阻断启动。
- **回归验证**　在本仓用两个应用实例联调，实例 A 通过出站 `RunTools` 调用实例 B 的 `/mcp`，核对授权、确认消费和回执隔离。
