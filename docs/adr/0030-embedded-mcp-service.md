---
status: accepted
---

# Agent 模板内置对内 MCP Service 暴露端与同仓协议统一

为消除按业务系统（如 MES、FDC）派生独立 MCP 工程带来的薄壳微服务爆炸与双模板维护成本，平台取消独立 MCP 服务模板，将 MCP 收敛为 [Agent 服务模板](../GLOSSARY.md) 内部的双向基础设施组件（[内置 MCP Service](../GLOSSARY.md)）。在保留既有出站 MCP 消费端（[ADR 0003](0003-nacos-sdk-subscriptions.md)、[ADR 0010](0010-mcp-service-sources.md)）的同时，本决策确立模板内嵌可选入站 `/mcp` 暴露端的隔离边界、授权复用、持久化防重放与同仓 Nacos 协议统一方案，并补充 [ADR 0024](0024-run-usage-and-tool-audit.md)、[ADR 0025](0025-tool-operation-confirmation.md) 与 [ADR 0026](0026-write-operation-identity.md)。

## 对内不对终端用户的挂载与安全隔离

内置 MCP 暴露端默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`），基于仓内锁定的 `mcp==2.3.0` 公开低阶服务 API（`mcp.server.lowlevel.Server` 与 `StreamableHTTPSessionManager`）实现，避免侵入 SDK 私有属性。

- **路径与中间件物理隔离**：开启后在同一 FastAPI/Uvicorn 进程挂载于固定根路径 `/mcp`（位于 `AGENT_API_PREFIX` 之外），完全绕开面向用户的 `RequestAccess` 中间件，独立由 `MCPSecurityMiddleware` 执行服务间 Bearer 校验（`AGENT_MCP_BEARER_TOKEN`）及 Host/Origin DNS 重绑定防护（`AGENT_MCP_ALLOWED_HOSTS` / `AGENT_MCP_ALLOWED_ORIGINS`），不解析浏览器 Cookie；反向代理严禁向终端用户暴露 `/mcp`。仅 `APP_ENV=local` 监听回环地址时允许省略 HTTP Bearer，非 local 环境缺失令牌直接阻止启动。
- **全环境严格核验调用级凭据**：入站 `/mcp` 在所有环境（含 `AGENT_AUTH_MODE=development`）均强制校验 `params._meta` 中的 `app/delegation` 与 `app/confirmation` 紧凑 HS256 JWT，绝不因本地开发模式跳过验签。支持独立 `AGENT_MCP_DELEGATION_SECRET`（未配置时回退既有 `MCP_DELEGATION_SECRET`，均要求不少于 32 位随机字符）及 `BusinessApp` 注入自定义 `mcp_delegation_verifier`；强制核对 `aud == AGENT_MCP_SERVICE_NAME`（默认取 `application.json` 的 `name`）及逗号分隔的 `AGENT_MCP_ALLOWED_ISSUERS`（默认 `agent-service-template`）。
- **单应用渐进边界**：本阶段不在模板内新增无模型纯工具启动模式（`AGENT_MCP_ONLY`），内置 `/mcp` 作为标准业务 Agent 应用的可选暴露能力交付；但 `exposed_mcp_tools` 允许引用不在 `local_tools` 中的纯集成函数，为后续演进保留同源定义基础。

## 同源工具声明、授权桥接与写回执强校验

在 `BusinessApp` 增加 `exposed_mcp_tools`（接受已声明策略的本地/直连函数或 `ExposedMCPTool(fn, required_scopes=..., authorize=..., output_policy=..., max_output_bytes=...)`），实现“写一次工具，同时供本 Agent 进程内调用与跨 Agent MCP 共享”：

- **同源工具、受控资源注入与 15 项错误信封**：所有暴露工具启用严格输入校验（拒绝未知顶层字段与非预期类型）、[ADR 0029](0029-system-integration-runtime.md) 的具名严格返回模型与 `ResultMeta`，对 `@direct_tool(resource=...)` 自动剥离仅位置客户端首参并在调用期注入受控 `HttpClient` 与守卫上下文（拒绝直接暴露未托管的旧式 `@direct_tool(http=factory)`），按最终成功响应紧凑 UTF-8 字节上限执行安全前缀裁剪或拒绝，错误统一以 `isError=true` 与 `_meta["app/tool_error"]`（复用 `PublicErrorCode` 15 项稳定公共码、`UpstreamExecutionState`、`request_id`、`business_code`）返回。
- **桥接应用授权与服务账号限制**：验证 `app/delegation` 与 `required_scopes` 后，用户委托默认桥接 `BusinessApp.access.decide`（工具级 `authorize` 钩子优先），必要时由 `output_policy` 在授权范围内收窄字段；服务账号（`sub_type="service"`）一律禁止写入，且仅在钩子显式批准并标记 `public_only=True` 时允许公共只读。
- **写工具启动期强校验与自动回执**：凡加入 `exposed_mcp_tools` 的 `WriteOperation` 工具，必须在启动校验阶段配置面向跨应用归属隔离的 `BusinessApp.mcp_receipt_provider`（底层可复用同一系统集成适配器，并提供 `ResultSource` 与带时区 `recorded_at`），缺失则阻止装配。存在暴露写工具时，框架自动在 `/mcp` 注册只读 `get_operation_receipt(operation_id)`，严格按 `(caller_app, subject_kind, subject_id, operation_id)` 隔离，无记录与归属不符统一返回 `found=false, receipt=null`。低风险免确认写工具仍必填 `app/operation_id`，需确认写工具强制核对基于 SDK 参数转换前原始 JSON 计算的 `args_digest` 并原子消费 `app/confirmation`。

## 持久化防重放、复用审计与同仓 Nacos 协议统一

- **复用数据库，消除内存限制与重复审计**：入站 `/mcp` 调用不写入绑定本应用会话的 `t_write_operation`，而是通过轻量 Alembic 迁移复用既有 `log_tool_audit`（扩展 `owner_kind` 支持 `service`，记录 `source='mcp_inbound'`、调用方 `app/run_id` / `app/invocation_id`、本端 `request_id` 与 `operation_id`）；一次性 `app/confirmation` 的 `jti` 防重放落库至新增轻量表 `t_mcp_confirmation_jti`（唯一约束原子消费并按过期窗口清理），在 PostgreSQL 多实例部署下天然具备跨实例防重放能力，不再引入第二套内存审计队列。
- **解耦 MCP 契约版本与业务应用版本**：暴露端使用独立的 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION`（开启 Nacos 注册时必填），配合 `scripts/mcp_contract_snapshot.py` 守卫对外工具契约，避免修改提示词或页面升级 `application.json` 时牵连消费方 Agent 的精确版本绑定。
- **同仓统一 Nacos 协议与默认降级**：暴露注册与消费订阅共用 `NACOS_BASE_URL` 配置体系、同源规范化完整 JSON Schema 比对以及统一 Streamable HTTP 端点元数据（`mcp-streamable` + `protocol` / `address` / `port` / `/mcp` `path`）。默认 `AGENT_MCP_NACOS_REQUIRED=false`，Nacos 临时故障或同版本契约冲突时不覆盖远端契约、不阻断主 Agent 对话与进程内工具，仅在 `/api/health` 标记 `mcp_service.nacos_status="error"|"conflict"`（`/mcp` 仍可静态直连）；显式开启 `AGENT_MCP_NACOS_REQUIRED=true` 时在注册失败或冲突时阻断启动。
- **彻底收敛为仓内自环回归**：将原跨仓联调场景整体迁入本仓 `pytest` 双实例自环集成测试（应用实例 A 出站 `RunTools` 直连应用实例 B 入站 `/mcp`），直接删除依赖外部兄弟仓库虚拟环境的旧 `scripts/joint_mcp/`，不再保留历史兼容壳。
