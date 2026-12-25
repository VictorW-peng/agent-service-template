# MVP 任务 11 · 系统集成与受控外部资源运行时底座

Status: ready-for-agent

对应架构决策 [ADR 0029](../../docs/adr/0029-system-integration-runtime.md)，修订 [ADR 0011](../../docs/adr/0011-direct-service-calls.md) 的进程内直连执行约定，补充 [ADR 0016](../../docs/adr/0016-tool-result-visibility.md)、[ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md)、[ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md) 与 [ADR 0025](../../docs/adr/0025-tool-operation-confirmation.md)。

## Problem Statement

平台已收敛为单一 [Agent 服务模板](../../docs/GLOSSARY.md)，业务团队对接 MES、FDC、WMS 等厂内源系统的主路径回归应用后端内部的[系统集成层](../../docs/GLOSSARY.md)与进程内工具直连（源系统对 MCP 零感知）。但在实际工程落地中，模板现有的直连能力（[ADR 0011](../../docs/adr/0011-direct-service-calls.md)）存在四类明显短板：

1. **缺少应用级外部资源生命周期与跨层复用**：在正式认证模式下，现有直连 HTTP 工具每次运行尝试都会新建并销毁客户端连接池，既无法在应用启动阶段对关键下游做探活和就绪分级，也无法在关闭时逆序释放资源；同时普通业务路由（`business.router`）无法与 Agent 工具共用同一套托管连接池与防腐层。
2. **缺少有界并发、慢阻塞 SDK 隔离与响应体积防线**：同步阻塞型厂商 SDK 目前仅裸用标准线程池执行，超时后后台僵尸线程仍会持续消耗资源，缺少并发上限、排队超时与“线程真正退出后再归还名额”的保护；HTTP 调用也缺少按解压后字节数限流（防范 FDC 等大报文或压缩炸弹拖垮进程）、禁重定向与下游对账头透传能力；列表查询缺少统一的条数上限与可信游标防重防漏机制。
3. **缺少统一的数据溯源、完整性与上游执行状态表达**：业务工具在返回列表或上游报错时缺少标准载体区分“授权内零条”“条数截断”“未知数据时间”以及“未发出／明确拒绝／已完成／结果未知”，导致日志审计、错误脱敏以及后续按需通过[内置 MCP Service](../../docs/GLOSSARY.md) 对外共享时不得不重复造轮子。
4. **优雅停机预算过短且未贯通启停脚本**：应用服务器当前硬编码 2 秒优雅停机窗口，无法在服务滚动发布或停机时平稳排空在途外部系统集成调用，也不支持阻塞资源在晚结束线程退出后延迟释放。

## Solution

在不破坏现有 `@direct_tool(http=...)` 写法、对话 API 与数据库结构的前提下，将原独立 MCP 模板中与 MCP 协议解耦的高价值工程资产内聚吸收为 Agent 模板一级系统集成运行时底座，完成平台看板任务 11 的交付目标：

| 交付主题 | 业务开发者与运维可观察的结果 |
| --- | --- |
| 受控外部资源生命周期（强化 M12-03） | 在 `BusinessApp` 统一注册必要/可选[受控外部资源](../../docs/GLOSSARY.md)，应用启动按序探活、停机逆序释放；Agent 进程内工具与普通业务 API 共用同一套连接池与系统集成防腐层，`/api/health` 反馈非敏感资源状态并按必要资源就绪切换 200／503。 |
| 有界执行、受控 HTTP 与受控查询 | 提供不可变 `ExecutionPolicy`、`CallRunner`、`BlockingExecutor`、固定 Origin 长连接池 `HttpClient`（禁重定向、禁共享 Cookie、解压字节上限、直连守卫衔接及可选下游对账头透传）与 `QueryLimits`（`truncate`／`reject` 及严格游标翻页校验），防止慢下游或大报文拖垮单进程 Agent。 |
| 渐进式结果规范与上游错误分类 | 提供 `ResultMeta`、`ListResult[T]`、`DependencyError`、`BusinessError` 与上游执行状态枚举；进程内工具按需选用，规范异常自动映射至独立工具审计原因与安全脱敏反馈，并为后续特性二（内置 `/mcp` 暴露端）提供零重复定义基础。 |
| 共享停机排空与四数据源参考示例 | 引入 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 统一排空在途调用并协同双端启停脚本外层等待窗口；在模板仓根级提供不随业务挂载的四数据源（HTTP／异步 SDK／同步 SDK／受控只读查询）防腐层参考示例。 |

