# MVP 任务 12 · 内置 MCP Service 服务间暴露端与同仓协议统一

Status: done

对应架构决策 [ADR 0030](../../docs/adr/0030-embedded-mcp-service.md)，依赖顺序前置特性 [system-integration-runtime](../system-integration-runtime/spec.md)（[ADR 0029](../../docs/adr/0029-system-integration-runtime.md)），并补充 [ADR 0002](../../docs/adr/0002-mcp-service-version-binding.md)、[ADR 0003](../../docs/adr/0003-nacos-sdk-subscriptions.md)、[ADR 0010](../../docs/adr/0010-mcp-service-sources.md)、[ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md)、[ADR 0025](../../docs/adr/0025-tool-operation-confirmation.md) 与 [ADR 0026](../../docs/adr/0026-write-operation-identity.md)。

## Problem Statement

平台取消面向每个外部业务系统单独派生的独立 MCP 模板后，[Agent 服务模板](../../docs/GLOSSARY.md)成为唯一面向业务交付的工程底座。虽然单应用对接 MES／FDC 已优先回归进程内系统集成直连，但当一个业务 Agent 应用已经封装好成熟的领域工具、需要共享给其他异构 Agent 或开发工具（如 DSH）调用时，当前模板尚缺少对内暴露能力，且此前双仓并存遗留了三类工程债：

1. **缺少“写一次工具、按需跨服务共享”的同源暴露机制**：模板目前仅内置出站 MCP 消费端，若要把已有的本地/直连工具以标准 MCP 协议共享给其他服务，团队仍需另建服务并重复维护工具定义、鉴权、写确认消费与回执查询。
2. **协议版本、Nacos 元数据与防重放存储存在历史割裂**：原独立 MCP 模板基于旧版 SDK 私有钩子、使用独立环境变量名与不匹配的传输协议标识（与本仓消费端期待的 `mcp-streamable` 及 `protocol`/`address`/`port`/`path` 元数据不一致），其确认凭证 `jti` 防重放仅存进程内存无法多实例部署，且另起一套内存异步审计队列与本仓持久化审计割裂。
3. **跨仓联调依赖外部兄弟仓库虚拟环境**：原跨端联合校验脚本强依赖同级目录的另一仓库环境，难以在单模板仓库内通过日常 `pytest` 自动化回归完整保护跨服务调用契约。

## Solution

基于仓内已锁定的 `mcp==2.3.0` 公开低阶服务端接口，在 Agent 模板内建默认关闭、按需开启的[内置 MCP Service](../../docs/GLOSSARY.md) 暴露端组件，保持单进程、单端口、单镜像与既有启停交付方式完全不变，完成平台看板任务 12 的两项 P1 能力闭环：

| MVP 能力 | 业务团队、调用方与运维可观察的结果 |
| --- | --- |
| M07-10 内置 MCP Service 服务间暴露与工具共享 | 在 `BusinessApp` 按需勾选需要共享的工具函数（支持同时引用 `local_tools` 与纯集成函数），默认关闭；开启后在独立根路径 `/mcp` 以服务间 Bearer + Host/Origin 防护暴露（严禁面向终端用户与浏览器 Cookie），全环境强制校验 `app/delegation` 与一次性 `app/confirmation`，自动复用本应用 `AccessPolicy`、持久化 `jti` 防重放、源端回执查询（自动注册 `get_operation_receipt`）与既有 `log_tool_audit` 审计表。 |
| M07-11 跨应用的 MCP 工具注册、发现与调用 | 暴露端与消费端在同仓统一采用 `NACOS_BASE_URL` 配置、标准 Streamable HTTP 端点元数据与同源规范化完整 JSON Schema 比对；解耦业务应用版本与 [MCP 契约版本](../../docs/GLOSSARY.md)；默认支持静态直连并在 Nacos 故障时降级不阻断主 Agent；跨端联调彻底收敛为仓内 `pytest` 双实例自环回归并删除旧跨仓脚本。 |

## User Stories

### 工具提供方（业务 Agent 开发者）

1. 作为业务 Agent 开发者，我希望只需在 `BusinessApp` 中声明 `exposed_mcp_tools` 即可把已写好的进程内集成工具共享给其他 Agent 或 DSH，而无需另建工程或重写一套工具函数和防腐层。
2. 作为业务 Agent 开发者，我希望默认关闭内置 `/mcp` 暴露时应用路由、鉴权、性能与启动检查完全无感知，以便不需要对外共享工具的应用零负担运行。
3. 作为业务 Agent 开发者，我希望 `exposed_mcp_tools` 既能勾选已开放给本应用模型的 `local_tools`，也能勾选未开放给本应用模型的纯集成/直连函数，以便灵活控制对内与对外暴露边界。
4. 作为业务 Agent 开发者，我希望通过 `ExposedMCPTool` 为暴露工具补充声明所需的 `required_scopes`、自定义 `authorize` 钩子、字段收窄 `output_policy`、更严格的字节上限或安全摘要生成器，以便细粒度控制跨服务调用可见范围。
5. 作为业务 Agent 开发者，我希望未单独编写工具级 `authorize` 时，用户委托的入站 `/mcp` 调用自动复用本应用既有的 `AccessPolicy.decide`，以便跨服务访问与网页对话共用同一套员工权限判断。
6. 作为业务 Agent 开发者，我希望在暴露写工具时，如果漏配了面向跨应用归属隔离的回执提供方（`BusinessApp.mcp_receipt_provider`），应用在启动和生产预检阶段就立即报错，以便避免上线不可核实的远程写接口。
7. 作为业务 Agent 开发者，我希望只要暴露清单中包含写工具，框架就自动注册标准的只读 `get_operation_receipt(operation_id)` 工具并按调用主体归属严格隔离，以便省去重复编写回执端点代码。
8. 作为业务 Agent 开发者，我希望修改本应用的提示词或前端样式并升级业务应用版本时，如果对外暴露的工具契约没变，就不必升级 `AGENT_MCP_CONTRACT_VERSION`，以便不惊动已绑定精确版本的其他消费方 Agent。
9. 作为业务 Agent 开发者，我希望在发布前运行契约快照检查脚本核对对外暴露工具的 `tools/list` 差异，以便任何意外的参数或输出字段变动都能在发版前被发现。
10. 作为业务 Agent 开发者，我希望在根级参考示例 `examples/equipment-integration/` 中看到完整的“开启内置 `/mcp` 暴露 + 写确认回执”用法示范，以便照着样板快速配置工具共享。

