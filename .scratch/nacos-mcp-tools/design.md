# Nacos MCP 工具的官方 SDK 接入与热更新设计

规格：[spec.md](spec.md) · [ADR 0003](../../docs/adr/0003-nacos-sdk-subscriptions.md) · [术语表](../../docs/GLOSSARY.md)

业务方在 Nacos 页面发布一份 MCP 环境绑定。每个 Agent 进程监听自己的配置，订阅获准版本，在本地维护可用工具目录。配置发布决定**允许用什么**，注册中心决定**该版本登记了什么、端点在哪里**，MCP 端点决定**现在能调用什么**。三者核对通过后，业务代码和模型分别取得获准工具。本文覆盖规格全部 8 个用户故事和 11 项验收。

## 模块与接口

### 模块分工

| 模块 | 设计与调用方 |
|---|---|
| `backend/pyproject.toml`、`backend/uv.lock` | 直接依赖 `nacos-sdk-python==3.2.0`，在 Python 3.13 和现有 AgentScope、MCP 依赖下解析并锁定。核对新增的 `a2a-sdk`、gRPC、Protobuf 和 KMS 依赖，验证容器的锁文件导出和安装。 |
| `backend/app/settings.py` | `NacosSettings` 读取部署环境。连接字段校验和 SDK 参数转换仅在配置了 Data ID 时执行。 |
| `backend/app/tools/nacos.py` | 保留 `NacosRegistry` 作为生产适配器。封装两类 SDK 客户端、回调、订阅句柄、连接状态及错误分类。复用绑定解析、端点来源和登记工具校验。删除 Nacos 手写 HTTP 请求、登录锁、令牌和过期时间管理。其他模块使用的 HTTP 能力独立保留。 |
| `backend/app/tools/catalog.py` | `open_catalog` 持有进程级目录和后台任务。`Catalog` 是唯一写入有效绑定、版本和目标的模块。集中处理变更、故障恢复、契约匹配和发送前授权。`RunTools` 保存本轮工具视图。 |
| `backend/app/tools/mcp_transport.py` | `MCPTransport` 负责 Streamable HTTP、SSE 连接、分页列举与单次执行。连接后核对实时契约，再执行目录提供的发送前检查。 |
| `backend/app/main.py`、`backend/app/agent.py` | 复用 FastAPI `lifespan`、`app.state.catalog`、`POST /api/runs` 和 `run_agent`。每轮生成 AgentScope Toolkit，普通与流式响应共用同一工具路径。 |

### 调用接口

外部接缝沿用 `async with open_catalog(...) as catalog`。每个请求调用 `await catalog.for_run(run_id)`。业务流程用 `await run_tools.call(service, name, arguments)` 取得 MCP 结果或处理 `ToolCallError`，模型只接触 `run_tools.toolkit`。业务通用调用入口由应用代码持有。请求无需管理 SDK 连接和订阅。

内部接缝继续使用 `open_catalog(registry=..., transport=...)` 注入真实适配器或测试替身。注册适配器扩展以下异步接口，SDK 类型限定在适配器内。

| 接口 | 实现与约束 |
|---|---|
| `watch_bindings(on_change) → Watch` | 用 `NacosConfigService.add_listener` 监听唯一的 Data ID 和 Group。异步回调只标记配置待核对。 |
| `read_bindings() → dict[str, Binding]` | 用 `get_config(ConfigParam(data_id=..., group=...))` 读取当前内容并校验。空绑定、无效内容、读取被拒和暂时断连须能区分。 |
| `watch_service(key, on_change) → Watch` | 用 `NacosAIService.subscribe_mcp_server(SubscribeMcpServerParam(...))` 订阅精确版本。每个句柄保存原 SDK 实例、参数及同一个回调对象。 |
| `resolve(binding) → list[Endpoint]` | 用 `get_mcp_server(GetMcpServerParam(mcp_name=..., version=...))` 主动确认指定版本，返回带登记定义和凭据约束的候选端点。 |
| `Watch.aclose()`、`NacosRegistry.__aexit__` | 幂等地失效句柄，分别调用 `remove_listener`、`unsubscribe_mcp_server`，最后 `shutdown`。部分创建失败时也按已取得的资源逆序清理。 |

配置和服务回调统一投递“需要重新核对”的信号。目录通过上述读取接口取得最新状态。这样即使回调缺少可排序的服务端版本号，早到或晚到的旧内容也无法直接覆盖新授权。监听断开和重连事件同样投递给目录，注明配置连接或具体服务及句柄标识。