## User Stories

### 业务 Agent 开发者（系统集成与工具开发）

1. 作为业务开发者，我希望在 `BusinessApp` 中声明本应用依赖的外部系统资源（如 MES 客户端、FDC 客户端），让模板在应用启动时统一初始化、关闭时逆序释放，以便不再在每次工具调用里反复建连或手写全局单例。
2. 作为业务开发者，我希望把每项外部资源明确标为“必要”或“可选”，并支持按配置开关启用或禁用，以便核心系统连不上时在启动期尽早暴露故障，而辅助系统不可用时主助手仍能降级运行。
3. 作为业务开发者，我希望在普通业务路由（`business.router`）和 Agent 进程内工具（`run.call_direct` / `local_tools`）中取用同一套已注册的资源与系统集成防腐层，以便确定性业务页面与智能体共享同一份适配逻辑，外部源系统对大模型和 MCP 保持零感知。
4. 作为业务开发者，我希望在受模板升级保护的业务目录下按“系统集成层”和“工具层”清晰组织代码，并只从模板公共扩展层导入所有框架能力，以便后续升级模板时不产生冲突。
5. 作为业务开发者，我希望在应用级默认执行策略基础上，针对不同下游（例如响应较慢的 FDC 分析接口）派生更严格的超时、并发或查询上限覆盖策略，同时由框架硬上限拦截误配，以便防止单个慢接口拖垮整个应用。
6. 作为业务开发者，我希望通过共享执行预算作用域把一次工具内的多次下游查询约束在同一个绝对截止时间之内，且内层只能缩短不能续期，以便端到端响应耗时严格可控。
7. 作为业务开发者，我希望使用受控异步连接池客户端访问厂内 HTTP 接口，默认禁止自动重定向、自动重试和跨用户共享 Cookie，并按解压后的真实字节数限制响应大小，以便防止重定向越权、意外重复写入和超大报文导致的内存溢出。
8. 作为业务开发者，我希望在直连工具内部使用受控 HTTP 客户端发起只读或写入请求时，依然自动触发模板的发送前权限复核、写入单次派发守卫与读写请求标记校验，以便享受长连接池性能的同时不损失任何安全保证。
9. 作为业务开发者，我希望针对受信的厂内下游系统按需开启 `X-Agent-Run-ID` 与 `X-Agent-Invocation-ID` 对账头透传，而对未显式信任的外部地址默认不发送这些请求头，以便快速与 MES／FDC 服务端日志联合排障且不泄露内部标识。
10. 作为业务开发者，我希望同步阻塞式厂商 SDK 通过受限线程池执行，并在超时或取消后由框架保持占用名额直至阻塞线程真正结束，以便慢 SDK 堆积时立即触发并发拒载而不是无限堆积线程打垮服务。
11. 作为业务开发者，我希望通过受控查询限额工具在发请求前校验调用方请求的条数上限，并在分页拉取时自动拒绝缺失完整性标记、重复游标、空页续翻或总数自相矛盾的上游响应，以便避免死循环和把部分数据误当作全量统计。
12. 作为业务开发者，我希望按需使用 `ResultMeta` 与 `ListResult[T]` 构造工具返回对象，由框架强制校验真实业务数据时间（未知必为 `null`）、条数与总数一致性以及截断原因，以便清晰交付可信的数据来源与完整性事实。
13. 作为业务开发者，我希望在系统集成适配器中显式抛出带稳定错误码和上游执行状态（未发出、明确拒绝、已完成、结果未知）的依赖异常或业务异常，由框架自动将其安全文案返回给模型与用户并准确写入工具调用审计，以便排查故障时不泄露上游原始堆栈或凭据。
14. 作为业务开发者，我希望当工具执行结果处于 `unknown`（结果未知）状态时，返回给模型与用户的安全文案明确提醒“结果未知，请勿自动重试”，以便避免模型盲目重试导致重复下单或误判。
15. 作为业务开发者，我希望在模板仓内看到一个覆盖 HTTP、异步 SDK、同步阻塞 SDK 和受控只读查询四种数据源的参考示例，示范它们如何共用同一套领域防腐层与工具契约，以便团队照着样板快速接入厂内真实系统。