### 工具消费方（其他业务 Agent / DSH 调用方）

11. 作为消费方 Agent 开发者，我希望直接用现有模板的静态 MCP 绑定（`static-mcp.json`）或 Nacos 精确版本订阅无缝连接另一个 Agent 实例暴露的 `/mcp` 端点，且开箱满足全部 `mcp-05` 写确认与回执契约。
12. 作为消费方 Agent 开发者，我希望调用方传入未知顶层字段、非法类型或越界参数时，服务端在执行业务代码前即以 `INVALID_ARGUMENT`（`not_sent`）清晰拒绝，且只返回已声明字段名而不回显敏感输入值。
13. 作为消费方 Agent 开发者，我希望所有暴露工具的成功结果都遵循统一结构化模型与 `ResultMeta`，列表超限时在允许裁剪的策略下返回最长完整前缀并准确标记 `size_limit`（不返回空集充数），否则明确返回 `OUTPUT_TOO_LARGE`。
14. 作为消费方 Agent 开发者，我希望所有工具失败都以原生 `isError=true` 与 `_meta["app/tool_error"]` 返回 15 项稳定公共错误码、独立 `execution_state` 与公开 `request_id`，以便消费方 Agent 能准确记录审计、判断是否需要查回执并禁止在 `unknown` 状态下自动重放。
15. 作为消费方 Agent 开发者，我希望低风险免确认写工具仍支持携带稳定的 `app/operation_id` 实现幂等与回执查询，而高风险写工具在缺少或重放 `app/confirmation` 时被服务端可靠拦截。

### 安全与审计人员

16. 作为安全负责人，我希望内置 `/mcp` 路径完全绕开面向用户的网页认证与 Cookie 解析，且要求独立的服务间 Bearer 令牌与 Host/Origin 防护，以便终端用户浏览器永远无法直接调用内部 `/mcp` 接口。
17. 作为安全负责人，我希望哪怕在 `local` 环境且 `AGENT_AUTH_MODE=development` 下，入站 `/mcp` 依然严格校验 `app/delegation` 与 `app/confirmation` JWT（仅回环调试允许省传输层 Bearer），以便研发和测试环境不引入绕过真实鉴权的后门。
18. 作为安全负责人，我希望入站 `/mcp` 明确校验受众（`aud`）与允许的签发方白名单（`iss`），并支持服务账号（`service`）一律禁止写入、只读也必须经显式 `public_only=True` 批准，以便杜绝越权代写与服务账号越权读敏感员工数据。
19. 作为安全负责人，我希望一次性确认凭证 `app/confirmation` 的 `jti` 原子消费持久化在本应用数据库中，即使后端在 PostgreSQL 上多实例部署也无法跨实例重放同一确认凭证，且失败或取消后绝不退回已消费记录。
20. 作为审计与排障人员，我希望所有入站 `/mcp` 工具调用直接落入本应用既有的 `log_tool_audit` 审计表（标记 `source='mcp_inbound'`，记录调用方 `app/run_id`、`app/invocation_id`、本端 `request_id`、`operation_id` 与上游执行状态），且任何日志与表中绝不出现紧凑 JWT 原文或未脱敏参数。

### 运维与部署人员

21. 作为运维人员，我希望整合内置 `/mcp` 后，启动命令、监听端口、单后端容器镜像构建、Linux 源码包和数据库迁移流程与现有 Agent 模板完全一致，且不新增第三方依赖。
22. 作为运维人员，我希望开启 Nacos 暴露注册后复用既有的 `NACOS_BASE_URL` 配置体系，且默认 `AGENT_MCP_NACOS_REQUIRED=false`——Nacos 短暂不可达或同版本契约冲突不会拖垮本应用自身的对话与进程内工具，同时在 `/api/health` 清晰暴露 `mcp_service.nacos_status`，必要时再通过 `AGENT_MCP_NACOS_REQUIRED=true` 切为严格启动阻断。
23. 作为运维人员，我希望关闭服务时，系统先撤销就绪并下线 Nacos 注册，再在统一的 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内排空在途 `/mcp` 调用，最后优雅关闭会话管理器与外部资源。

### 平台与模板维护者