### SDK 版本与兼容性

基线为 Nacos Server 3.3.1、Python 3.13 和官方包 3.2.0。包内导入路径为 `v2.nacos`。以下约束按 3.2.0 发布包核对，升级时重跑适配器测试。[官方发行包](https://pypi.org/project/nacos-sdk-python/3.2.0/)

- **配置监听。** 该版实际调用 `listener(tenant, group, data_id, content)`。按目标三元组绑定回调并核验身份。先监听再主动读，首次加载不依赖一次初始通知。SDK 使用 gRPC 变更通知并自行核对监听状态。[配置回调](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/config/model/config.py) · [配置监听实现](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/config/remote/config_grpc_client_proxy.py)
- **MCP 订阅。** 3.2.0 内部为已订阅的服务版本发起 gRPC 查询，每轮后等待 10 秒，详情变化时执行异步回调。生效时间还取决于网络和工具核对。SDK 内部会记录查询异常，部分失败不会传给业务回调。应用不再增加健康配置或全量服务的定时扫描。[订阅缓存实现](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/ai/model/cache/mcp_server_info_cache.py)
- **回滚与重新订阅。** 此版取消订阅时停止更新任务，重新订阅同一键命中缓存时可能跳过任务创建。采用每进程一个配置客户端、每个有效服务版本一个独立 AI 客户端。版本移除后关闭对应客户端，再次绑定时新建实例。只改授权时复用原订阅。代价是每个活跃服务版本各占一条 AI 连接和更新任务。实现时检查客户端关闭、日志处理器及任务数能否回落。[订阅与取消实现](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/ai/remote/ai_grpc_client_proxy.py)
- **重连通知。** 3.2.0 的高层配置与 AI 接口缺少统一重连回调。将版本相关访问集中在适配器内，配置端通过 `grpc_client_proxy.fetch_rpc_client(0)`、AI 端通过 `grpc_client_proxy.rpc_client` 获取现有 RPC 客户端，追加 SDK `register_connection_listener` 监听器，保留内置监听器。只使用本应用指定的单条配置监听。首次连接用主动读取补齐，关闭时先使回调失效。该接缝依赖 SDK 内部结构，升级须验证。[SDK 连接事件](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/transport/rpc_client.py)

## 数据结构

### 真实联调填写单

本机从根目录 `.env` 读取，Compose 使用 `env_file` 注入。地址、身份与配置位置属于进程启动参数。运行期变更发布到该位置的配置内容。实施时同步 [环境变量模板](../../.env.example)、[绑定示例](../../examples/nacos/agent-mcp.example.json) 和 [README](../../README.md#为业务-agent-准备-nacos-mcp-配置)。

| 字段 | 规则与迁移 |
|---|---|
| `NACOS_BASE_URL` | 填可达的 Nacos 客户端根地址，如 `http://nacos.example.test:8858/nacos`。拆出 `host:port` 和 `context_path` 传给 SDK，保留根路径及自定义上下文语义。按协议配置 TLS 并校验证书。SDK 无法表达的 HTTPS、代理或端口映射须明确报错，禁止降级为明文。 |
| `NACOS_NAMESPACE_ID` | 配置与 AI 客户端使用相同命名空间 ID，现场为 `public`。 |
| `NACOS_CONFIG_GROUP`、`NACOS_MCP_POLICY_DATA_ID` | 现场为 `DEFAULT_GROUP`、`agent-service-template`。空白组名取 `DEFAULT_GROUP`。空白 Data ID 跳过两个 SDK 客户端，只装配本地工具。 |
| `NACOS_AUTH_MODE=password` | 两类客户端都用 `NACOS_USERNAME`、`NACOS_PASSWORD`。现场用 `agent` 读配置和服务。SDK 自行取令牌并续期。 |
| `NACOS_AUTH_MODE=none` | 仅在部署明确选择且服务端允许匿名读取时使用。鉴权失败时停用受影响的远程能力。 |
| `NACOS_AUTH_MODE=access_token` | 3.2.0 的 `ClientConfig` 缺少直接注入现成 Nacos token 的公开配置。识别原 `NACOS_ACCESS_TOKEN` 模式并报告迁移提示，由部署方改用获准的账号凭据。禁止把 token 当成 AK/SK 或自动改用匿名身份。 |
| `MCP_SERVICE_AUTH_VALUE` 等 `MCP_*` | 仅在绑定同时声明 `headersFromEnv` 和 `credentialOrigin` 时读取。只对协议、主机、端口完全匹配的端点发送；阻止跨来源转发，禁止引用模型和 Nacos 密钥。 |

从 Agent 所在网络分别验证登录地址与客户端 gRPC 端口。现场主端口为 8858，默认偏移 +1000 对应 9858。本机曾验证 9858 TCP 可达，且 SDK 3.2.0 使用的 `/v1/auth/users/login` 能用现场业务账号取得令牌。容器连通性、SDK 双客户端的 gRPC 鉴权及订阅仍需实测。SDK 日志在创建客户端前设置为 WARNING 或更高，过滤异常中的令牌、请求头、原始配置与敏感 URL。3.2.0 登录代码会在 INFO 输出令牌，隔离并检查 SDK 自有文件日志。[登录实现](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/transport/auth_client.py)

### 环境绑定与运行状态

配置形状遵循[规格的工具授权与调用](spec.md#工具授权与调用)。以服务名为键，将字符串版本简写规范化为精确版本和 `tools="*"`。对象形式复用 `_binding`，校验字段、版本、名称数组和可选的 `description`。省略 `modelTools` 时继承业务范围，显式空数组仅允许业务侧使用，超出显式 `tools` 的名单使该服务失效。`tools=[]` 授权零项。所有状态由各进程独立持有。

| 数据 | 归属与约束 |
|---|---|
| `Binding`、`ServiceKey` | 绑定保存精确版本、两层授权、业务描述和凭据引用。订阅键为 `(namespace_id, service, version)`，版本相同且授权改变时复用连接并重新筛选。 |
| `Watch` | 适配器持有客户端、回调和唯一订阅标识。重新绑定同一版本也分配新标识，区分一次升级前后的同名回调。 |
| `Catalog` | 保存当前有效绑定、配置读取序号、每个服务的订阅标识、刷新代次、待执行任务、可用目标及故障分类。沿用 `pending`、`epoch` 的合并和失效语义。 |
| `Endpoint`、`Target` | 按 SDK 返回的 `McpServerDetailInfo` 提取端点、传输方式、启用的工具 Schema。目标关联服务版本、当前端点、工具定义及验证器。凭据禁止进入可打印表示。 |
| `RunTools` | 固定本轮已展示的模型工具名和业务可选目标，保存调用来源和运行 ID。快照只限定上限，每次调用再查当前授权。 |

配置客户端每次启动使用独立的空缓存目录，设置 `disable_use_config_cache=True`，结束时在客户端关闭后回收。SDK 会优先读取 failover 文件，单独关闭普通快照回退仍有风险。运行中只从本进程最近一次可信结果回退，禁止复用其他进程、上次启动或已撤销的授权。[配置读取实现](https://github.com/nacos-group/nacos-sdk-python/blob/3.2.0/v2/nacos/config/nacos_config_service.py)

## 关键流程

### 1. 启动、同步与退出

1. `lifespan` 进入 `open_catalog`，先建立本地工具能力。配置了 Data ID 时通过 `NacosConfigService.create_config_service` 建立客户端，注册配置监听，再主动读取一次。监听注册与首次读取之间发生发布时，将读取标为待更新并再次核对。
2. 同一个配置位置只允许一次读取在途。回调递增读取序号、标记待处理后返回。读取完成时若发现新通知到达，丢弃过时结果并处理最新一次。读取与校验结束后，在事件循环内一次性替换授权并失效旧目标，随后异步连接、退订和列举，网络等待期间其他服务可继续使用。
3. 通过 `NacosAIService.create_ai_service` 为新增的精确版本建立客户端。先订阅再主动查询。SDK 可能在订阅返回前调用回调，预先登记句柄标识并合并同键事件。首次注册中断时释放部分创建的资源。注册失败且仍获准的服务进入故障恢复队列。
4. 初次发现给配置初始化和读取共 5 秒，服务发现并行且每个服务共 5 秒，包含创建、订阅、查询及列举。达到预算后先提供已就绪能力，未完成项后台恢复。配置监听注册失败时记录降级并重建监听，恢复后重新读取。单次工具执行 20 秒，整轮请求含刷新共 90 秒。
5. 退出时先标记目录关闭，停止接收回调，取消并等待刷新、恢复及未完成的创建任务。移除配置监听，逐个取消服务订阅并关闭客户端。单项清理失败继续处理其他资源。SDK 实例、缓存目录和日志处理器跟随其所有者释放。

### 2. 在页面发布绑定

`Catalog` 对完整配置求差异，先提交权限收窄和旧目标失效，再异步核对新增能力。每个服务同一时间合并相同代次的请求刷新与事件刷新。任一任务提交结果前比较当前订阅标识和代次，丢弃过时的成功或失败。回调只设置待处理标记，避免在 SDK 回调内等待自身退订。

| 页面操作 | 目录与订阅的变化 |
|---|---|
| 新增或恢复绑定 | 只订阅新选定的版本。核对成功后同时更新业务目标和模型可见范围。 |
| 只调整 `tools` 或 `modelTools` | 立即按新范围缩减可用目标。已核对且仍获准的目标继续可用。新增授权完成登记、实时契约核对后开放。未变的服务复用原状态。 |
| `1.0.0 → 1.0.1` | 先使旧版本失效，退订旧版本，独立订阅和验证新版。新版不可用时只隔离该服务。回滚按同一流程重新绑定。仅注册中心 `latest` 变化时继续使用原精确版本。 |
| 移除、清空或删除 | 移除对应业务与模型目标，取消相关订阅。`{}` 或成功查询确认内容为空时清空远程目录，继续监听原 Data ID，支持重新发布。 |
| 无效配置 | 收到不可解析的整份内容时关闭远程分派并保留配置监听。可解析的对象中只隔离非法条目。日志区分空配置、解析失败和访问被拒。 |

### 3. 同一版本的登记变化与端点变化

SDK 服务回调 `(mcp_id, namespace_id, mcp_name, detail)` 触发受影响版本的核对。校验订阅身份，重新按精确版本查询登记。任何已确认撤销的端点或工具立即失效。相同登记重复通知时复用等价目标，避免打断正在准备的调用。

1. 校验 `namespaceId`、`name`、`versionDetail.version` 和可选的 `version`。身份矛盾、服务禁用、版本下线时隔离该项。优先使用已暴露的 `frontendEndpoints` 及其传输协议，只有无前端端点时才选择 `backendEndpoints`。候选按剩余发现预算分摊超时，逐个检查协议、路径和凭据来源。
2. 从 `toolSpec.tools` 和 `toolsMeta` 排除禁用、重名、缺少合法 Schema 的工具。调用 `MCPTransport.list_tools` 取得实际列表，复用 `contracts_match` 和 `checked_validator`。按配置批准、登记启用和端点可用三者的交集生成目标。单项不匹配保留其他有效工具。
3. `for_run` 刷新已连接 MCP 端点的实际列表，捕获仅在端点发生的消失和恢复。对临时不可达的服务，由后台按原绑定重试。现有 30 秒间隔仅用于故障恢复。SDK 内部订阅查询可能吞掉下线或拒绝异常，因此在**实际调用选中的服务**时增加一次有界的 SDK 精确版本复核，同键并发合并。发现登记变化时先失效相关目标，再重新核对。明确拒绝或版本不存在时拦截该调用。健康空闲时应用没有定时全量查询任务。

### 4. 业务调用、模型调用与撤权

`RunTools` 用服务名和工具原名定位业务目标。模型只获得 `modelTools` 允许的唯一名称，重名时保留本地工具，排除有歧义的远程项。业务入口按服务名区分同名工具。模型构造未提供的工具名时按现有 `RunToolkit` 拒绝并审计。

两条路径共用 `RunTools._call`。先检查本轮目标、当前来源权限和参数，再执行选中版本的复核。`MCPTransport.call(endpoint, name, arguments, *, before_send)` 在会话建立、分页列举和契约核对后，同步调用 `before_send()`，紧接着发起一次 `client.session.call_tool`。在确认分派与调用 SDK 之间没有其他异步准备步骤。

- 最终检查重新读取目录，比较本轮与当前的服务、版本、订阅标识、端点、凭据来源和契约，校验当前工具授权。模型还要检查当前模型名单与名称唯一性。只比较端点对象会漏掉同一 URL 换版及仅收窄模型权限的情况。
- 已撤权、变更目标或参数不合法时，在本地返回 `ToolCallError`，模型路径转换为失败的工具结果。调用前拒绝不会把健康服务标记为离线。旧请求不得自动改投新版本或新地址。已交给 MCP 会话发送的调用允许完成，结果和日志按实际发出的版本归属。
- 连接与执行故障按服务隔离，旧任务失败须验证代次再更新目录。保留工具自身返回的业务失败与传输失败的区别。恢复时只重新发现和列举，业务调用最多发送一次。普通及流式回答通过 `tools.unavailable` 和失败结果说明无法核实的事项，保留已取得的结果。

### 5. 断连回退与重连

| 观察到的情况 | 可用范围与恢复动作 |
|---|---|
| 冷启动无法取得可信配置 | 提供本地工具。连接暂时失败时后台恢复 SDK 客户端和监听，取得有效配置后装配。 |
| 已运行，配置连接暂时中断 | 沿用本进程上次有效授权，仍检查 MCP 端点。记录进入回退的时间。重连后立即读取该 Data ID，再按最新绑定复核服务列表。 |
| 单个 AI 连接中断 | 只允许该版本上次核对通过、仍在当前绑定范围内且实际端点可用的工具。重连后复核该版本。配置侧在此期间的撤权优先。 |
| 两类连接同时恢复 | 先核对配置，再核对仍获准的版本。以当前句柄去重，缺失的监听或订阅重新建立。新旧回调交错时只有当前代次可提交。 |
| 明确的鉴权拒绝、删除、下线、契约失效 | 立即停用对应范围，清除可回退目标。仅受影响服务进入隔离。重新获得可信配置与登记后才能恢复；权限恢复后可通过配置重新发布或重新建立连接触发核对。 |

每次更新记录实例标识、命名空间、分组、Data ID、进程内变更序号、来源、版本、受影响工具、失败分类及恢复状态。调用记录复用 `run_id`、来源、服务名、实际版本、工具名和结果分类。未发送的拒绝记录请求选择的版本。运维可按实例和序号串联一次变更前后的调用，日志过滤原始参数、密钥和工具响应正文。

## 测试设计

沿用 [规格验收清单](spec.md#验收清单) 的顺序。`backend/tests/test_nacos.py` 和 `test_mcp_acceptance.py` 中模拟 Nacos HTTP 报文的部分改为可控 SDK 适配器。端到端离线测试保留真实目录、MCP 分派、AgentScope 循环、FastAPI 生命周期及模型请求捕获。用事件屏障暂停查询、连接和调用，按指定次序释放，避免依赖固定等待时间。

| 验收项 | 测试接缝与观察结果 |
|---|---|
| 1 官方 SDK | `test_nacos.py` 覆盖 SDK 参数、认证模式、缓存隔离、登录失败、回调参数顺序、直接查询与退订。检查依赖锁和运行路径，模拟 SDK 不可用时验证无手写 Nacos HTTP 兜底。 |
| 2 启动与关闭 | `open_catalog` 在无 Data ID、启动窗口内发布、超时及部分创建失败下反复进入和退出，核对本地时钟、首轮目录、有效句柄数、任务及日志处理器。 |
| 3 配置热更新 | 同一 `TestClient` 中新增、移除、清空、删除、重建，另开不同 Data ID 的目录核对隔离。统计空闲时应用主动发起的调用，单独记录 SDK 自身流量。 |
| 4 版本隔离和回滚 | 将 `test_data_id_limits_dispatch_and_upgrades_only_after_restart` 改为在同一生命周期发布、升版、回滚，再触发原版本新通知。覆盖同 URL、旧回调迟到及新版不可用。 |
| 5 服务订阅 | 保持绑定内容一致，改变登记端点或启用状态，核对回调、重新列举和实际调用目标。模拟 SDK 查询失败未投递回调，通过分派复核拦截下线版本。 |
| 6 两种调用路径 | `test_catalog.py` 与 `test_mcp_transport.py` 覆盖授权矩阵、名称冲突、非法参数、凭据来源、两种传输和契约变化。比较模型收到的定义、业务结果和实际请求次数。 |
| 7 撤权与并发 | 在模型选取后、会话列举期间和已发送后分别撤权。验证仅撤模型权限仍允许业务调用，移除工具拦截两条路径。模拟重复发布、乱序完成、旧任务失败和快速回滚。 |
| 8 断连回退 | 注入旧快照、冷启动失败、运行中断连、断连期间撤权、恢复顺序颠倒和明确拒绝。核对重连收敛，已失效的目标无法复活。 |
| 9 局部故障 | `test_runs.py` 和集成用例核对 5/20/90 秒预算、JSON 与 SSE 部分回答、其他服务可用、恢复后下一问成功、旧调用未被重放及日志脱敏。 |

在 `backend/` 执行 `uv lock --check`、`uv run --locked python -m unittest discover -s tests`。按 [README](../../README.md) 的部署入口验证 Python 3.13 镜像内的 SDK 导入、登录、gRPC 连接、重启清理及只读身份。离线回归使用测试替身，真实验收单独记录。

### 10. 真实配置监听与调用

1. 从现有环境读取 `public / DEFAULT_GROUP / agent-service-template`。记录实例、进程启动时间、绑定版本和工具范围。先核实业务账号对配置和 MCP 服务都有读取权限。记录原始配置供页面恢复，验收记录仅保留脱敏字段。
2. 以已批准的 `search_docs_by_lang_chain` 为例，在业务入口和 `POST /api/runs` 分别执行文档搜索。业务方在页面把 `modelTools` 改为 `[]` 并发布，等待该实例记录配置回调与应用完成。下一问核对模型工具清单，业务入口仍可搜索。再恢复原配置，验证模型实际调用及回答。未授权工具在本地拒绝。
3. 保存两次发布的时间、同一进程标识、回调及目录变化、实际工具范围、运行 ID 和脱敏结果。业务身份全程只读。测试结束在页面核对原有绑定已恢复。

### 11. 真实注册订阅与升版

1. 在可受控变更的获准服务上保持 Data ID 内容与版本不变，通过页面改变可恢复的登记端点或实例状态。记录 SDK 服务回调、登记查询、工具核对及随后的真实调用，再恢复原状态。分别记录 SDK 实际通知延迟和目录就绪时间。
2. 在核实两个版本均在线后，用 `langchain-docs` 验证 `1.0.0 → 1.0.1 → 1.0.0`。每次只在配置中心改业务 Agent 的绑定，核对订阅键、回调、实际 SDK 详情版本及调用日志。两个版本曾指向同一 URL，验收须有版本证据。回滚后再次验证获准版本的变更可达。
3. 以上场景分别记录结果。缺少可控实例变更或相应页面权限时，对应项保持待验并说明缺口。只有发布、真实回调、同进程更新和调用证据齐全后，才勾选对应的规格验收项。

## 待确认问题

| 项目 | 当前判断及影响 |
|---|---|
| 现场同版本变更 | 需在实施联调时确认哪一个已获准的 MCP 服务允许临时调整端点并恢复。仅通过 Data ID 切换两个版本可验证升版，仍需同版本事件验证订阅。 |
| SDK 兼容性 | 需实测锁定依赖与部署网络、双客户端重连、删除通知、版本下线错误分类及回滚后持续订阅。若现场使用静态 token 或 HTTPS 代理，迁移前须核对 SDK 对应能力和可用的连接方式。 |

评审人、评审日期、工作量待填。评审结论待填。

## 修订记录

| 日期 | 改动 | 原因 |
|---|---|---|
| 2026-12-08 | 初稿，给出工具装配、固定版本核对、故障恢复与真实联调配置 | 将已确认规格展开为可实施、可验收的设计 |
| 2026-12-08 | 调整专用与共享 MCP 的环境绑定，改由 Nacos 配置中心分发，区分注册发现和端点执行授权 | 避免每次部署在环境变量中抄写服务与工具清单 |
| 2026-12-08 | 将每个 Agent 的服务名、版本和工具范围统一到该环境的一份 Nacos 配置 | 使新增服务和升级版本都只改一处 |
| 2026-12-08 | 加入业务显式调用入口和可选的 `modelTools`，补充配置示例及双入口验收 | 支持业务流程的必需步骤，并可单独收窄模型自主调用的范围 |
| 2026-12-08 | 工具发现限时 5 秒，单次远程执行限时 20 秒，整轮请求限时 90 秒 | 真实搜索曾触及发现预算，为查询留出执行时间并保留故障回答时间 |
| 2026-12-09 | 按官方 SDK 规格重写设计，补充配置监听、精确版本订阅、撤权、断连回退和同进程联调 | 支持业务方通过 Nacos 页面独立发布绑定、升版和回滚 |