### 存量业务应用维护者

16. 作为已有业务应用的维护者，我希望不改动原有 `@direct_tool(http=...)` 与普通本地工具代码就能直接升级到新版模板，以便按业务节奏平滑迁移到新的受控资源底座。
17. 作为已有业务应用的维护者，我希望不声明任何外部资源时应用启动、健康检查、本地测试和容器交付流程保持原有默认行为，以便最小默认助手继续做到开箱即用。
18. 作为已有业务应用的维护者，我希望不选用 `ResultMeta` / `ListResult` 的进程内工具仍可返回原有字典或文本并继续配合 `ToolResultRule` 筛选，以便简单计算和已有工具无强制改造成本。

### 运维与部署人员

19. 作为运维人员，我希望通过现有 `/api/health` 接口就能看到各项托管外部资源的非敏感健康状态（`ready`、`disabled`、`error`），同时原有探针和 `--check-health` 校验脚本无需改地址就能继续工作。
20. 作为运维人员，我希望必要外部资源未就绪或服务开始停机排空时 `/api/health` 立即返回 HTTP 503，而可选外部资源故障时 `/api/health` 保持 200 并仅在该资源条目显示 `error`，以便负载均衡与告警策略能准确区分全站摘流与局部降级。
21. 作为运维人员，我希望在生产预检（`check production`）阶段就能发现非法的执行策略阈值、超过硬上限的配置值或非法停机预算，以便在发布前阻断错误配置上线。
22. 作为运维人员，我希望配置 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 控制滚动升级或停机时在途集成调用的排空预算，并确保应用服务、Linux 脚本和 Windows 脚本的外层停机等待窗口与该预算协调一致，以便停机既不会粗暴掐断正常收尾的下游调用，也不会因个别慢线程卡死整个退出流程。

### 平台与模板维护者

23. 作为模板维护者，我希望新的系统集成框架层保持零代理 SDK、零 Web 框架和零 ORM 依赖，严格遵循既有单向依赖矩阵，以便所有模块易于独立测试并能直接被后续特性二（内置 MCP 暴露端）复用。
24. 作为模板维护者，我希望参考示例不注册进默认业务应用、不被框架代码导入，也不随模板子树挂载或发版打包进入业务仓库，以便保持业务交付物纯净。

## Implementation Decisions

### 1. 一级系统集成框架层与单向依赖边界

- 参照既有外部知识库与提示词资产的分层约定，在框架层新增独立的一级系统集成子包，集中承载受控外部资源生命周期、不可变执行策略、有界并发与阻塞执行器、受控 HTTP 客户端、受控查询限额、结构化结果元数据模型及依赖/业务异常体系。
- **严格遵守单向架构依赖矩阵**：
  - 系统集成框架层零代理 SDK、零 Web 框架、零数据库/ORM 依赖，仅允许依赖运行时契约/错误模块、配置模块及标准 HTTP/数据校验库；
  - 公共扩展层统一重导出面向业务的全部系统集成声明、客户端、查询限额、结果模型与异常类型，业务代码仅从公共扩展层导入；
  - API 层、代理执行适配层及装配入口向下消费系统集成框架层；业务应用内部推荐按受升级保护的“系统集成防腐层”与“工具封装层”分目录组织。
- **不引入新第三方依赖**：完全复用仓库已锁定的 `httpx`、`pydantic` 与 Python 标准库，保持容器镜像构建与离线锁文件结构不变。

### 2. 应用级受控外部资源生命周期与跨层共用