24. 作为模板维护者，我希望在单仓内直接用 `pytest` 跑通应用 A 出站直连应用 B 入站 `/mcp` 的全链路自环集成回归，并彻底删除依赖外部兄弟仓库的旧 `scripts/joint_mcp/` 脚本，以便日常开发和 CI 零外部环境依赖且不背负历史兼容包袱。

## Implementation Decisions

### 1. 一级内置 MCP 服务端层、公开 SDK 适配与依赖边界

- 在框架层新增一级内置 MCP 服务端子包，封装传输挂载、安全中间件、委托与确认验签、严格输入校验、结果处理器、错误信封与可选 Nacos 暴露注册，严格遵循既有单向依赖矩阵：
  - 保持**零代理 SDK（`agentscope`）依赖**，且维持任务 11 系统集成层禁止导入 `mcp` 的约束；
  - 面向业务的声明类型（`ExposedMCPTool`、`MCPPrincipal`、`MCPAccessContext`、`MCPAccessDecision`、`OperationConflictError`、`OperationReceipt`、`OperationReceiptResult`、`MCPDelegationVerifier`、`MCPReceiptProvider`）收敛在独立 `declarations` 子模块，仅供公共扩展层重导出，业务代码只从公共扩展层导入；
  - 对 `t_mcp_confirmation_jti` 与 `log_tool_audit` 的持久化读写通过抽象存储端口（Protocol）解耦，由数据库层实现并在应用装配入口注入，避免内置 MCP 层反向依赖 ORM 实现细节；
  - 单向复用任务 11 已落地的 `AppResources`、`ExecutionSupervisor`、`IntegrationCallContext`、`ResultMeta`、`ListResult`、`UpstreamExecutionState`、15 项 `PublicErrorCode` 及既有工具契约规范化模块。
- 基于仓内已锁定的 `mcp==2.3.0` 公开低阶服务接口（`mcp.server.lowlevel.Server` 的 `on_list_tools` / `on_call_tool` 与 `StreamableHTTPSessionManager`）挂载 Streamable HTTP 协议服务，在 SDK 参数反序列化与默认值填充前即可直接获取原始 `params.arguments` 与 `params._meta`，彻底消除旧模板对私有 `_mcp_server` 属性的侵入依赖；零新增第三方包依赖。

### 2. 路径物理隔离、传输安全与用户零接触红线

- **默认关闭**：由配置开关 `AGENT_MCP_SERVICE_ENABLED` 控制（默认 `false`）。关闭时不挂载 `/mcp` 路由、不初始化 MCP 会话管理器与暴露注册器，也不校验入站 MCP 专属凭据。
- **固定路径与中间件隔离**：开启后在同一 FastAPI／Uvicorn 进程挂载于固定根路径 `/mcp`（始终位于 `AGENT_API_PREFIX` 之外），不经过面向用户的 `RequestAccess` 中间件，不解析或信任浏览器 Cookie 与 `X-Chat-Viewer`。
- **独立入站安全中间件**：
  - 校验独立服务间凭据 `AGENT_MCP_BEARER_TOKEN`（常量时间比对，缺失或不匹配返回 HTTP 401 + `WWW-Authenticate: Bearer`）；仅 `APP_ENV=local` 且监听回环地址时允许省略 Bearer，非 `local` 环境或非回环监听缺失强令牌时启动与生产预检直接失败；
  - 基于配置白名单 `AGENT_MCP_ALLOWED_HOSTS` 与 `AGENT_MCP_ALLOWED_ORIGINS`（配合 SDK 传输安全设置，默认收紧至本机或显式声明白名单）执行 DNS 重绑定防护（非法 Host 返回 421，非法 Origin 返回 403）；
  - 校验或生成传输层 `X-Request-ID` 响应头用于 HTTP 链路关联，且与每次工具调用服务端独立生成的公开 `result_meta.request_id` 严格分离；
  - 部署规范明确要求反向代理只向终端用户转发 `AGENT_API_PREFIX`，严禁向浏览器暴露 `/mcp`。

### 3. 同源工具声明、严格契约校验与结果／错误信封

- **同源声明模型与 `@direct_tool(resource=...)` 兼容**：在 `BusinessApp` 新增 `exposed_mcp_tools: tuple[Callable | ExposedMCPTool, ...] = ()`（以及可选的 `mcp_delegation_verifier` 与 `mcp_receipt_provider`）：
  - 允许直接传入已声明 `@tool_policy` / `@direct_tool` 的函数（不要求该函数必须在 `local_tools` 中），或以 `ExposedMCPTool(function, required_scopes=(), authorize=None, output_policy=None, max_output_bytes=None, summary_builder=None)` 包装补充跨服务策略；
  - **受控资源注入剥离与旧式工厂拦截**：对于任务 11 新增的 `@direct_tool(resource=...)` 函数（首参为仅位置注入的 `HttpClient`），`tools/list` 的 `inputSchema` 生成与严格输入校验自动剥离该仅位置首参，绝不向调用方暴露客户端参数，并在运行期校验并注入对应的受控 `HttpClient`；对于未迁至 `ResourceRegistry` 的旧式 `@direct_tool(http=factory)` 函数，启动校验阶段直接拒绝暴露并提示迁移至 `resource=` 托管资源，避免在入站 `/mcp` 维护第二套临时连接池；
  - 暴露工具必须具备显式读写策略、非空工具说明、具名参数约束与具名严格返回模型（`extra="forbid"`，递归禁止 `dict`/`Any` 等无受控值类型，顶层必含任务 11 的 `ResultMeta`）；启动校验阶段拦截缺失策略、重名、与保留名 `get_operation_receipt` 冲突、签名不合规或放宽全局字节上限的配置。
