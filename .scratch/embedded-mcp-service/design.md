# MVP 任务 12 · 内置 MCP Service 服务间暴露端与同仓协议统一 设计

规格：[spec.md](spec.md)　｜　设计状态：待评审　｜　评审人：待填　｜　工时：待填

评审可从[核心接口取舍](#2-核心接口取舍design-it-twice)、[模块目录与依赖矩阵](#3-目标目录改动落点与单向依赖矩阵)、[公开扩展接口](#4-公开扩展接口appextensions)、[数据库迁移与存储端口](#1-数据库迁移alembic-0010_embedded_mcp_service)、[关键流程时序](#关键流程)或[验收覆盖矩阵](#3-验收覆盖矩阵em01em09--用户故事-124)进入。

## 模块与接口

### 1. 设计依据与现状核对

按 [spec.md](spec.md)、[术语表](../../docs/GLOSSARY.md)、[ADR 0029](../../docs/adr/0029-system-integration-runtime.md) 和 [ADR 0030](../../docs/adr/0030-embedded-mcp-service.md) 实施，直接建立在已合入 `main`（`7a6e4aa`）的任务 11 系统集成运行时底座之上。经逐项对照现行代码，**未发现与已确认方向冲突的分歧**，核对出的关键源码锚点如下：

| 核对项 | 现行代码事实（`main` `7a6e4aa`） | 本设计处理 |
| --- | --- | --- |
| `mcp==2.3.0` 公开服务端接口 | `mcp.server.lowlevel.Server` 原生支持 `on_list_tools` / `on_call_tool`；`StreamableHTTPSessionManager` 原生支持 `TransportSecuritySettings`（Host/Origin 防护）与 `async with session_manager.run()`；`ServerRequestContext` 直接暴露原始 `meta` 与 `CallToolRequestParams.arguments`。 | 全部基于公开接口实现，零侵入私有 `_mcp_server` 属性，且在 SDK 类型转换前即可提取 `params._meta` 与原始 JSON 参数计算 `args_digest`。 |
| 路由与用户鉴权隔离 | `api/access.py:RequestAccess` 对不在 `api_prefix` 下的路径直接透传；Starlette `app.mount("/mcp", ...)` 会对 `POST /mcp` 发 307 重定向至 `/mcp/`（会破坏 `follow_redirects=False` 的 MCP 客户端）。 | 以精确路径 `Route("/mcp", ...)` 挂载 `StreamableHTTPASGIApp`（零 307 重定向），并在外层加装仅拦截 `/mcp` 与 `/mcp/*` 的 `MCPSecurityMiddleware`，启动校验禁止 `AGENT_API_PREFIX` 与 `/mcp` 重叠。 |
| 复用任务 11 运行时与错误码 | `framework/integrations/` 已导出 `UpstreamExecutionState`、与 `mcp_transport._ERROR_CODES` 完全一致的 15 项 `PublicErrorCode`、`ListResult(result_meta, page_info)`、`IntegrationCallContext(before_http, on_write_dispatch)`、`AppResources` 与 `ExecutionSupervisor`；`test_imports.py` 禁止 `integrations` 导入 `mcp`。 | `framework/mcp_service/` 向下复用 `integrations`（保持 `integrations` 零 `mcp` 依赖）；声明类型独立放在 `mcp_service/declarations.py` 供 `extensions` 重导出。 |
| Nacos SDK 3.2.0 行为与端点结构 | `tools/nacos.py` 已解决 SDK 3.2.0 日志泄密、隐藏登录任务、`_PasswordAuth` 与 `redo_service.close_client()` 退出卡顿；`resolve()` 要求 `protocol="mcp-streamable"` 及端点含 `protocol`/`address`/`port`/`path`；`v2.nacos.ai` `McpServerBasicInfo` 原生支持 `protocol`、`frontProtocol`、`remoteServerConfig(exportPath="/mcp", frontEndpointConfigList=[...])`。 | 将 `tools/nacos.py` 中的 SDK 3.2.0 建连与关闭加固提取为共享内部模块 `tools/nacos_sdk.py`，供出站消费端与入站发布端共用，并直接复用 `tools/mcp_transport.py:contract` / `contracts_match`。 |
| 审计表与写回执对接 | `log_tool_audit` 已有 `run_no`、`invocation_id`、`related_invocation_id`、`owner_kind`（当前仅 `user`/`development`）、`request_id`、`operation_id`、`upstream_state`；出站 `agentscope/mcp_receipts.py` 校验 `OperationReceipt(operation_id, execution_state, recorded_at, public_message, business_reference)`。 | 通过 Alembic `0010` 扩展 `log_tool_audit.owner_kind` 支持 `'service'` 并新增 `t_mcp_confirmation_jti` 持久化防重放表；暴露写工具强制 `BusinessApp.mcp_receipt_provider` 输出精确匹配的 `OperationReceiptResult`。 |
| 旧跨仓联调脚本 | 仓库根级存在依赖外部兄弟仓虚拟环境的 `scripts/joint_mcp/`（5 个文件，仓库内无其他代码引用）。 | 完整迁入仓内 `pytest` 双实例自环回归后直接删除 `scripts/joint_mcp/`，不保留兼容壳。 |

---

### 2. 核心接口取舍（Design-It-Twice）

按 `codebase-design` 的**深度（Depth）**、**接缝（Seam）**、**杠杆（Leverage）**与**局部性（Locality）**原则，对四处关键模块接口进行双方案对比并给出选型：

#### 2.1 `/mcp` 挂载方式与安全中间件接缝

- **方案 A（`app.mount("/mcp", StarletteSubApp)`）**：Starlette 对子挂载无尾斜杠请求会返回 `307 /mcp/`，与严禁重定向的 MCP 客户端冲突；且 `/mcp/unknown` 路径错误处理分散。
- **方案 B（精确 `Route("/mcp", ...)` + 独立 ASGI `MCPSecurityMiddleware` 接缝，推荐采纳）**：
  - 仅在 `AGENT_MCP_SERVICE_ENABLED=true` 时注册 `Route("/mcp", endpoint=StreamableHTTPASGIApp(session_manager), methods=["GET", "POST", "DELETE"])`；
  - `MCPSecurityMiddleware` 包裹在 ASGI 应用栈中且严格仅对 `path == "/mcp" or path.startswith("/mcp/")` 生效：先校验/清洗 HTTP `X-Request-ID`、常量时间校验 `Authorization: Bearer <AGENT_MCP_BEARER_TOKEN>`（失败直接 401 + `WWW-Authenticate: Bearer`，绝不解析 Cookie）、将未匹配 `/mcp` 精确路径的子路径返回 404，再把合法请求交给 `StreamableHTTPSessionManager` 执行 `TransportSecuritySettings`（Host 421 / Origin 403）与 MCP 会话调度。
  - **选型理由**：零 307 重定向、零侵入 `RequestAccess`、所有 `/mcp*` 探测统一落入单一安全接缝（高局部性）。

#### 2.2 持久化存储接缝（`t_mcp_confirmation_jti` 与 `log_tool_audit`）

- **方案 A（`framework/mcp_service/` 直接依赖 SQLAlchemy 表与 `AsyncEngine`）**：打破仓库中“协议/业务执行层不直接依赖 ORM”的分层习惯，导致纯协议/鉴权/裁剪单测必须拉起数据库。
- **方案 B（极简两方法 `MCPStore` Protocol 接缝 + `DBMCPStore` 适配器，推荐采纳）**：
  - 在 `framework/mcp_service/store.py` 定义仅含 2 个异步方法的 `MCPStore` Protocol：
    1. `consume_confirmation_jti(*, issuer, audience, jti, expires_at, now) -> bool`
    2. `record_inbound_audit(record: InboundAuditRecord) -> None`
  - 提供两个真实适配器：① 生产适配器 `DBMCPStore`（`framework/db/mcp_store.py`，由 `bootstrap.py` 注入同一 `engine` 与 `app_id`，SQLite 与 PostgreSQL 通用原子插入与过期清理）；② 轻量测试适配器 `MemoryMCPStore`（供快速规则单测毫秒级验证，真实集成与多实例重放测试使用 `DBMCPStore`）。
  - **选型理由**：2 个真实适配器证明接缝合理，保持 `framework/mcp_service/` 零 SQLAlchemy / Alembic 依赖，测试杠杆极高。

#### 2.3 工具编译与入站调用管线（深度模块 `MCPToolRuntime`）

- **方案 A（复用 `agentscope.tool.FunctionTool` 或 `FastMCP` 装饰器）**：引入对 `agentscope` 的禁止依赖，或由高层装饰器在 `args_digest` 计算和严格输入检查前擅自转换参数类型。
- **方案 B（纯 Pydantic/Inspect 编译器 + 统一 7 阶段管线，推荐采纳）**：
  - 启动期 `compile_exposed_tools(...)` 一次性完成全部静态校验（剥离 `@direct_tool(resource=...)` 仅位置客户端首参、拒绝旧式 `@direct_tool(http=...)`、递归校验严格返回模型与 `ResultMeta`、校验 `WriteOperation` 必配 `mcp_receipt_provider`、自动编译 `get_operation_receipt` 并生成不可变 `CompiledMCPTool` 与规范化 `tools/list` 清单）。
  - 运行期 `MCPToolRuntime.call_tool(name, raw_arguments, meta)` 作为唯一深度入口，按固定 7 阶段执行：生成公开 `request_id` 与本地唯一 `audit_invocation_id` → 委托验签 → 原始参数摘要与严格输入校验 → 授权判定（含服务账号红线与 `AccessPolicy.decide` 桥接） → 写操作 `operation_id` / `app/confirmation` 原子消费 → 绑定 `app_resources_context` / `integration_call_context` / `tool_identity` / `mcp_access_context` 执行（附着于应用 `ExecutionSupervisor` 的专用 `CallRunner` 管控停机排空） → `OutputPolicy` / 字节二分裁剪 / 15 项错误信封封装与 `record_inbound_audit` 落盘。
  - **选型理由**：调用方（`Server.on_call_tool` 与单元测试）只需面对极窄的 `list_tools()` / `call_tool()` 两个方法，全部安全与契约不变量集中在单一局部实现内。

#### 2.4 Nacos SDK 3.2.0 客户端复用接缝

- **方案 A（在 `framework/mcp_service/` 复制一份 `NacosAIService` 建连与关闭逻辑）**：日志过滤、登录任务清理与 `redo_service.close_client()` 补丁出现双份漂移。
- **方案 B（提取共享 `framework/tools/nacos_sdk.py`，推荐采纳）**：将 `tools/nacos.py` 中与业务绑定解析无关的 SDK 3.2.0 配置校验（`NACOS_BASE_URL`、gRPC 端口范围、密码认证）、日志脱敏过滤器、`_PasswordAuth`、以及 `open_nacos_ai_service` 生命周期上下文抽到 `tools/nacos_sdk.py`，由出站 `tools/nacos.py` 与入站 `mcp_service/nacos_publisher.py` 共同复用。

---

### 3. 目标目录、改动落点与单向依赖矩阵

以下路径以 `backend/` 为根，`F/` 表示 `app/framework/`。

#### 3.1 新增内置 MCP 服务端子包（`app/framework/mcp_service/`）

| 文件 | 职责与核心模块 |
| --- | --- |
| `F/mcp_service/__init__.py` | 包导出与装配入口（`build_mcp_service`、`MCPServiceHandle`）。 |
| `F/mcp_service/declarations.py` | 零运行时/ORM/Web 依赖的公开业务声明类型：`SubjectKind`、`MCPPrincipal`、`MCPAccessContext`、`MCPAccessDecision`、`OperationConflictError`、`OperationReceipt`、`OperationReceiptResult`、`MCPDelegationVerifier`、`MCPReceiptProvider`、`OutputContext`、`OutputPolicy`、`ExposedMCPTool`、`current_mcp_access_context`。 |
| `F/mcp_service/config.py` | `MCPServiceSettings`：读取并校验 17 个 `AGENT_MCP_*` 环境变量、回退 `MCP_DELEGATION_SECRET`、解析 `AGENT_MCP_ALLOWED_ISSUERS` / `ALLOWED_HOSTS` / `ALLOWED_ORIGINS` 及回环地址判定。 |
| `F/mcp_service/store.py` | `InboundAuditRecord` 数据结构与 `MCPStore` Protocol（`consume_confirmation_jti`、`record_inbound_audit`）。 |
| `F/mcp_service/credentials.py` | `arguments_digest(raw_args)`（原始 JSON 规范 SHA-256）、内置 HS256 `HS256DelegationVerifier`（支持多 `iss` 白名单、精确 `aud`、TTL/时钟偏差强校验）与 `ConfirmationConsumer`（基于 `MCPStore` 原子消费 `jti`）。 |
| `F/mcp_service/validation.py` | 严格返回模型递归检查（`extra="forbid"`、禁 bare `dict`/`Any`、必含 `ResultMeta`）、`@direct_tool(resource=...)` 首参剥离与旧式 `http=` 拒绝、严格输入 `inputSchema`（`additionalProperties: false`）与原始 JSON 类型预检、`ToolAnnotations` 生成。 |
| `F/mcp_service/results.py` | 成功结果构建、`OutputPolicy` 不变量复核、紧凑 UTF-8 `CallToolResult` 字节计量、`ListResult` 二分最长前缀裁剪（`size_limit`、保留 `total`、仅当 `page_info is not None` 时重置游标）、`summary_builder` 安全执行，以及 15 项 `PublicErrorCode` + `_meta["app/tool_error"]` 失败信封构造。 |
| `F/mcp_service/compiler.py` | `CompiledMCPTool`、`compile_exposed_tools(...)`（启动期全量校验 + 自动注册只读 `get_operation_receipt` + 导出规范化 `ToolContract` 列表供 `tools/list`、Nacos 注册与契约快照脚本复用）。 |
| `F/mcp_service/pipeline.py` | `MCPToolRuntime`：7 阶段调用执行、默认桥接 `BusinessApp.access.decide`、服务账号只读红线、`before_http` / `on_write_dispatch` 入站写守卫、`app_resources_context` / `integration_call_context` / `tool_identity` 绑定、`ExecutionSupervisor` 排空联动与审计落盘。 |
| `F/mcp_service/security.py` | `MCPSecurityMiddleware`（独立 Bearer 鉴权、`/mcp*` 路由隔离、`X-Request-ID` 清洗与响应头回写、无 Cookie 解析）及日志脱敏过滤器（过滤 `mcp.server.*` / `httpx` 载荷日志）。 |
| `F/mcp_service/server.py` | 基于 `mcp.server.lowlevel.Server` + `StreamableHTTPSessionManager` + `TransportSecuritySettings` 的传输封装、`MCPServiceHandle`（暴露 `asgi_app`、`health_status()`、`start()`、`begin_shutdown()`、`close()`）。 |
| `F/mcp_service/nacos_publisher.py` | `MCPNacosPublisher`：复用 `tools/nacos_sdk.py` 与 `tools/mcp_transport.py:contracts_match`，实现精确版本查询、发布 `mcp-streamable` + `/mcp` 端点元数据、同版本冲突保护（绝不覆盖）、默认降级与 `AGENT_MCP_NACOS_REQUIRED=true` 强失败、以及停机下线。 |

#### 3.2 既有框架、数据库、脚本与示例改动落点

| 文件 | 改动内容 |
| --- | --- |
| `F/tools/nacos_sdk.py`（新增）与 `F/tools/nacos.py`（重构复用） | 从 `tools/nacos.py` 抽离共享 Nacos SDK 3.2.0 建连配置、脱敏日志过滤、`_PasswordAuth` 与 `open_nacos_ai_service` 生命周期管理；出站 `NacosRegistry` 改为调用该共享模块，行为 100% 不变。 |
| `F/db/schema.py` | ① `audits`（`log_tool_audit`）表的 `ck_log_tool_audit_owner` 扩展为 `owner_kind IN ('user','development','service')`；② 新增表 `mcp_confirmation_jtis`（`t_mcp_confirmation_jti`）。 |
| `F/db/alembic/versions/0010_embedded_mcp_service.py`（新增） | 创建 `agent_app.t_mcp_confirmation_jti` 表与过期索引；通过 `batch_alter_table` 放宽 `log_tool_audit.ck_log_tool_audit_owner` 允许 `'service'`；提供带数据保护检查的 `downgrade()`。 |
| `F/db/permissions.py` | `REQUIRED_TABLE_PRIVILEGES` 新增 `mcp_confirmation_jtis.fullname: ("SELECT", "INSERT", "DELETE")`（复合自然主键无序列，无需新增 `sequence_columns`）。 |
| `F/db/mcp_store.py`（新增） | 实现 `DBMCPStore`（满足 `MCPStore` Protocol），负责 `t_mcp_confirmation_jti` 原子插入+过期清理与 `log_tool_audit` 独立入站审计写入（SQLite 与 PostgreSQL 一致）。 |
| `F/config/environment.py` 与 `backend/.env.example` | `CONFIG_KEYS` 新增 17 个 `AGENT_MCP_*` 变量；`.env.example` 按规范补全中文说明、单位与敏感标记（`AGENT_MCP_BEARER_TOKEN` 与 `AGENT_MCP_DELEGATION_SECRET` 标“敏感”并留空）。 |
| `F/extensions.py` 与 `app/extensions.py` | 重导出 `mcp_service.declarations` 全部公开类型与 `current_mcp_access_context`；`BusinessApp` 新增 `exposed_mcp_tools: tuple[Callable | ExposedMCPTool, ...] = ()`、`mcp_delegation_verifier: MCPDelegationVerifier | None = None`、`mcp_receipt_provider: MCPReceiptProvider | None = None`。 |
| `F/api/app.py` | ① `/api/health` 新增 `"mcp_service": state.mcp_service_health()`，并把 `mcp_service_ready` 纳入 HTTP 200/503 就绪判定；② 当 `mcp_service_asgi` 非空时，在固定 `/mcp` 注册精确 `Route("/mcp", ...)` 并在应用外层安装 `MCPSecurityMiddleware`。 |
| `app/bootstrap.py` | ① `validate_business` 校验新字段类型及调用 `compile_exposed_tools` 执行静态装配校验；② `_runtime_settings` 校验 `MCPServiceSettings`、`api_prefix` 非 `/mcp` 冲突及暴露 `@direct_tool(resource=...)` 的资源已登记；③ `check_production` 纳入上述全部预检（含非 local 必配 Bearer/密钥/Host 与 Nacos 必填项）；④ `lifespan` 在开启时构建 `DBMCPStore`、`MCPServiceHandle`，启动 `session_manager.run()` 与可选 `MCPNacosPublisher`，停机时按“撤销就绪 → 关闭 Nacos 注册 → `ExecutionSupervisor` 排空在途 `/mcp` 与集成调用 → 关闭 `session_manager` → 关闭 `AppResources`”顺序退出。 |
| `app/serve.py` | `AgentServer.shutdown()` 在置 `shutting_down=True` 与 `supervisor.stop_admission()` 时同步触发 `mcp_service.begin_shutdown()`（确保 `/api/health` 立即 503 且拒绝新入站 `/mcp` 请求）。 |
| `backend/scripts/mcp_contract_snapshot.py`（新增） | 开发/CI 期契约快照工具：加载 `app.business.application` 编译 `exposed_mcp_tools`（含自动注册的 `get_operation_receipt`），导出规范化 `tools/list` 快照并与目标 JSON 比对（默认 diff 非零退出，`--write` 显式写入）；不在 `Dockerfile` / `release.py` 运行时打包列表中。 |
| `examples/equipment-integration/`（扩展） | 补充 `mcp_receipt_provider` 与 `exposed_mcp_tools` 示范（工具内部优先读取 `current_mcp_access_context()` 的授权厂区，进程内回落既有逻辑），在 `verify.py` 增补内置 `/mcp` 服务间调用闭环校验。 |
| `scripts/joint_mcp/`（**彻底删除**） | 整体删除该目录（5 个旧跨仓脚本），不保留兼容壳。 |

#### 3.3 静态导入依赖矩阵更新（`backend/tests/framework/fast/test_imports.py`）

```python
DEPENDENCIES = {
    "runtime": (),
    "config": (),
    "integrations": (*CONTRACTS, "config"),
    "prompts": (*CONTRACTS, "config"),
    "mcp_service": (*CONTRACTS, "config", "integrations", "tools"),
    "extensions": (*CONTRACTS, "db.declarations", "prompts.declarations", "integrations", "mcp_service.declarations"),
    "knowledge": (*CONTRACTS, "config"),
    "api": ("runtime", "extensions", "knowledge", "integrations", "mcp_service"),
    "agentscope": (*CONTRACTS, "extensions", "tools", "config", "knowledge", "prompts", "integrations"),
    "tools": ("config",),
    "db": (*CONTRACTS, "config", "mcp_service.store"),
    "outputs": ("runtime", "extensions"),
}
```

第三方库禁令同步扩展：
- `app/framework/integrations/` 继续禁止 `agentscope`、`fastapi`、`starlette`、`sqlalchemy`、`alembic`、`mcp`；
- `app/framework/mcp_service/declarations.py` 与 `store.py` 禁止 `agentscope`、`fastapi`、`starlette`、`sqlalchemy`、`alembic`、`mcp`；
- 整个 `app/framework/mcp_service/` 禁止 `agentscope`、`sqlalchemy`、`alembic`（仅 `security.py` / `server.py` 允许使用 `starlette` 与 `mcp`，`nacos_publisher.py` 仅经 `tools/nacos_sdk.py` 接触 Nacos SDK）。

---

### 4. 公开扩展接口（`app.extensions`）

| 分类 | 接口签名与契约要点 |
| --- | --- |
| **应用级暴露声明** | `BusinessApp(..., exposed_mcp_tools: tuple[Callable | ExposedMCPTool, ...] = (), mcp_delegation_verifier: MCPDelegationVerifier | None = None, mcp_receipt_provider: MCPReceiptProvider | None = None)` |
| **暴露工具包装** | `ExposedMCPTool(function: Callable, *, required_scopes: tuple[str, ...] = (), authorize: Callable[[MCPAccessContext], MCPAccessDecision | Awaitable[MCPAccessDecision]] | None = None, output_policy: OutputPolicy | None = None, max_output_bytes: int | None = None, summary_builder: Callable[[BaseModel], str] | None = None, query_limits: QueryLimits | None = None)`<br/>说明：`query_limits` 仅限 `ListResult` 返回类型；`max_output_bytes` 只能收紧不得超过 `AGENT_MCP_MAX_OUTPUT_BYTES`。 |
| **委托与授权模型** | `SubjectKind(StrEnum)`（`"user"` / `"service"`）<br/>`MCPPrincipal(subject_kind: SubjectKind, subject_id: str, application_id: str, scopes: frozenset[str])`<br/>`MCPAccessContext(principal: MCPPrincipal, tool_name: str, arguments: Mapping[str, Any], request_id: str, operation_id: str | None = None, args_digest: str | None = None)`（参数递归冻结）<br/>`MCPAccessDecision(allowed: bool, business_code: str | None = None, result_scope: Mapping[str, object] | None = None)`<br/>`current_mcp_access_context() -> MCPAccessContext | None`（仅在活动入站 `/mcp` 工具调用内返回，退出后立即失效） |
| **输出收窄策略** | `OutputContext(tool_name: str, request_id: str, scope: Mapping[str, object] | None)`<br/>`OutputPolicy` Protocol：`apply(result: BaseModel, context: OutputContext) -> BaseModel`（同步，只允许收窄可选字段，禁止改 `result_meta`、条数、顺序或 `total`） |
| **写冲突与回执协议** | `OperationConflictError(Exception)`（源端检测到同归属同 `operation_id` 但 `(tool_name, args_digest)` 冲突时抛出，映射为 `OPERATION_CONFLICT` / `not_sent`）<br/>`OperationReceipt(operation_id: str, execution_state: UpstreamExecutionState, recorded_at: datetime, public_message: str | None = None, business_reference: str | None = None)`（`extra="forbid"`, `recorded_at` 必带时区）<br/>`OperationReceiptResult(found: bool, receipt: OperationReceipt | None, result_meta: ResultMeta)`（强制 `found == (receipt is not None)`）<br/>`MCPReceiptProvider` Protocol：属性 `source: ResultSource`、方法 `authorize(context: MCPAccessContext) -> MCPAccessDecision | Awaitable[MCPAccessDecision]`、异步方法 `lookup(operation_id: str, *, principal: MCPPrincipal) -> OperationReceipt | None`<br/>`MCPDelegationVerifier` Protocol：`verify(token: str) -> MCPPrincipal | Awaitable[MCPPrincipal]` |

---

### 5. 配置项与 `/api/health` 契约

#### 5.1 新增 17 个环境变量（全部纳入 `CONFIG_KEYS` 与 `.env.example`）

| 环境变量 | 默认值 | 校验规则 / 范围 | 敏感性 | 说明 |
| --- | --- | --- | --- | --- |
| `AGENT_MCP_SERVICE_ENABLED` | `false` | `true` / `false` | 非敏感 | 是否开启内置 `/mcp` 服务间暴露端 |
| `AGENT_MCP_SERVICE_NAME` | 空 | 非空可见标识（空取 `application.json` `name`） | 非敏感 | 内置 MCP 服务公开名称及入站 JWT `aud` |
| `AGENT_MCP_CONTRACT_VERSION` | 空 | 精确版本号，禁 `latest` 与通配符（开 Nacos 注册必填） | 非敏感 | 与业务应用版本解耦的 MCP 契约版本 |
| `AGENT_MCP_BEARER_TOKEN` | 空 | 非 local 或非回环监听时必填（≥ 16 字符无空白控制符） | **敏感** | 入站 `/mcp` 独立服务间 Bearer 令牌 |
| `AGENT_MCP_DELEGATION_SECRET` | 空 | ≥ 32 字符（空时回退 `MCP_DELEGATION_SECRET`） | **敏感** | 入站委托与确认 JWT HS256 共享密钥 |
| `AGENT_MCP_ALLOWED_ISSUERS` | `agent-service-template` | 逗号分隔非空白签发方列表 | 非敏感 | 允许调用本 `/mcp` 的 JWT `iss` 白名单 |
| `AGENT_MCP_ALLOWED_HOSTS` | 空 | 逗号分隔 `host[:port]`；非回环开启 `/mcp` 必填 | 非敏感 | DNS 重绑定防护 Host 白名单（回环默认本机） |
| `AGENT_MCP_ALLOWED_ORIGINS` | 空 | 逗号分隔 Origin 白名单（回环默认本机） | 非敏感 | DNS 重绑定防护 Origin 白名单 |
| `AGENT_MCP_DELEGATION_MAX_TTL_SECONDS` | `300` | 整数 `1..3600` | 非敏感 | 委托 JWT 最大有效期（秒） |
| `AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS` | `300` | 整数 `1..3600` | 非敏感 | 确认 JWT 最大有效期（秒） |
| `AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS` | `30` | 整数 `0..300` | 非敏感 | 入站 JWT 校验时钟偏差容忍（秒） |
| `AGENT_MCP_MAX_OUTPUT_BYTES` | `65536` | 整数 `1..1048576` | 非敏感 | 成功 `CallToolResult` 紧凑 UTF-8 字节上限 |
| `AGENT_MCP_NACOS_ENABLED` | `false` | `true` / `false`（依赖 `SERVICE_ENABLED=true`） | 非敏感 | 是否向 Nacos 登记内置 `/mcp` 定义与端点 |
| `AGENT_MCP_NACOS_REQUIRED` | `false` | `true` / `false` | 非敏感 | 注册失败或契约冲突时是否阻断应用启动 |
| `AGENT_MCP_NACOS_PUBLIC_HOST` | 空 | 合法主机名或 IP（开 Nacos 注册必填，禁 `0.0.0.0`/`::`） | 非敏感 | 登记至 Nacos 的可达端点主机地址 |
| `AGENT_MCP_NACOS_ENDPOINT_PORT` | 空 | 整数 `1..65535`（空时默认取 `SERVER_PORT`） | 非敏感 | 登记至 Nacos 的可达端点端口 |
| `AGENT_MCP_NACOS_ENDPOINT_SCHEME` | `http` | `http` / `https` | 非敏感 | 登记至 Nacos 的端点协议元数据 |

#### 5.2 `/api/health` 增量字段与就绪判定

在任务 11 的 `/api/health` 响应中新增非敏感 `mcp_service` 摘要对象：

```json
{
  "status": "ok",
  "app": "sample-agent",
  "version": "1.0.0",
  "model_configured": true,
  "template_version": "0.2.0",
  "resources": {"equipment.http": "ready"},
  "mcp_service": {
    "enabled": true,
    "ready": true,
    "nacos_status": "disabled"
  }
}
```

- `nacos_status` 取值：`disabled`（未开 Nacos 注册）、`ready`（已成功注册）、`error`（Nacos 故障降级）、`conflict`（同版本契约冲突未覆盖）。
- 总就绪判定：`ready = (not shutting_down) and resources.ready() and (not mcp_enabled or mcp_ready)`。其中 `AGENT_MCP_NACOS_REQUIRED=false`（默认）时，`nacos_status` 为 `error`/`conflict` 不影响 `mcp_ready`（`/api/health` 维持 HTTP 200，`/mcp` 仍可静态直连）；`shutting_down=True` 或 `session_manager` 未就绪时 `mcp_ready=False` 且 `/api/health` 返回 503。

---

## 数据结构

### 1. 数据库迁移（Alembic `0010_embedded_mcp_service`）

- `revision = "0010_embedded_mcp_service"`，`down_revision = "0009_tool_confirmation"`。
- **新增表 `agent_app.t_mcp_confirmation_jti`**（SQLite 与 PostgreSQL 一致）：

| 列名 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `created_by` | `String(64)` | `NOT NULL`（复合主键 1） | 所属应用标识（`agent_id`） |
| `issuer` | `String(255)` | `NOT NULL`（复合主键 2） | 确认凭证签发方 `iss` |
| `audience` | `String(255)` | `NOT NULL`（复合主键 3） | 目标服务受众 `aud` |
| `jti` | `String(255)` | `NOT NULL`（复合主键 4） | 一次性确认凭证唯一标识 |
| `expires_at` | `DateTime(timezone=True)` | `NOT NULL` | 含时钟偏差的接受窗口截止时间（过期后可清理） |
| `consumed_at` | `DateTime(timezone=True)` | `NOT NULL`, `server_default=CURRENT_TIMESTAMP` | 原子消费时间 |

- 约束与索引：
  - `pk_t_mcp_confirmation_jti`：`PRIMARY KEY (created_by, issuer, audience, jti)`（复合自然主键，无需序列，跨实例并发 `INSERT` 唯一冲突天然保证原子防重放）；
  - `idx_t_mcp_confirmation_jti_expires`：`INDEX (created_by, expires_at)`（加速消费时按 `expires_at <= now` 批量清理过期记录）。
- **修改既有表 `agent_app.log_tool_audit`**：
  - 使用 `op.batch_alter_table("log_tool_audit", schema="agent_app")` 将检查约束 `ck_log_tool_audit_owner` 从 `owner_kind IN ('user','development')` 调整为 `owner_kind IN ('user','development','service')`。
- **回退保护（`downgrade()`）**：
  - PostgreSQL 下先加表锁，若 `t_mcp_confirmation_jti` 非空或 `log_tool_audit` 存在 `owner_kind = 'service'` 记录则显式抛错拒绝无损回退（与 `0009_tool_confirmation.py` 保持同等安全口径）；否则删除新表并恢复旧约束。
- **运行时权限校验（`framework/db/permissions.py`）**：
  - `REQUIRED_TABLE_PRIVILEGES` 新增 `agent_app.t_mcp_confirmation_jti: ("SELECT", "INSERT", "DELETE")`。

### 2. 入站 `log_tool_audit` 字段映射

每次入站 `/mcp` `tools/call` 均独立落盘一条审计记录（绝不写入对话表 `t_write_operation`）：

| `log_tool_audit` 字段 | 入站 `/mcp` 写入值 |
| --- | --- |
| `created_by` / `updated_by` / `agent_id` | 本应用的 `agent_id` |
| `app_name` / `app_version` | `PROJECT["name"]` / `PROJECT["version"]` |
| `run_no` | 调用方 `params._meta["app/run_id"]`（经合法性校验且 ≤ 64 字符），缺失或非法记 `"-"` |
| `invocation_id` | 本端新生成的唯一标识 `f"mcp:{uuid4().hex}"`（杜绝外部重复 ID 引发冲突或伪造覆盖） |
| `related_invocation_id` | 调用方 `params._meta["app/invocation_id"]`（合法且 ≤ 128 字符，否则 `None`） |
| `owner_kind` / `owner_id` | 委托验签通过时为 `principal.subject_kind.value`（`user`/`service`）与 `principal.subject_id`；验签失败时固定为 `service` 与 `"unauthenticated"` |
| `initiator` | 固定 `"mcp_caller"` |
| `source` | 固定 `"mcp_inbound"` |
| `service_name` / `service_version` | 调用方 `principal.application_id`（验签失败为 `None`） / `AGENT_MCP_CONTRACT_VERSION`（未配置为 `None`） |
| `tool_name` / `effect` / `confirmation_mode` | 工具名 / `read` 或 `write` / `direct` 或 `confirm` |
| `operation_id` | 校验后的 `app/operation_id`（读回执查询时记入参 `operation_id`） |
| `request_id` | 本端为本次调用生成的公开 `request_id`（与 `result_meta` 及 `_meta["app/tool_error"]` 一致） |
| `authorization` / `dispatch` / `outcome` / `reason` / `upstream_state` | 按 7 阶段结果精准落盘（未派发拒绝记 `dispatch="not_sent", outcome="not_executed"`，含 `mcp_<error_code>` 安全原因） |

### 3. 15 项错误信封与异常映射

失败响应固定格式：`CallToolResult(isError=True, content=[TextBlock(type="text", text=safe_message)], structuredContent=None, _meta={"app/tool_error": {"code": code.value, "execution_state": state.value, "request_id": request_id, "business_code": business_code}})`：

| 阶段 / 触发异常 | `PublicErrorCode` | `UpstreamExecutionState` |
| --- | --- | --- |
| 委托缺失、JWT 签名/受众/签发方/有效期错误或验证器异常 | `UNAUTHENTICATED` | `not_sent` |
| 工具不存在、严格输入或 Pydantic 入参失败、写工具缺/非法 `app/operation_id` | `INVALID_ARGUMENT` | `not_sent` |
| 缺 `required_scopes`、服务账号写工具、`authorize`/`AccessPolicy.decide` 拒绝、`DependencyError(QUERY_SCOPE_DENIED)` | `ACCESS_DENIED` | 授权前置拒绝为 `not_sent`；业务期沿用异常状态 |
| 需确认写工具缺失 `app/confirmation` | `CONFIRMATION_REQUIRED` | `not_sent` |
| `app/confirmation` 验签失败、字段/`args_digest` 错配、过期或 `t_mcp_confirmation_jti` 冲突重放 | `CONFIRMATION_INVALID` | `not_sent` |
| 业务抛出 `OperationConflictError` | `OPERATION_CONFLICT` | `not_sent` |
| 业务抛出 `DependencyError` / `CapabilityUnavailableError` / `BusinessError` | 复用 `classify_integration_error` 映射至对应 `PublicErrorCode` | 沿用异常或按写派发事实修正（未派发不得报 `completed`） |
| 响应超 `AGENT_MCP_MAX_OUTPUT_BYTES` 且不可合法前缀裁剪 | `OUTPUT_TOO_LARGE` | `completed` |
| 授权钩子意外异常、返回模型违规、`OutputPolicy` 篡改元数据/条数、摘要回调异常、未预期异常 | `INTERNAL_ERROR` | 未派发为 `not_sent`；已派发且无完成证据为 `unknown`；已完成后交付期失败保留 `completed` |

### 4. 同仓统一 Nacos 登记载荷

暴露端 `MCPNacosPublisher` 调用 `NacosAIService` 时构造的载荷与 `tools/nacos.py:resolve()` 逐字段闭环对齐：

- `McpServerBasicInfo`：
  - `name = AGENT_MCP_SERVICE_NAME`
  - `protocol = "mcp-streamable"`、`frontProtocol = "mcp-streamable"`
  - `versionDetail = ServerVersionDetail(version=AGENT_MCP_CONTRACT_VERSION)`
  - `remoteServerConfig = McpServerRemoteServiceConfig(exportPath="/mcp", frontEndpointConfigList=[FrontEndpointConfig(type="mcp-streamable", protocol=endpoint_scheme, endpointType="DIRECT", endpointData=f"{public_host}:{endpoint_port}", path="/mcp")])`
- `McpToolSpecification`：
  - `tools = [McpTool(name=t.name, description=t.description, inputSchema=dict(t.input_schema)) for t in compiled_tools]`
  - `toolsMeta = {t.name: McpToolMeta(enabled=True) for t in compiled_tools}`
- `McpEndpointSpec`：`McpEndpointSpec(type="DIRECT", data={"address": public_host, "port": str(endpoint_port)})`，随后调用 `register_mcp_server_endpoint(mcp_name, public_host, endpoint_port, contract_version)`。
- 同版本复用核对：已存在该版本时检查 `protocol`/`frontProtocol == "mcp-streamable"`、`exportPath in (None, "/mcp")`、以及全部工具名集合与每个工具的 `contracts_match(remote_schema, local_schema)`；任意不一致标记 `nacos_status="conflict"`，**绝不覆写远端定义**。

---

## 关键流程

### 1. 入站 `/mcp` `tools/call` 七阶段执行时序

```mermaid
sequenceDiagram
    participant Peer as 消费方 Agent A (MCP Client)
    participant Sec as MCPSecurityMiddleware + TransportSecurity
    participant Pipe as MCPToolRuntime (7 阶段管线)
    participant Store as DBMCPStore (jti + log_tool_audit)
    participant Tool as 业务工具 / @direct_tool(resource=...)

    Peer->>Sec: POST /mcp (Authorization: Bearer, Host, params._meta, raw arguments)
    Sec->>Sec: 常量时间 Bearer 校验 (401) + Host(421)/Origin(403) + X-Request-ID
    Sec->>Pipe: on_call_tool(ctx.meta, params.name, raw_arguments)
    Pipe->>Pipe: 1. 分配 request_id & audit_invocation_id; 校验 app/delegation → MCPPrincipal
    Pipe->>Pipe: 2. 基于原始 JSON 计算 args_digest; 严格输入检查 + Pydantic 绑定
    Pipe->>Pipe: 3. 校验 required_scopes + 服务账号红线 + authorize / AccessPolicy.decide
    opt WriteOperation
        Pipe->>Pipe: 4. 校验 app/operation_id; 若 confirm 则验签 app/confirmation
        Pipe->>Store: consume_confirmation_jti(iss, aud, jti, expires_at)
        alt jti 已存在 (跨实例重放)
            Store-->>Pipe: False → 返回 CONFIRMATION_INVALID (not_sent)
        end
    end
    Pipe->>Tool: 5. 绑定 app_resources + integration_call_context(before_http/on_write_dispatch) + 注入 HttpClient
    Tool-->>Pipe: 返回严格 Pydantic 模型 (含 ResultMeta) 或抛出异常
    Pipe->>Pipe: 6. OutputPolicy 复核 → UTF-8 字节计量/ListResult 二分裁剪 → 可选 summary_builder
    Pipe->>Store: 7. record_inbound_audit(source='mcp_inbound', request_id, operation_id, ...)
    Pipe-->>Peer: CallToolResult (structuredContent + content=[] 或 isError + _meta["app/tool_error"])
```

### 2. 同仓双实例写确认、响应丢失与回执恢复闭环

```mermaid
sequenceDiagram
    participant AppA as 消费方 Agent 实例 A (RunTools + StandardSigner)
    participant AppB as 提供方 Agent 实例 B (/mcp + DBMCPStore)
    participant Src as 业务源系统适配器 (幂等去重表)

    AppA->>AppB: tools/list (Bearer) → 核对完整规范化 inputSchema (含 get_operation_receipt)
    Note over AppA: 用户批准写操作 → 签发一次性 app/confirmation (含 args_digest & jti)
    AppA->>AppB: tools/call acknowledge_equipment_alarm (app/delegation + app/operation_id + app/confirmation)
    AppB->>AppB: 原子消费 jti (t_mcp_confirmation_jti) + 授权 + 注入 equipment.http
    AppB->>Src: POST /alarms/{id}/ack (带 operation_id 幂等键)
    Src-->>AppB: 200 写入完成并落盘回执
    AppB--xAppA: 模拟网络断连 / 响应丢失
    Note over AppA: RunOperations 收到未知写终态 → 禁止盲目重发，自动进入 reconcile
    AppA->>AppB: tools/call get_operation_receipt(operation_id) (携带同一用户 app/delegation)
    AppB->>Src: mcp_receipt_provider.lookup(operation_id, principal=MCPPrincipal)
    Src-->>AppB: OperationReceipt(state="completed", recorded_at=..., business_reference=...)
    AppB-->>AppA: OperationReceiptResult(found=True, receipt=..., result_meta=...)
    Note over AppA: 校验回执成功 → 恢复写结果，双端 log_tool_audit 按 operation_id / request_id 对账
```

### 3. 启动、Nacos 注册降级与优雅停机时序

1. **启动顺序**：`validate_business`（含 `compile_exposed_tools`）→ `_runtime_settings`（校验 `MCPServiceSettings` 与 `api_prefix` 非重叠）→ 打开 DB（确保 `0010` 迁移与权限已就绪）→ 启动 `AppResources` → 若 `AGENT_MCP_SERVICE_ENABLED=true`：进入 `session_manager.run()`，若开启 Nacos 注册则执行 `MCPNacosPublisher.start()`（默认 `AGENT_MCP_NACOS_REQUIRED=false` 下异常/冲突记 `nacos_status="error"|"conflict"` 不阻断启动；`true` 时抛错阻断启动）。
2. **停机顺序**：`AgentServer.shutdown()` 置 `app.state.shutting_down=True`（`/api/health` 立即 503）→ `runs.begin_shutdown()` + `mcp_service.begin_shutdown()`（拒绝新入站 `/mcp` 调用）+ `supervisor.stop_admission()` → 立即关闭 `MCPNacosPublisher`（尽力 `deregister_mcp_server_endpoint` 并关闭 gRPC 与 `redo_service`）→ `await supervisor.shutdown()` 按共享 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算排空在途 `/mcp` 与集成调用 → 退出 `session_manager.run()` → `await resources.close()` 逆序释放外部资源 → `await runs.close()`。

---

## 测试设计

### 1. 测试接缝（与 `spec.md` 一致）

不新增生产调试接口或外部仓库依赖，严格沿用三处最高层接缝：
1. **同仓双实例 MCP 协议自环接缝（主接缝）**：单仓 `pytest` 内同时启动暴露 `/mcp` 的应用实例 B（真实 ASGI/HTTP 监听或 `ASGITransport` + 真实 SQLite/PostgreSQL `DBMCPStore`）与消费方应用实例 A（真实 `RunTools`、`MCPTransport`、`StandardSigner`、`mcp_operations`、`mcp_receipts`），以真实 MCP 2.3.0 Streamable HTTP 协议验证全链路。
2. **装配、预检、数据库迁移与 Nacos 往返接缝**：通过 `create_app`、`check_production`、`/api/health`、Alembic 升级/回退与 PostgreSQL 权限测试及内存 Nacos 桩（验证发布端 `MCPNacosPublisher` 写入的 `McpServerDetailInfo` 可直接喂给消费端 `tools/nacos.py:resolve()` 并通过完整 Schema 比对）。
3. **快速规则、契约快照与静态边界接缝**：快速纯规则单测、`scripts/mcp_contract_snapshot.py` CLI 检查、`test_imports.py` 静态依赖矩阵以及 `test_release.py` / `test_lifecycle.py` 交付纯净性回归。

### 2. 新增、修改与删除测试/脚本清单

| 路径 | 动作 | 验证重点 |
| --- | --- | --- |
| `backend/tests/framework/fast/test_imports.py` | 修改 | 锁定 `mcp_service`、`mcp_service.declarations`、`db` 依赖方向与第三方库禁令（零 `agentscope`，`integrations` 零 `mcp`）。 |
| `backend/tests/framework/fast/test_mcp_service_rules.py` | 新增 | 毫秒级覆盖：17 项环境变量与 `.env.example` 校验、JWT 签发/多 `iss`/`aud`/TTL/时钟偏差、`args_digest` 原始参数绑定、严格输入预检与返回模型递归检查、`@direct_tool(resource=...)` 剥离与旧式 `http=` 拒绝、字节二分裁剪（含 `page_info=None` 保持不变 vs 非空重置游标）、`OutputPolicy` 防篡改、15 项错误信封与 `summary_builder` 超限丢弃、`scripts/mcp_contract_snapshot.py` diff/`--write`。 |
| `backend/tests/framework/test_mcp_service_server.py` | 新增 | `/mcp` 默认关闭无路由、开启后路径隔离（Cookie 无效、缺 Bearer 401、非法 Host 421、非法 Origin 403、local 回环免 Bearer 但仍强制验委托 JWT）、`AccessPolicy.decide` 默认桥接与工具级 `authorize`、服务账号禁写与 `public_only=True` 只读、`@direct_tool(resource=...)` 注入与 `before_http`/`on_write_dispatch` 守卫、写工具缺 `mcp_receipt_provider` 启动失败、`t_mcp_confirmation_jti` 同实例与双应用实例共享库防重放、`log_tool_audit` 落盘与日志零 JWT 泄露、以及 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 在途 `/mcp` 排空。 |
| `backend/tests/framework/test_mcp_service_loopback.py` | 新增 | **同仓双实例自环集成回归**：实例 A（出站 `RunTools` + `StandardSigner`）直连实例 B（入站 `/mcp`），完整覆盖静态绑定、双用户交错权限、15 项错误码映射至 `record_receipt`、写确认同意/拒绝/篡改参数/重放/指纹冲突、响应丢失自动调用 `get_operation_receipt` 恢复以及双端 `log_tool_audit` 对账。 |
| `backend/tests/framework/test_mcp_service_nacos.py` | 新增 | 统一 `NACOS_BASE_URL` 协议字段往返（发布端写 → 消费端 `NacosRegistry.resolve()` 读）、同版本一致复用、同版本 Schema/协议冲突不覆盖、默认 `AGENT_MCP_NACOS_REQUIRED=false` 降级（`/api/health` 200 + `nacos_status="error"|"conflict"`）vs `true` 启动阻断、以及停机下线清理。 |
| `backend/tests/framework/test_database_migrations.py`（或既有迁移/权限测试） | 修改 | 覆盖 `0010_embedded_mcp_service` 升级、数据保护回退、`log_tool_audit` 允许 `'service'`、`t_mcp_confirmation_jti` 唯一约束与 `permissions.py` 权限清单校验。 |
| `examples/equipment-integration/verify.py` | 修改 | 增加开启内置 `/mcp` 暴露后的双用户查询、写确认与回执校验闭环；配合 `backend/scripts/tests/test_release.py` 确认单镜像/源码包不含 `mcp_contract_snapshot.py` 与 `examples/`。 |
| `scripts/joint_mcp/` | **删除** | 彻底删除旧跨仓脚本目录并验证全仓无断链或代码引用残留。 |

### 3. 验收覆盖矩阵（`EM01`–`EM09` & 用户故事 1–24）

| 规格验收项 | 覆盖用户故事 | 对应设计章节 | 验证测试模块 |
| --- | --- | --- | --- |
| **EM01** 默认关闭零影响、分层边界与配置预检 | US2, US6, US21 | §1, §3.1–3.3, §5.1 | `fast/test_imports.py`, `fast/test_mcp_service_rules.py`, `test_mcp_service_server.py` |
| **EM02** `/mcp` 路径物理隔离与传输安全防护 | US16 | §2.1, §3.1, §5.1 | `test_mcp_service_server.py` |
| **EM03** 全环境强制委托验签、授权桥接与服务账号红线 | US4, US5, US17, US18 | §2.3, §4, 关键流程 1 | `fast/test_mcp_service_rules.py`, `test_mcp_service_server.py` |
| **EM04** 同源工具、`@direct_tool(resource=...)` 注入、严格输入、裁剪与 15 错误信封 | US1, US3, US12, US13, US14 | §2.3, §3.1, 数据结构 §3 | `fast/test_mcp_service_rules.py`, `test_mcp_service_server.py` |
| **EM05** 写工具强校验、DB 持久化 `jti` 防重放与自动回执 | US6, US7, US15, US19 | §2.2, §4, 数据结构 §1, 关键流程 1–2 | `test_mcp_service_server.py`, `test_mcp_service_loopback.py` |
| **EM06** 复用既有 `log_tool_audit` 审计与迁移权限校验 | US20, US21 | §2.2, 数据结构 §1–2 | `test_database_migrations.py`, `test_mcp_service_server.py` |
| **EM07** 契约版本解耦、快照脚本与同仓统一 Nacos 协议往返 | US8, US9, US22 | §2.4, §5.1–5.2, 数据结构 §4 | `fast/test_mcp_service_rules.py`, `test_mcp_service_nacos.py` |
| **EM08** 仓内双实例自环回归与删除旧 `scripts/joint_mcp/` | US11, US24 | §3.2, 关键流程 2 | `test_mcp_service_loopback.py` + 仓库清理检查 |
| **EM09** 优雅停机排空、参考示例闭环与交付一致性 | US10, US21, US23 | §3.2, 关键流程 3 | `test_mcp_service_server.py`, `examples/equipment-integration/verify.py`, `scripts/tests/test_release.py` |

### 4. 分级验证策略

- 单工单开发与修复：仅运行本工单对应的关联 `pytest` 用例（如 `.\service.ps1 test -q tests/framework/fast/test_imports.py tests/framework/fast/test_mcp_service_rules.py`）。
- 专项验收：涉及 PostgreSQL 迁移与权限校验时补跑 PostgreSQL 专项；Nacos 3.3.1 真实集群联调按需单列专项执行。
- 合入 `main` 前：在本地运行完整离线 Python 测试套件与 `examples/equipment-integration/verify.py`。

---

## 待确认问题

当前无阻塞实施的未决架构或接口问题。实施阶段若需评审人或工时排期，请补填页头“评审人 / 工时”。

---

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-25 | 初稿完成 | 基于对齐任务 11 已合入基线（`7a6e4aa`）的 [spec.md](spec.md) 与 [ADR 0030](../../docs/adr/0030-embedded-mcp-service.md) 展开模块接口、依赖矩阵、Alembic 0010 迁移、7 阶段管线、Nacos 统一协议与双实例自环测试设计。 |