- 在 `BusinessApp` 新增可选字段 `resources`（同步注册回调），在应用装配校验时检查回调签名，在 ASGI `lifespan` 启动阶段（早于接收请求）按登记顺序执行资源启动探活，在关闭阶段（在途调用排空之后）按逆序释放，且单项释放失败不阻断其余资源清理。
- `ResourceRegistry` 向注册回调暴露当前应用生效的不可变 `ExecutionPolicy` 与环境标识（`local` / `test` / `production`），支持注册实现同步或异步 `start()` / `close()` 协议的工厂，并显式声明：
  - 逻辑资源名（受限小写标识格式，拒绝重名）；
  - `required: bool`（必要或可选）；
  - `enabled: bool = True`（禁用时跳过构造与启停）。
- **启动失败与运行取用契约**：
  - 必要资源启动失败时，立即回滚清理部分初始化及已启动的资源，抛出安全启动失败异常阻止应用启动（日志与异常不泄露上游凭据或连接串）；
  - 可选资源启动失败时，将该资源记为 `error` 状态，应用继续启动且其他资源与工具正常可用；
  - 通过统一的资源访问器取用资源时，分别按禁用、未就绪/关闭中、启动失败抛出清晰的资源不可用异常层级，三者均继承统一的资源不可用基类且携带上游执行状态 `not_sent`。
- **跨层共用**：
  - 在应用启动阶段绑定资源容器后，进程内工具（`local_tools`、`@direct_tool`、`run.call_direct`、`run.call_local`）与普通业务路由（`business.router` 通过公共扩展层提供的请求资源辅助函数获取）访问的是同一份受控资源实例。

### 3. 不可变执行策略、有界并发与阻塞线程隔离

- **应用级默认 `ExecutionPolicy` 与硬上限**：提供不可变执行策略对象，默认参数从服务端环境变量读取并在启动和生产预检阶段校验；业务集成层可通过 `with_overrides(**values)` 派生局部策略（`None` 表示继承，拒绝未知字段、布尔值、非有限数字、非法范围与超出硬上限的值）。硬上限为：
  - 单次总时限：上限 60 秒（默认 10 秒）；
  - HTTP 并发上限：上限 100（默认 20）；
  - 通用异步并发上限：上限 100（默认 20）；
  - 同步阻塞工作线程上限：上限 32（默认 4）；
  - 排队最大长度：下限 0（默认 20）；排队超时：下限 0 毫秒（默认 500 毫秒）；
  - 单次查询最大条数：1..1000（默认 100）；
  - HTTP 解压后最大响应字节数：1 字节..10 MiB（默认 2 MiB）。
- **`CallRunner` 并发准入与共享截止时间**：
  - `budget(timeout_seconds=None)` 建立可嵌套的单调截止时间上下文，内层预算只能缩短而不能延长外层剩余时间；
  - `run_async(operation)` 先完成停机准入、截止时间与并发名额检查（满额时按队列容量与排队超时等待），拿到名额后才调用工厂创建并等待协程，超时时取消异步任务并按是否已发出分别标为 `not_sent` 或 `unknown`；
  - `run_blocking(operation)` 在拿到并发名额后提交至有界 `BlockingExecutor` 线程池；若调用等待超时或被取消，调用方立即收到对应超时异常（尚未被线程开始执行且取消成功标为 `not_sent`，已进入执行标为 `unknown`），但**并发名额一直保留到后台线程真正结束后才归还**，防止慢阻塞 SDK 在超时重试下无限积压工作线程；
  - `finish_with(finalizer)` 在资源关闭时停止新准入：若当前无在途调用则立即执行清理回调，若仍有迟到调用则推迟到最后一个在途调用真正结束后自动触发释放，不阻塞应用逆序关闭流程。

### 4. 无状态受控 `HttpClient`、直连守卫衔接与对账头透传

- **固定目标与安全传输**：
  - `HttpClient` 构造时强制接收绝对 `http`/`https` `base_url`（禁止内嵌用户名/密码、查询串或片段）与 `ExecutionPolicy`，内部持有一个受控 `CallRunner` 与 `httpx.AsyncClient` 长连接池；
  - 强制固定 Origin（所有请求仅接受单斜杠开头的相对路径，拒绝反斜杠、协议相对路径或经归一化越出原 Origin 的目标）、默认禁跟随重定向、禁自动重试、禁环境代理自动信任（`trust_env=False`）、不维护跨调用共享 Cookie；
  - 仅允许白名单调用级请求头与标量查询参数；流式读取响应并增量解压（支持无压缩、`gzip`、`deflate`，拒绝未知编码），对声明长度与真实解压后字节数均执行硬上限拦截，超过上限立即中止读取并抛出超限依赖错误，未超限时返回已缓冲可读的 `httpx.Response`。