- **严格输入校验与工具注解**：
  - 根据剥离托管客户端参数后的公开签名与返回模型生成标准 `tools/list` 的 `inputSchema`（强制顶层 `additionalProperties: false`）和 `outputSchema`，并按 `ReadOnly` / `WriteOperation` 自动生成标准 `annotations`（只读固定 `readOnlyHint=true, destructiveHint=false, idempotentHint=true`；写入按策略标注）；
  - 调用前对原始 `params.arguments` 执行严格输入检查（拒绝非 JSON 对象、未声明顶层键及非原始基础类型错配），缺字段与字段约束由同源 Pydantic 校验处理，失败映射为 `INVALID_ARGUMENT`（`not_sent`，仅列出已声明字段名，绝不回显未知键或参数值）。
- **结构化结果处理、字节限额裁剪与 15 项错误信封**：
  - 服务端为每次入站调用分配唯一公开 `request_id` 并通过任务 11 的 `IntegrationCallContext` 绑定活动调用上下文（供 `build_result_meta` 读取）；
  - 可选 `OutputPolicy.apply(result, output_context)` 在输出前按授权 `result_scope` 收窄同一返回模型，框架复核其未修改 `result_meta`、未增减/重排记录、未篡改总数，违规按 `INTERNAL_ERROR` 拦截；
  - 按应用级上限 `AGENT_MCP_MAX_OUTPUT_BYTES`（默认 `65536`，硬上限 `1048576`）及工具级更窄上限，计量最终成功 `CallToolResult` 紧凑 UTF-8 字节数（含 `content`、`structuredContent`、`isError` 及附加 `_meta`，保留显式 `null`）：
    - 未声明 `truncate` 的对象/列表或单条记录放不下时返回 `OUTPUT_TOO_LARGE`（`completed`），不返回空集充数；
    - 显式允许 `truncate` 的 `ListResult` 通过二分法保留最长完整前缀，将 `truncation_reason` 记为 `size_limit`（保持可信原 `total`；**仅当原结果 `page_info is not None` 时才重置为 `PageInfo(has_next=True, next_cursor=None)` 以丢弃不再安全的游标，非分页列表 `page_info is None` 保持 `None`**）；
    - 结果冻结后再调用一次 `summary_builder(deepcopy(result))`；仅因摘要导致超限时丢弃摘要保留原结构化数据，摘要抛错按 `INTERNAL_ERROR` 安全失败；
  - 全部失败统一返回原生 `isError=true`（无 `structuredContent`）、恰好一条安全文本块及 `_meta["app/tool_error"]`（含 `code`、`execution_state`、`request_id`、`business_code`），直接复用任务 11 已与出站消费端锁定一致的 15 项 `PublicErrorCode` 与 `UpstreamExecutionState`（`not_sent` / `rejected` / `completed` / `unknown`）；日志清洗器过滤 `mcp`／`httpx` 可能带载荷的异常记录。

### 4. 全环境强制调用级验签、授权桥接与服务账号约束

- **全环境不绕过 JWT 核验**：无论 `APP_ENV` 或 `AGENT_AUTH_MODE` 取何值（含 `local` 与 `development`），入站 `/mcp` 每次 `tools/call` 均强制核验 `params._meta["app/delegation"]`（`tools/list` 无需员工委托，但受传输层安全约束）。
- **密钥、签发方与受众配置**：
  - 入站共享密钥优先读取 `AGENT_MCP_DELEGATION_SECRET`，未配置时回退既有 `MCP_DELEGATION_SECRET`（均要求不少于 32 位随机字符；仅配置自定义 `mcp_delegation_verifier` 且无须确认写工具时可省共享密钥）；
  - 强制固定 HS256 验签（忽略来报算法声明），核对 `typ="delegation"`、精确字符串 `aud == AGENT_MCP_SERVICE_NAME`（默认应用名）、`iss` 命中逗号分隔的 `AGENT_MCP_ALLOWED_ISSUERS`（默认 `agent-service-template`）、整秒 `iat`/`exp`、有效期上限 `AGENT_MCP_DELEGATION_MAX_TTL_SECONDS`（默认 300，范围 1..3600）与时钟偏差 `AGENT_MCP_ACCESS_CLOCK_SKEW_SECONDS`（默认 30，范围 0..300）；
  - 产出与既有 `Principal` 无命名冲突的入站委托身份模型（如 `MCPPrincipal(subject_kind, subject_id, application_id, scopes)`）及冻结参数视图 `MCPAccessContext`。
- **授权桥接与服务账号红线**：
  - 先核验 `required_scopes` 全部被委托 `scopes` 覆盖，缺失返回 `ACCESS_DENIED`（`not_sent`）；
  - 服务账号（`subject_kind="service"`）一律禁止调用写工具；只读工具仅当工具级 `authorize` 显式允许且返回 `result_scope["public_only"] is True` 时放行，否则拒绝；
  - 用户委托（`subject_kind="user"`）：若工具配置了 `authorize` 则优先调用；否则自动桥接 `BusinessApp.access.decide`（以委托用户 `Login(Principal(user_id=subject_id))` 和入站工具 `AccessTarget` 执行动态判定）。若存在未配工具级 `authorize` 的暴露工具且应用本身未声明 `BusinessApp.access`，启动校验阶段直接拒绝装配。
- **进程内工具上下文与受控资源无缝衔接**：通过授权后、执行工具函数前，统一绑定任务 11 的 `app_resources_context` 与 `integration_call_context`（携带本端 `request_id`、调用方 `run_id` / 本端审计 `invocation_id`、`operation_id`、`before_http` 读写扩展标记与写操作单次派发守卫，以及已与 `CallRunner.run_*(write=True)` 打通的 `on_write_dispatch`），同时绑定 `current_tool_principal()`、`current_tool_call()` 与入站专用的 `current_mcp_access_context()`；对 `@direct_tool(resource=...)` 自动从 `AppResources` 注入受控 `HttpClient`，使同一份业务工具与系统集成适配器无需区分进程内调用还是入站 `/mcp` 调用即可安全复用。

### 5. 写工具启动期强校验、DB 持久化 `jti` 防重放与自动回执

- **启动期强校验与自动注册回执工具**：
  - 任意加入 `exposed_mcp_tools` 的 `WriteOperation` 工具，启动校验与生产预检阶段**必须**在 `BusinessApp` 上配置 `mcp_receipt_provider`（提供业务系统 `source: ResultSource`、动态授权钩子与 `async lookup(operation_id, *, principal: MCPPrincipal) -> OperationReceipt | None`，其底层可直接复用与进程内 `WriteOperation.receipt` 相同的系统集成 Gateway/Adapter，同时确保按 `(application_id, subject_kind, subject_id, operation_id)` 跨应用归属隔离并提供带时区 `recorded_at`），缺失直接阻止启动；
  - 只要暴露清单包含至少一个写工具，框架自动注册标准只读工具 `get_operation_receipt(operation_id)`：仅从输入参数读取合法 `operation_id`，强制验委托并经 `mcp_receipt_provider` 按 `(application_id, subject_kind, subject_id, operation_id)` 隔离查询，输出与本仓出站消费端完全一致的 `OperationReceiptResult(found, receipt, result_meta)`（无记录或跨主体均返回 `found=false, receipt=null`）。
- **操作标识、原始参数摘要与确认消费**：
  - 所有入站写工具强制要求合法 `params._meta["app/operation_id"]`（缺失或非法返回 `INVALID_ARGUMENT` / `not_sent`），并在 SDK 参数转换前基于原始 JSON 对象计算规范 `args_digest`（`sha256:...`）；源端查重发现指纹冲突时抛出 `OperationConflictError` 映射为 `OPERATION_CONFLICT` / `not_sent`；
  - 写工具执行通过 `IntegrationCallContext` 的 `before_http`（强制写请求标记与单次写派发）及 `on_write_dispatch`（自动承接 `CallRunner.run_async(..., write=True)` / `run_blocking(..., write=True)` 以及显式写派发登记）记录派发事实，未取得完成证据不得误报成功；
  - `WriteOperation(confirmation="direct", low_risk=True)` 免要求 `app/confirmation`；普通 `confirmation="confirm"` 写工具强制要求 `params._meta["app/confirmation"]`（缺失返回 `CONFIRMATION_REQUIRED`，验签失败、参数/工具/主体/操作 ID 错配、过期或重放均返回 `CONFIRMATION_INVALID`，均为 `not_sent`），有效期上限受 `AGENT_MCP_CONFIRMATION_MAX_TTL_SECONDS`（默认 300，范围 1..3600）约束。
- **数据库持久化 `jti` 防重放表（多实例安全）**：
  - 通过新增 Alembic 迁移在 `agent_app` 模式新增轻量防重放表 `t_mcp_confirmation_jti`（按 `(created_by, issuer, audience, jti)` 建唯一约束，保存 `expires_at` 与基础审计时间戳），并同步加入 PostgreSQL 运行时表权限核验清单（`SELECT`、`INSERT`、`DELETE`）；
  - 每次消费确认令牌时在短事务中原子插入记录（唯一冲突即拒绝重放），顺带按 `expires_at <= now` 清理已过接受窗口的旧记录；执行失败或取消绝不删除已消费记录。SQLite 与 PostgreSQL 行为一致，PostgreSQL 多实例部署天然具备跨实例原子防重放。

### 6. 复用既有独立工具审计表

- 通过同一 Alembic 迁移扩展 `log_tool_audit` 表的 `owner_kind` 约束允许 `'service'`（覆盖 `user`、`development`、`service`），不新增第二套审计表或内存异步审计队列，也不触碰绑定本应用对话会话的 `t_write_operation` 表。
- 每次入站 `/mcp` `tools/call` 均独立落盘 `log_tool_audit`：
  - `source = 'mcp_inbound'`，记录工具名、`effect`、`confirmation_mode`、`owner_kind` / `owner_id`、`operation_id`、本端生成的 `request_id`、授权结果、派发状态、终态、安全错误码原因、耗时及 `upstream_state`；
  - 透传记录调用方 `params._meta` 中的合法 `app/run_id`（缺失或非法时回落安全占位）与关联调用标识，同时保障本表 `(created_by, invocation_id)` 唯一性（每次入站调用由本端生成唯一审计调用号，并将远端 `app/invocation_id` 记入关联字段或安全诊断日志），杜绝外部传入重复标识导致审计写冲突或伪造覆盖；
  - 严禁将紧凑 JWT、Bearer 令牌或原始业务参数写入审计表或日志。