- **与现有 `@direct_tool` 安全守卫衔接及向后兼容**：
  - 现有 `@direct_tool(http=factory, ...)` 写法与行为保持 100% 向后兼容；
  - 当业务函数在活动 `@direct_tool` 调用上下文中使用受控 `HttpClient` 发起请求时，客户端的请求发送前钩子自动与既有直连 `request_guard` 协同：复核当前运行状态、用户委托未变更、读写请求标记（`read_request_extensions` / `write_request_extensions`）与当前工具读写策略匹配，并针对写工具强制单次派发预留（`permit.arm` / `permit.claim`）；当同一 `HttpClient` 在非直连工具上下文（如 `business.router` 业务路由）中被调用时，不错误依赖工具派发上下文而正常执行固定 Origin 与字节限流保护。
- **受信下游对账头可选透传**：
  - `HttpClient` 默认 `propagate_correlation=False`；当业务针对受信厂内下游显式设为 `True` 时，在请求发送前再次确认目标仍为固定 Origin，然后透传当前活动调用的 `X-Agent-Run-ID` 与 `X-Agent-Invocation-ID`（并禁止在客户端默认静态头中手工预设这些保留头，防止伪造）；无活动工具调用上下文时不附带空值头。

### 5. 受控查询限额与游标完整性（`QueryLimits`）

- `QueryLimits(max_rows, overflow_mode="truncate"|"reject")` 独立于具体业务域，供数据库受控只读视图、HTTP 分页接口与厂商 SDK 共用：
  - `validate_requested(n)` 在发出任何外部 I/O 前拒绝超过上限的请求（`QUERY_LIMIT_EXCEEDED` / `not_sent`）；
  - `select(items, has_more=...)`（别名 `apply`）要求可信布尔 `has_more`，按 `truncate` 或 `reject` 处理超限；
  - `collect(fetch_page)` 循环拉取具名 `QueryPage` 并汇总为 `QueryWindow`，严格拦截非布尔 `has_more`、宣称还有下一页但缺失游标或游标重复、空页却宣称有下一页、以及跨页 `total` 矛盾或与当前条数冲突的非法响应（统一抛出 `DEPENDENCY_INVALID_RESPONSE` / `unknown`）。

### 6. 结构化结果元数据与稳定错误分类（分层采用）

- **公共结果元数据与列表不变量模型**：
  - 导出 `ResultSource`、`ResultMeta`、`build_result_meta`、`PageInfo`、`TruncationReason`、`ListResult[T]`（全部严格 `extra="forbid"`）。
  - `ResultMeta` 强制至少 1 个业务 `ResultSource(code, name)`、带时区或显式 `null` 的真实业务 `data_time`（禁止以请求时间冒充）、框架生成的 UTC `generated_at`、以及服务端当前调用的公开 `request_id`（进程内直接从活动工具调用上下文自动取得；无活动调用上下文或调用已结束后在派生子任务中调用均抛出异常）。
  - `ListResult[T]` 强制校验 `count == len(items)`、完整列表 `total == count` 且 `truncation_reason is None`、截断列表必有合法原因（`row_limit` / `size_limit` / `pagination`）且非分页截断时已知 `total > count`。