### 7. 契约版本解耦、同仓统一 Nacos 注册协议与健康降级

- **契约版本与快照检查**：
  - 新增 `AGENT_MCP_SERVICE_NAME`（默认取应用名）与 `AGENT_MCP_CONTRACT_VERSION`（开启 Nacos 暴露注册时必填，要求精确版本号，拒绝 `latest` 或通配符），与 `application.json` 的业务应用版本解耦；
  - 新增开发期脚本 `scripts/mcp_contract_snapshot.py`，按本应用的 `exposed_mcp_tools` 导出规范化 `tools/list` 契约并与仓库快照比对（默认只输出差异并以非零码退出，`--write` 显式更新），不打入运行时镜像。
- **同仓统一 Nacos 协议与默认降级**：
  - 新增暴露端 Nacos 注册配置并全部纳入配置白名单与 `.env.example`：`AGENT_MCP_NACOS_ENABLED`（默认 `false`）、`AGENT_MCP_NACOS_REQUIRED`（默认 `false`）、`AGENT_MCP_NACOS_PUBLIC_HOST`、`AGENT_MCP_NACOS_ENDPOINT_PORT`、`AGENT_MCP_NACOS_ENDPOINT_SCHEME`（默认 `http`，允许 `http`/`https`）；连接 Nacos 直接复用既有的 `NACOS_BASE_URL`、`NACOS_NAMESPACE_ID`、`NACOS_AUTH_MODE`、`NACOS_USERNAME`、`NACOS_PASSWORD` 与 `nacos-sdk-python==3.2.0`；
  - 统一注册与消费协议：注册端写入 `protocol = "mcp-streamable"`，端点元数据显式携带 `protocol`（`http`/`https`）、`address`、`port` 与 `path = "/mcp"`，工具定义比对直接复用本仓既有的完整规范化 JSON Schema 比较函数；
  - 启动流程：查询指定名称与精确版本——不存在则发布定义并登记端点；已存在且协议与完整规范化 Schema 一致则登记端点；发生协议或工具契约冲突时**绝不静默覆盖**；
  - 降级与健康检查：`/api/health` 新增非敏感 `mcp_service` 摘要（`enabled: bool`、`ready: bool`、`nacos_status: "disabled" | "ready" | "error" | "conflict"`）。`AGENT_MCP_NACOS_REQUIRED=false` 时，Nacos 不可达或契约冲突不阻断应用启动（`/api/health` 保持 200，`/mcp` 仍可静态直连）；`AGENT_MCP_NACOS_REQUIRED=true` 时注册失败或契约冲突直接阻断启动；
  - 优雅停机：收到停机信号时先撤销就绪并关闭 Nacos 注册客户端，随任务 11 的 `ExecutionSupervisor` 在共享 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内排空在途 `/mcp` 调用，再退出 MCP 会话管理器并逆序关闭外部资源。

### 8. 参考示例扩展、仓内双实例自环回归与清理旧跨仓脚本

- 扩展任务 11 新增的根级参考示例 `examples/equipment-integration/`，补充开启 `exposed_mcp_tools` 与 `mcp_receipt_provider` 的示范，验证同一组设备工具既可进程内使用又可经 `/mcp` 对外共享。
- 将原跨仓联调（静态直连、双用户权限、15 项错误码与字节裁剪、写确认一次性消费与指纹冲突、响应丢失查回执、跨端审计对账及 Nacos 协议字段往返）整体迁入本仓 `pytest` 双实例自环集成测试套件。
- **直接删除依赖外部兄弟仓库虚拟环境的旧 `scripts/joint_mcp/` 目录**，不保留历史兼容包装脚本。

## Testing Decisions

### 测试接缝（Testing Seams）与好测试判据

遵循“使用最高可观察接缝、最小化接缝数量、只测外部协议与行为而不耦合内部实现细节”的原则，本特性仅在以下三处工程接缝进行验证：

1. **主验证切缝（同仓双实例 MCP 协议自环切缝）**：在单仓 `pytest` 内同时运行暴露内置 `/mcp` 的应用实例 B（真实 FastAPI + `StreamableHTTPSessionManager` + SQLite/PostgreSQL 数据库）与消费方应用实例 A（真实出站 `RunTools`、`MCPTransport`、`StandardSigner`、`mcp_operations`、`mcp_receipts`），通过真实 HTTP 与 MCP 2.3.0 Streamable HTTP 协议验证全部安全隔离、授权桥接、结果裁剪、15 项错误码信封、写确认消费与防重放、响应丢失回执核对以及跨端 `log_tool_audit` 对账。
2. **装配、预检、数据库迁移与 Nacos 往返切缝**：复用 `create_app`、`check_production`、`/api/health`、Alembic 迁移与 PostgreSQL 权限校验测试及可控 Nacos SDK 桩，验证关闭态零影响、错误配置/缺少回执的启动期快速失败、默认降级 vs `AGENT_MCP_NACOS_REQUIRED=true`、同源协议字段往返（含 `mcp-streamable` 与 `protocol`/`address`/`port`/`/mcp` `path`）与契约冲突保护，以及新增 `t_mcp_confirmation_jti` 表的迁移和跨实例防重放语义。
3. **快速规则、契约快照与架构边界切缝**：复用快速单元测试、`scripts/mcp_contract_snapshot.py` 校验、静态导入矩阵（`test_imports`）以及容器/源码包交付脚本测试，确保内置 MCP 层零代理 SDK 依赖、交付产物不变且 `scripts/joint_mcp/` 彻底删除无断链或残留引用。