- **依赖与业务异常体系及进程内自动映射**：
  - 导出 `DependencyErrorCode`、`UpstreamExecutionState`（或在集成模块清晰命名的上游执行状态枚举，值域为 `not_sent` / `rejected` / `completed` / `unknown`，避免与运行时内部快照载体同名混淆）、`DependencyError` 与 `BusinessError`（要求审核过的全大写下划线 `business_code`、有界非空安全文案与合法上游执行状态）。
  - 进程内普通工具与直连工具**按需选用**这些模型与异常，不强制存量工具改写；一旦工具在进程内抛出 `DependencyError`、`BusinessError` 或资源不可用异常，框架在直连与本地工具执行边界自动将其映射为：
    - 独立工具调用审计的结构化安全 `reason` 与 `upstream_state`（不记录原始异常文本或内部资源名）；
    - 返回给模型和用户的脱敏安全提示（当上游执行状态为 `unknown` 时自动确保提示包含“执行结果未知、请勿自动重试”，并触发写入工具的既有回执核对与本轮写阻断机制）；
    - 当 `DependencyError` 的错误码为 `QUERY_SCOPE_DENIED` 时，按拒绝访问状态记录与反馈。

### 7. 健康检查扩展、配置规范与共享停机排空预算

- **健康检查 `/api/health` 扩展与就绪判定**：
  - 保持 `/api/health` 原有路径、核心字段（`status`、`app`、`version`、`model_configured`、`template_version`）与 `--check-health` 契约向后兼容；
  - 新增非敏感字段 `resources: dict[str, str]`（仅含逻辑资源名及 `ready` / `disabled` / `error` 状态，不暴露地址、凭据或原始异常）；
  - 当任意 `required=True` 资源处于非就绪态，或服务已进入停机排空阶段时，`/api/health` 返回 HTTP 503（`status="unavailable"`）；当所有必要资源就绪且未关闭时（即使部分 `required=False` 可选资源为 `error`），`/api/health` 返回 HTTP 200（`status="ok"`）。
- **配置变量与生产预检**：
  - 新增服务端配置变量并同步纳入配置白名单与 `.env.example` 中文说明/单位/敏感性校验：`AGENT_SHUTDOWN_TIMEOUT_SECONDS`（默认 `10`，范围 `1..60`），以及应用级默认执行策略变量（`AGENT_INTEGRATION_TIMEOUT_SECONDS`、`AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS`、`AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS`、`AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY`、`AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY`、`AGENT_INTEGRATION_BLOCKING_MAX_WORKERS`、`AGENT_INTEGRATION_QUEUE_MAX_SIZE`、`AGENT_INTEGRATION_QUEUE_TIMEOUT_MS`、`AGENT_INTEGRATION_QUERY_MAX_ROWS`、`AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES`），均在应用启动与 `check production` 阶段按硬上限严格校验。
- **共享停机排空与双端启停脚本对齐**：
  - 应用持有一个全局 `ExecutionSupervisor`（使用 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 作为共享绝对截止预算），所有经应用策略派生的 `CallRunner` 自动附着其上；
  - 收到停机信号时，`AgentServer` 立即标记服务不再就绪（`/api/health` 返回 503）、调用 `runs.begin_shutdown()` 并通知 `ExecutionSupervisor` 停止所有新调用准入、唤醒排队等待者；应用服务器自身的 `timeout_graceful_shutdown` 对齐 `AGENT_SHUTDOWN_TIMEOUT_SECONDS`；在 `lifespan` 退出阶段按同一剩余预算等待在途调用结束，预算耗尽后取消可取消的异步任务，随后按逆序释放托管资源（阻塞客户端经 `finish_with` 延迟收尾不卡死退出）；
  - Linux `service.sh` 的停机等待循环与 Windows `service.ps1` / 进程作业等待逻辑同步按有效 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预留外层余量（覆盖最大 60 秒预算，不再受原 30 秒固定循环限制）。

### 8. 四数据源防腐层参考示例

- 在模板仓根级 `examples/` 下新增独立的设备巡检系统集成参考示例（`examples/equipment-integration/`），不注册到默认业务应用，也不随 `template.py` 挂载或发版进入业务仓。
- 示例演示业务团队推荐的标准分层范式：
  - **系统集成防腐层**：HTTP、异步 SDK、同步阻塞 SDK 与受控只读查询四种适配器统一实现同一领域 Gateway 接口，全部通过 `ResourceRegistry`、`HttpClient`、`CallRunner` 与 `QueryLimits` 托管；
  - **工具封装层**：在同一领域服务之上声明只读查询工具（返回 `ResultMeta` / `ListResult`）与带确认和回执的写操作工具（`WriteOperation`），同时示范在普通业务路由与 Agent 工具间共用同一套资源与领域服务；
  - **独立离线校验入口**：提供一键离线验证脚本，覆盖四种数据源切换、权限归属复核、超限裁剪/拒绝、错误映射与写入确认回执闭环。