**已有测试先例**：直接沿用现有 `test_mcp_tools`、`test_nacos_mcp`、`test_tool_confirmations`、`test_tool_audit`、`test_database_migrations`、`test_imports` 与 `backend/scripts/tests/test_release.py` 测试模式，不引入外部仓库路径或跨虚拟环境脚本。

### 验收清单

按工单逐项记录验证方法与实际结果。通过的项勾选，失败或未执行的项保持未勾选并注明原因。

- [x] **EM01 默认关闭零影响、分层边界与配置预检。** 验证 `AGENT_MCP_SERVICE_ENABLED=false`（默认）时不暴露 `/mcp` 且现有全量测试行为不变；验证内置 MCP 服务端层零代理 SDK 依赖并通过 `test_imports`；验证全部新增环境变量纳入白名单与 `.env.example`，启动与 `check production` 拦截非法密钥长度、缺失 Bearer（非 local/非回环）、非法契约版本、缺失回执查询或缺失授权策略。（`.\service.ps1 verify` 1628 passed；工单 01 已验收，审查修复后支持 `AGENT_MCP_MAX_OUTPUT_BYTES > 65536`）
- [x] **EM02 `/mcp` 路径物理隔离与传输安全防护。** 验证 `/mcp` 位于 `AGENT_API_PREFIX` 之外且完全绕开 `RequestAccess`（携带网页用户 Cookie 无法免 Bearer 访问）；验证缺失或错误 `AGENT_MCP_BEARER_TOKEN` 返回 HTTP 401 + `WWW-Authenticate: Bearer`（仅 `local` 回环允许省略）；验证非法 `Host` 返回 421、非法 `Origin` 返回 403；验证 HTTP `X-Request-ID` 与公开 `result_meta.request_id` 独立隔离。（`test_mcp_service_server.py` 与 `.\service.ps1 verify` 通过；工单 02 已验收）
- [x] **EM03 全环境强制委托验签、授权桥接与服务账号红线。** 验证即使在 `APP_ENV=local` 且 `AGENT_AUTH_MODE=development` 下，缺失、过期、错受众、错签发方或篡改签名的 `app/delegation` 均返回 `UNAUTHENTICATED`（`not_sent`）；验证 `AGENT_MCP_DELEGATION_SECRET` 回退 `MCP_DELEGATION_SECRET`、多签发方白名单 `AGENT_MCP_ALLOWED_ISSUERS` 与自定义 `mcp_delegation_verifier`；验证用户委托按 `required_scopes` 与 `AccessPolicy.decide`（或工具级 `authorize`）动态放行/拦截；验证服务账号调用写工具一律拒绝、只读仅在显式 `public_only=True` 时放行。（`fast/test_mcp_service_rules.py` 与 `test_mcp_service_server.py` 通过；工单 02/03 已验收）
- [x] **EM04 同源工具声明、`@direct_tool(resource=...)` 注入、严格输入、结果裁剪与 15 项错误信封。** 验证 `exposed_mcp_tools` 支持同时引用 `local_tools` 与纯集成函数并生成准确 `inputSchema`（`additionalProperties: false`）、`outputSchema` 与读写注解；验证 `@direct_tool(resource=...)` 自动剥离仅位置客户端首参并在调用期绑定 `app_resources_context` / `integration_call_context`（含 `before_http` / `on_write_dispatch`）注入受控 `HttpClient`，且旧式 `@direct_tool(http=factory)` 在启动校验被明确拒绝；验证非法顶层字段与错类型在业务执行前返回 `INVALID_ARGUMENT`（不回显输入值）；验证 `OutputPolicy` 仅允许收窄且篡改元数据/条数时按 `INTERNAL_ERROR` 拒绝；验证 `AGENT_MCP_MAX_OUTPUT_BYTES` 对列表二分前缀裁剪（`size_limit`、保留可信 `total`、仅在 `page_info is not None` 时清除不安全游标而非分页列表保持 `page_info=None`，含 `ListResult` 子类额外字段保留）、单条超限返回 `OUTPUT_TOO_LARGE` 与 `summary_builder` 超限丢弃；验证 15 项 `PublicErrorCode` 与 `UpstreamExecutionState` 均准确落入 `isError=true` + `_meta["app/tool_error"]`，且日志不泄露 JWT 或敏感载荷。（`fast/test_mcp_service_rules.py`、`test_mcp_service_server.py`、`test_mcp_service_loopback.py` 通过；工单 02/03 与审查修复已验收）
- [x] **EM05 写工具强校验、DB 持久化 `jti` 防重放与自动回执。** 验证暴露任意 `WriteOperation` 工具而未配置 `BusinessApp.mcp_receipt_provider` 时在启动期快速失败；验证有写工具时自动注册 `get_operation_receipt(operation_id)` 并经 `mcp_receipt_provider` 按 `(application_id, subject_kind, subject_id, operation_id)` 隔离（无记录与越权均返回 `found=false, receipt=null`）；验证写工具缺失 `app/operation_id` 被拒、指纹冲突返回 `OPERATION_CONFLICT`；验证需确认写工具基于原始未转换参数校验 `args_digest` 并经 `t_mcp_confirmation_jti` 原子消费 `app/confirmation`（同实例与共享库多实例重放均返回 `CONFIRMATION_INVALID`，失败/取消不退回，过期记录可清理）；验证低风险免确认写工具必填 `app/operation_id` 但免 `app/confirmation`。（`test_mcp_service_server.py`、`test_mcp_service_loopback.py`、`test_mcp_service_store.py` 通过；工单 03 已验收）
- [x] **EM06 复用既有 `log_tool_audit` 审计与数据库迁移权限校验。** 验证新增 Alembic 迁移在 SQLite 实机升级/回退保护与 PostgreSQL 离线 DDL / `REQUIRED_TABLE_PRIVILEGES` 权限清单校验均通过，支持 `owner_kind='service'` 与 `t_mcp_confirmation_jti` 表；验证入站 `/mcp` 调用完整落盘 `log_tool_audit`（`source='mcp_inbound'`、调用方关联标识、本端 `request_id`、`operation_id`、授权/派发/结果与 `upstream_state`），不写入 `t_write_operation` 且不含任何令牌原文。（注：实时 PostgreSQL 迁移测试因离线环境未配置 `STORE_TEST_POSTGRESQL_URL` 跳过，按专项验收单独补跑；其余离线迁移/权限/审计用例全通过）
- [x] **EM07 契约版本解耦、快照脚本与同仓统一 Nacos 协议往返。** 验证 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION` 解耦于 `application.json` 版本，`scripts/mcp_contract_snapshot.py` 准确发现契约差异并支持 `--write`；验证暴露端 Nacos 注册复用 `NACOS_BASE_URL` 并写入 `mcp-streamable` 及 `protocol`/`address`/`port`/`/mcp` `path`，同仓消费端 `NacosRegistry.resolve` 可直接解析并通过完整规范化 Schema 比对；验证同版本契约冲突绝不覆盖远端；验证 `AGENT_MCP_NACOS_REQUIRED=false` 故障/冲突降级不阻断主应用（`/api/health` 返回 200 并报告 `mcp_service.nacos_status`），设为 `true` 时阻断启动。（`fast/test_mcp_contract_snapshot.py`、`test_mcp_service_nacos.py`、`test_nacos.py` 通过；工单 04 已验收）
- [x] **EM08 仓内双实例自环集成回归与旧 `scripts/joint_mcp/` 彻底删除。** 验证应用实例 A（出站 `RunTools`）与应用实例 B（入站 `/mcp`）的仓内 `pytest` 自环测试完整通过（覆盖静态直连、双用户交错权限、15 项错误码、写确认同意/拒绝/重放/指纹冲突、模拟响应丢失自动经 `get_operation_receipt` 恢复以及跨端审计对账）；核对旧 `scripts/joint_mcp/` 目录已彻底删除且仓库内无失效代码引用。（`test_mcp_service_loopback.py` 与仓内检索通过；工单 03/05 已验收）
- [x] **EM09 优雅停机排空与参考示例闭环。** 验证开启 `/mcp` 与 Nacos 注册后收到停机信号立即撤销就绪、在 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内下线 Nacos 注册并排空在途 `/mcp` 调用；验证 `examples/equipment-integration/` 开启 `/mcp` 暴露后的离线闭环校验 8/8 全部通过，且单后端镜像构建、源码发布包与模板生命周期脚本测试全部通过（零新增依赖、`uv lock --check --offline` 通过、默认助手不受影响，Docker 实机构建用例因本机未启 Docker 跳过）。（`examples/equipment-integration/verify.py`、`test_mcp_service_nacos.py`、`test_mcp_service_server.py`、`scripts/tests/test_release.py`、`scripts/tests/test_lifecycle.py`、`scripts/tests/test_container.py`、`../scripts/tests/test_release_template.py` 通过；工单 05 与审查修复已验收；最终评审修复版本 `691ded6` 已通过第 2 轮正式评审与完整离线全量测试：`1635 passed, 21 skipped, 530 subtests passed` 与仓根 `../scripts/tests` `7 passed`）

## Out of Scope

- 无大模型凭据的纯工具独立启动模式（`AGENT_MCP_ONLY=true`），留待后续出现跨团队高频独立公共工具实例需求时再增量扩展。
- Prometheus `/metrics` 指标端点与 `prometheus-client` 依赖。
- 独立 MCP 工程派生脚本、第二套 `BusinessApp` / `ModuleDefinition`、独立内存异步审计队列或第二套镜像/源码发布流程。
- 保留旧跨仓联调脚本 `scripts/joint_mcp/` 或对同级 `mcp-service-template` 仓库的运行时兼容。
- Nacos 3.3.1 真实集群线上实测可在常规离线回归外作为专项验收另行补充执行。

## Further Notes

- 架构取舍详见 [ADR 0030](../../docs/adr/0030-embedded-mcp-service.md)，统一领域用语见 [GLOSSARY.md](../../docs/GLOSSARY.md)。
- 本特性强依赖前置特性 [system-integration-runtime](../system-integration-runtime/spec.md) 提供的 `ResourceRegistry`、`ExecutionPolicy`、`CallRunner`、`ExecutionSupervisor`、`ResultMeta`、`ListResult` 与异常体系，实施顺序须先完成特性一再实施特性二。
- 规格评审通过后，建议依次通过 `/to-design embedded-mcp-service` 与 `/to-tickets` 细化 `mcp 2.3.0` 协议适配细节、Alembic 修订编号与实施工单拆分。