## Testing Decisions

### 测试接缝（Testing Seams）与好测试判据

遵循“优先复用最高层既有接缝、最小化新增接缝、只测外部可观察行为而不耦合内部实现细节”的原则，本特性仅依托以下三处工程接缝进行验证：

1. **主验证切缝（应用装配、HTTP 健康/业务路由与端到端工具运行切缝）**：复用现有 `create_app`、`check_production`、FastAPI 测试客户端（`/api/health` 与 `business.router`）及可控模型端到端运行夹具（`with_model` + `httpx.MockTransport` + 可控同步/异步模拟下游），直接验证资源启停生命周期、必要/可选就绪与 503 切换、受控 `HttpClient` 与直连 `request_guard` 协同、对账头条件透传、`CallRunner` 并发排队与阻塞线程延迟释放、结构化异常到审计表与安全文案的端到端投影，以及停机排空行为。
2. **快速规则与架构边界切缝（既有快速测试集 + 静态导入矩阵）**：复用仓库现有快速单元测试与 `test_imports` 静态导入检查，毫秒级验证 `ExecutionPolicy` 硬上限、`QueryLimits` 游标不变量、`ResultMeta`/`ListResult` 模型约束、配置白名单/预检规则，以及系统集成框架层的零 SDK/Web/ORM 单向依赖边界。
3. **双端脚本与参考示例独立验证切缝**：复用现有模板生命周期/脚本测试验证双端停机等待窗口对齐与业务挂载纯净性，并通过参考示例自带的离线验证脚本验证四数据源防腐层闭环。

**已有测试先例**：直接沿用现有直连工具回归（`test_direct_tools`）、写操作确认与审计回归（`test_tool_confirmations` / `test_tool_audit`）、应用预检与环境变量规则测试、静态导入边界测试（`test_imports`）及 Windows/Linux 启停脚本测试框架。

### 验收清单

按工单逐项记录验证方法与实际结果。通过的项勾选，失败或未执行的项保持未勾选并注明原因。

- [x] **SI01 框架分层、依赖矩阵与配置校验。** 核对系统集成框架层零代理 SDK、零 Web 框架、零 ORM 依赖，公共扩展层完整导出对外类型，静态导入矩阵测试通过；验证全部新增执行策略与停机配置项纳入白名单、`.env.example` 格式合规，启动与 `check production` 准确拦截越界、非有限或非法配置值。
- [x] **SI02 受控外部资源生命周期、就绪分级与跨层共用。** 验证资源按登记顺序启动、逆序释放且单项关闭失败不阻断其余清理；验证 `required=True` 启动失败回滚清理并阻止启动，`required=False` 启动失败记 `error` 但主应用可启动且 `/api/health` 保持 200；验证禁用、未就绪与启动失败分别抛出对应资源异常（`execution_state=not_sent`）且不泄露凭据；验证 `business.router` 业务路由与进程内 Agent 工具共用同一资源实例。
- [x] **SI03 不可变执行策略、有界并发与慢阻塞线程隔离。** 验证 `ExecutionPolicy.with_overrides` 拒绝未知字段和超硬上限配置；验证共享 `budget()` 只能缩短不能延长；验证 `CallRunner` 并发上限、排队长度与排队超时拒载（`CONCURRENCY_EXCEEDED` / `not_sent`）；验证 `run_blocking` 超时或取消后不阻塞调用方，但晚结束线程真正退出前持续占用并发名额，且客户端通过 `finish_with` 在活动调用结束后延迟释放。
- [x] **SI04 无状态受控 `HttpClient`、直连守卫协同与对账头透传。** 验证固定 Origin 路径约束、禁重定向、禁自动重试、无跨用户 Cookie 共享以及未压缩/gzip/deflate 流式解压字节硬上限拦截（含压缩炸弹）；验证在 `@direct_tool` 活动调用中使用受控 `HttpClient` 时自动触发 `request_guard` 权限复核、读写扩展标记校验与写操作单次派发约束，且在普通业务路由中可正常调用；验证 `propagate_correlation=True` 仅向匹配 Origin 的受信下游透传 `X-Agent-Run-ID` / `X-Agent-Invocation-ID`，默认关闭时不发送且禁止默认头伪造保留键。
- [x] **SI05 受控查询限额与游标分页完整性。** 验证 `QueryLimits.validate_requested` 在 I/O 前拒载超限请求；验证 `select`/`apply` 与 `collect` 在 `truncate` 与 `reject` 模式下的裁剪/拒绝行为；验证非布尔 `has_more`、缺失游标、重复游标、空页继续翻页与矛盾 `total` 均被拒绝为 `DEPENDENCY_INVALID_RESPONSE`。
- [x] **SI06 结构化结果元数据、错误体系与进程内审计/反馈映射。** 验证 `ResultMeta`（必选来源、带时区或 `null` 的真实 `data_time`、活动调用外拒绝构建）与 `ListResult[T]` 全部完整性不变量；验证进程内工具抛出 `DependencyError`（含 `QUERY_SCOPE_DENIED`）、`BusinessError` 与资源不可用异常时，工具审计记录准确落盘安全 `reason` 与 `upstream_state`，返回给模型与用户的文案严格脱敏且对 `unknown` 状态附带“结果未知、请勿自动重试”提醒，同时触发写工具回执核对与后续写阻断。
- [x] **SI07 现有直连与本地工具向后兼容。** 验证存量 `@direct_tool(http=...)`、普通同步/异步 `local_tools`、未声明外部资源的默认助手以及现有 `ToolResultRule` 回归全部通过，无行为退化。
- [x] **SI08 共享停机排空预算与双端启停脚本对齐。** 验证停机信号到达后 `/api/health` 立即切为 503、停止新调用准入、唤醒排队者、在 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内等待在途调用并在超时后取消可取消异步任务及逆序释放资源；验证 `serve.py` 优雅停机超时与 Windows/Linux 启停脚本外层停机等待窗口均对齐该预算（覆盖最大 60 秒配置）。
- [x] **SI09 四数据源防腐层参考示例与模板挂载纯净性。** 验证根级 `examples/equipment-integration/` 独立离线校验脚本覆盖 HTTP、异步 SDK、同步 SDK、受控只读查询与进程内读写确认闭环；验证默认模板未注册该示例，且模板挂载、子树升级与发布打包测试确认业务交付物不包含参考示例。

## Out of Scope

- 内置 `/mcp` 服务端暴露组件、`BusinessApp.exposed_mcp_tools`、`MCPSecurityMiddleware`、`app/delegation` 与 `app/confirmation` 入站验签、`t_mcp_confirmation_jti` 防重放表、`log_tool_audit` `service` 迁移、`get_operation_receipt` 自动注册、暴露端 Nacos 统一协议注册、仓内双实例自环回归与删除旧 `scripts/joint_mcp/`（以上全部归入顺序衔接的**特性二 `embedded-mcp-service`**）。
- 新增 Prometheus `/metrics` 端点或引入 `prometheus-client` 等新第三方依赖。
- 新增无大模型凭据的纯工具独立运行模式（`AGENT_MCP_ONLY`）。
- 修改现有对话 HTTP API、SSE 事件契约、前端对话模块或数据库迁移表结构。

## Further Notes

- 架构取舍与替代方案详见 [ADR 0029](../../docs/adr/0029-system-integration-runtime.md)，统一领域用语见 [GLOSSARY.md](../../docs/GLOSSARY.md)。
- 本特性规格评审通过后，建议继续运行 `/to-design system-integration-runtime` 细化模块接口与调用时序，再运行 `/to-tickets` 拆分实施工单；特性二 `embedded-mcp-service` 将直接复用本特性的受控资源、执行策略、结果模型与异常体系，可在评审完本规格后随时调用 `/to-spec embedded-mcp-service` 起草。
