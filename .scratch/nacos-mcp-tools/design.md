# 业务 Agent 发现并调用 Nacos 中的 MCP 工具设计

规格：[需求与验收清单](spec.md) · [固定版本绑定决策](../../docs/adr/0002-mcp-service-version-binding.md)

## 模块与接口

每个 Agent 在每个环境指定一个 Nacos 配置 Data ID。该配置是本 Agent 选用哪些 MCP 服务、精确版本和工具范围的唯一来源。注册中心提供这些版本的定义和端点。Agent 按请求创建，工具发现、当前状态和故障恢复由应用生命周期管理。

| 位置 | 实现设计 |
|---|---|
| `backend/app/settings.py` | 从 dotenv 读取 Nacos 连接信息、绑定配置 Data ID 和本机凭据引用。Data ID 留空时仅启用本地工具。模型配置与 MCP 配置分别校验。 |
| `backend/app/tools/catalog.py`（新增） | 提供异步上下文管理器 `open_catalog(settings)` 和 `await catalog.for_run()`。进入上下文时登记本地工具并完成首轮发现，退出时取消并等待恢复任务，关闭客户端。每次运行取得 `tools = await catalog.for_run()`，其中 `tools.call(service, name, arguments)` 供业务流程显式调用，`tools.toolkit` 及对应的不可用能力说明供模型使用；请求处理方无需操作 Nacos、比较 Schema 或管理重试。 |
| `backend/app/tools/nacos.py`（新增） | 用同一运行身份读取本应用的绑定配置，再提供内部异步查询 `resolve(namespace_id, name, version)`，返回该精确版本的工具定义和远程端点。封装 HTTP 鉴权、响应校验及错误分类。复用现有依赖树中的 `httpx`，实现时将其声明为直接运行依赖并更新锁文件。 |
| `backend/app/main.py`、`backend/app/agent.py` | 在 FastAPI lifespan 打开工具目录，沿用 `POST /api/runs`。在现有运行超时范围内取得工具集，传给 `run_agent`，把不可用能力加入本轮上下文。保留现有模型配置检查、本地时钟、JSON 回答及 SSE 事件格式。 |

**装配方式。** 直接给 AgentScope 的 `Toolkit(mcps=...)` 传客户端可以动态列举工具，但 SDK 在准备模型描述和执行时都可能重新枚举。若端点临时多出 C，两次枚举之间就可能改变可调用集合。设计采用请求级工具集：先列举远端工具、按登记契约与授权筛选，按服务名和工具原名保存通过核对的调用对象，再将满足 `modelTools` 的对象适配到 `Toolkit(tools=...)`。通用业务调用入口只交给业务代码，不能注册为模型工具。两条入口复用同一批调用对象。每次成功刷新都按两层范围重新筛选。[AgentScope 2.0.12 Toolkit](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/tool/_toolkit.py) · [MCPClient](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/mcp/_mcp_client.py)

## 数据结构

### 专用服务与共享服务的授权

Nacos 3.3.1 的 MCP Client API 按命名空间、服务名、版本查询，入口要求 AI 资源读权限。内置可见性插件按整个 MCP Server 设置 `PRIVATE` 或 `PUBLIC`，覆盖其所有版本。私有资源可通过显式授权共享给指定身份或角色；运行身份还须满足接口读权限。启用内置策略时，新建 MCP 通常默认为公开，部署方应核对实际 scope、Client API 鉴权和可见性插件状态。默认插件将显式可见性授权映射到 `@@visibility/{namespaceId}/{resourceType}/{resourceName}`。业务应用持有只读运行身份，发布者或管理员设置资源 scope 并管理授权。[3.3.1 查询实现](https://github.com/alibaba/nacos/blob/3.3.1/ai/src/main/java/com/alibaba/nacos/ai/controller/McpClientController.java) · [3.3.1 scope 管理](https://github.com/alibaba/nacos/blob/3.3.1/ai/src/main/java/com/alibaba/nacos/ai/controller/McpAdminController.java) · [官方可见性规则](https://nacos.io/en/docs/latest/plugin/visibility-plugin/)

| 使用场景 | 管理方式 |
|---|---|
| 一个 Agent 专用的 MCP | 将服务设为私有，向该 Agent 在此环境的运行身份授予发现权限。在该 Agent 的 Nacos 配置中只写服务名和精确版本即可显式批准整版工具。 |
| 多个 Agent 共用一个 MCP | 提供方登记一份服务。把需要发现它的 Agent 加入对应读角色，各应用的环境绑定分别批准整版或点名的工具。服务的所有权、端点和工具 Schema 仍由提供方维护。 |
| 共享服务中有敏感操作 | Nacos 的可见性授权对象是整个 MCP Server。模板按绑定限制模型可见、可分派的工具；真实 `tools/call` 直达 MCP Server，由服务端或已有网关根据调用身份检查工具、操作及数据权限。要使直接访问端点的调用方也受限，必须在该处执行鉴权。 |

每个 Agent 的配置决定要装什么。Nacos 可见性和 Client API 权限决定能读哪些服务。启动时只查询该配置中的名称和精确版本。标签、搜索命中、同一命名空间以及读取公开服务成功都不会自动给应用增加工具。[MCP Registry](https://nacos.io/en/docs/latest/manual/user/ai/mcp-registry/)

### 环境绑定与运行状态

| 数据 | 字段与规则 |
|---|---|
| 环境绑定 | 每个 Agent、每个环境使用一项 Nacos 普通配置。配置与服务均位于该环境的命名空间；部署通过 `NACOS_CONFIG_GROUP` 和 `NACOS_MCP_POLICY_DATA_ID` 指定配置组与 Data ID。内容是以服务名为键的 JSON 对象。字符串值表示批准整个精确版本；对象值须显式给出 `version` 和 `tools`（名称数组或 `"*"`）。对象可带业务用途说明 `description`。空对象表示未接入远程服务；空工具数组批准零项。拒绝浮动版本，注册中心返回的版本须与配置匹配。 |
| 凭据 | Nacos 读权限和 MCP 业务调用凭据分别配置。MCP 服务可在绑定中指定 `headersFromEnv`（请求头名到环境变量名）和 `credentialOrigin`（允许接收凭据的协议、主机、端口）。配置仅允许发布方写入，运行账号只读本应用的 Data ID。仅可引用为 MCP 端点专设的凭据变量，禁止引用模型或 Nacos 凭据；端点来源不匹配或凭据缺失时禁用该绑定。 |
| 进程状态 | 每项依赖保留服务名、获准版本、登记定义、上次成功解析的端点、本轮可用工具和不可用原因。整项服务不可达时退出请求刷新队列，进入后台恢复。部分工具缺失或定义不符时，其他工具照常参与请求刷新。状态只在进程内保存。 |

### 业务流程与模型分别可以调用什么

| 每项服务的绑定 | 业务入口 | 模型入口 |
|---|---|---|
| 精确版本字符串简写 | 该版本已登记、端点核对通过的全部工具 | 同业务入口 |
| 对象绑定，省略 `modelTools` | `tools` 批准且核对通过的工具 | 同业务入口 |
| `modelTools: []` | 同上 | 此服务无工具向模型开放 |
| `modelTools: ["list_alarms"]` | 同上 | 仅在 `list_alarms` 已获准且核对通过时提供它 |

`tools: []` 使两个入口都没有可调用项。配置中的名称均为对应服务的工具原名。`modelTools` 显式填写时须为名称数组；若它包含显式 `tools` 数组以外的名称，或值为 `null` 等错误类型，记录该绑定的配置错误并隔离此服务，其他服务照常。使用 `tools: "*"` 时，运行中按当前固定版本的登记定义、端点实际契约与模型名单取交集，单个工具暂时缺失按原有恢复规则处理。

业务流程可执行 `await tools.call("equipment", "query_device_status", {"device_id": device_id})`，直接取得该工具的 MCP 结果。成功时保留返回内容和可用的结构化数据；拒绝、参数无效、端点故障或 MCP 错误结果均向调用方明确报告失败。巡检流程据此决定终止或继续生成部分报告。模型入口只按本轮 Toolkit 的映射分派，模型请求未知名称时也不能转交给业务入口。两条入口在发送 MCP 请求前都校验授权和具体入参，记录运行标识、调用来源、服务、版本、工具及结果状态。业务代码无需知道端点、凭据或版本号。

### 真实联调填写单

**直接编辑仓库根目录的 `.env`。** 本机后端通过 `load_dotenv` 读取它，Compose 已用 `env_file: .env` 注入容器。[.env.example](../../.env.example) 列出部署字段，配置组预填 `DEFAULT_GROUP`。模型沿用原有的 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY`。Compose 修改环境变量后需重新创建应用容器。以下地址和值仅示范格式。

| 字段 | 何时填写 | 填什么 |
|---|---|---|
| `NACOS_BASE_URL` | 联调必填 | 从 Agent 主机或容器能访问的 **Client API 根地址**，带协议、端口、实际上下文路径，例如 `https://nacos.example.test/nacos`。填到上下文根即可。 |
| `NACOS_NAMESPACE_ID` | 联调必填 | MCP 注册所在的命名空间 **ID**，自定义命名空间通常是一串标识；确在公共命名空间时填 `public`。 |
| `NACOS_AUTH_MODE` | 联调必填 | 填 `none`、`password` 或 `access_token`。空值表示尚未配置。 |
| `NACOS_USERNAME`、`NACOS_PASSWORD` | `password` | 对该命名空间和 MCP 资源有读取权限的账号、密码。 |
| `NACOS_ACCESS_TOKEN` | `access_token` | Nacos 签发的有效 token 原值。使用此模式时，凭据到期后须由部署方更新。 |
| `NACOS_CONFIG_GROUP` | 默认 `DEFAULT_GROUP` | 填配置列表中该 Data ID 所在的 Group。本机联调显式填写 `DEFAULT_GROUP`。 |
| `NACOS_MCP_POLICY_DATA_ID` | 接入 MCP 时必填 | 填 Nacos 配置中心里本应用的 Data ID，例如 `equipment-agent.mcp.json`。本机联调使用 `agent-service-template`。账号须能读取这一项配置及所需 MCP 服务。 |
| `MCP_SERVICE_AUTH_VALUE` | 绑定显式引用且 MCP 端点需要凭据时 | Agent 连接和调用这个 MCP 端点时使用的 HTTP 请求头值。若服务要求 Bearer 鉴权，填完整的 `Bearer <令牌>`；若要求 API Key，填对应值并按服务约定指定头名。此变量只发往绑定允许的 MCP 来源。无需端点鉴权时留空。 |

**Nacos 配置示例。** 在 `NACOS_NAMESPACE_ID` 和 `NACOS_CONFIG_GROUP` 指定的位置发布该 Data ID。示例中巡检流程可显式查询设备状态，聊天模型只能自主查询设备报警。工单服务沿用省略 `modelTools` 的写法，两个入口均可查询工单。联调直接从实际登记的工具中核对哪些已获准、哪些未获准。配置发布权限留给部署方。

```json
{
  "equipment": {
    "version": "1.2.0",
    "tools": ["query_device_status", "list_alarms"],
    "modelTools": ["list_alarms"]
  },
  "work-orders": {
    "version": "2.4.1",
    "tools": ["query_order"]
  }
}
```

需要端点凭据时，在对应对象增加 `"credentialOrigin": "https://mcp.example.test"` 和 `"headersFromEnv": {"Authorization": "MCP_SERVICE_AUTH_VALUE"}`。若批准整个带鉴权的服务，则在同一对象中写 `"tools": "*"`。不同服务可引用各自专设的凭据变量。配置中只保存引用；端点实际的地址、路径和工具定义仍由 MCP 注册记录提供。

真实联调直接启动填写的 Data ID 对应的 Agent。按这份配置选用已获准的只读工具验证业务入口，再按模型范围经现有运行入口提问。模型名单为空时验证该服务对模型不可见。业务对象等必填参数取自本次可用的测试样例，随请求传入。

## 关键流程

1. **启动发现。** 已设置 Data ID 时，先请求 `GET {NACOS_BASE_URL}/v3/client/cs/config`，按 `namespaceId + groupName + dataId`（`groupName` 取自 `NACOS_CONFIG_GROUP`，未设置或为空时使用 `DEFAULT_GROUP`） 读取并解析配置内容；未设置 Data ID 的应用跳过此步。配置未发布、无权读取或内容整体无效时禁用远程能力，本地能力继续工作。注册中心查询还须以当前 Agent 身份通过服务级访问检查。逐项读取配置中选定的服务，显式携带 `namespaceId`、`mcpName` 和 `version` 请求 `GET {NACOS_BASE_URL}/v3/client/ai/mcp`。检查 HTTP 状态、业务 `code`、返回的服务名、命名空间及版本；离线或禁用的定义不参与装配。读取 `toolSpec.tools` 和对应用暴露的远程端点，用登记的协议、地址、端口、路径建立连接。优先使用暴露的 frontend endpoint；直连发布使用其明确登记且可调用的 backend endpoint。只消费远程 HTTP MCP，端点缺失或传输与客户端不兼容时记录具体原因。命名空间、分组、端口、MCP URL 不从服务名猜测。[Nacos Client API](https://nacos.io/en/docs/latest/manual/user/open-api/) · [3.3.1 端点数据模型](https://github.com/alibaba/nacos/blob/3.3.1/api/src/main/java/com/alibaba/nacos/api/ai/model/mcp/McpEndpointInfo.java)
2. **凭据处理。** 账号模式向同一根地址下的 `/v3/auth/user/login` 提交表单，按返回的 `tokenTtl` 复用并更新 token；查询请求使用 `accessToken` 头。Nacos 凭据只发送到 Nacos。MCP 使用自身绑定的请求头，验证 TLS，禁止向跨源重定向转发凭据。启动和请求日志保留原因分类、服务、版本及运行标识，过滤密钥和带凭据的 URL。[Nacos OpenAPI 鉴权](https://nacos.io/en/docs/latest/manual/user/auth/)
3. **契约核对。** 分别按名称取该 Agent 在配置中批准的工具范围、Nacos 登记且启用的工具、端点实际列出的工具的交集。核对输入 Schema，忽略对象键顺序；对 `required`、`enum` 等无序集合按内容比对。约束不同或无法确认兼容时隔离该工具。远程与本地、不同远程服务的模型工具名称如有冲突，在模型 Toolkit 中保留本地工具，排除有歧义的远程项并记录两方来源。业务入口按服务名和工具原名定位，不同服务的同名工具仍可准确分派，避免 SDK 静默覆盖。
4. **一次请求。** 为健康服务并行列举当前端点工具，核对已绑定的版本定义并构造本轮工具集。并发请求可合并同一服务正在进行的发现；发布完整结果后再供调用方读取，迟到的旧结果不能覆盖新状态。保留已核对的远程工具对象或绑定到同一端点和定义的调用包装。未知名称、未授权名称和已判定失效的调用在分派处终止。不会因新请求或同名工具把在途调用改派到另一版本。沿用当前运行的总超时，再给每项发现设较短超时，避免单个远端耗尽整轮预算。
5. **故障回答。** 首次发现失败时，以绑定中的业务说明或服务名说明受影响的能力。整份配置不可读时，仅说明远程工具配置暂不可用。已有登记定义时可补充获准工具的业务用途。仅把脱敏的能力说明交给模型。远程调用失败时向 Agent 返回带工具名和业务限制的失败结果，让模型能继续使用其他工具。调整现有“工具失败即抛出本地工具错误”的分支，区分远程失败与原有本地错误。普通响应和流式响应都要能完成部分回答。例：工单号已查到、设备状态查询失败时，保留工单号并明确设备当前状态无法核实。
6. **后台恢复与升版。** 对暂时不可达的依赖，每个进程维护一个低频恢复循环（建议初值 30 秒），对同一服务合并重试。启动时若因连接故障未取得配置，恢复时先读本应用 Data ID。已有绑定的依赖重新查询原获准精确版本、重新列举并核对，成功后原子替换可用状态。从服务端返回的授权拒绝、业务错误不重放业务调用。缺少部署绑定等静态配置错误等待更正配置并重新启动。关闭应用时等待后台任务和在用资源释放。绑定配置是应用自定义的装配策略，由配置中心分发。首版按已确认的启动生效语义：配置修改后重新部署或重启；不在运行中切换版本。即时拒绝已经拿到端点的调用由 MCP 服务端或网关执行。

## 测试设计

沿用 `backend/tests/test_runs.py` 的 FastAPI `TestClient` 和模型 HTTP 测试替身。观测实际发出的工具 Schema、MCP 请求、日志、JSON 与 SSE 回答；只有“是否在首次提问前发现”需要在 lifespan 已启动且尚未发请求时检查外部查询。各场景对应[规格验收清单](spec.md#验收清单)。

| 规格验收项 | 测试与判据 |
|---|---|
| 首次发现与本地工具；授权与调用 | 启动时记录 Nacos 查询的服务名、命名空间、固定版本；旧应用不访问注册中心且能查时钟。覆盖专用服务简写、共享服务按工具授权、两个运行身份读取同一服务但获准工具不同、无绑定、配置读取被拒、服务发现被拒和版本不符。令模型尝试调用 B，断言端点未收到该调用。 |
| 业务显式调用与模型自主调用；配置兼容 | 使用同一运行上下文。以两项设备工具的配置示例为基准，先在无模型调用时执行状态查询，再让测试模型尝试查询状态和报警。检查收到的 Schema、实际 MCP 调用及来源记录，验证只有业务调用能查询状态。覆盖省略、空数组、整版简写、非法子集、两入口参数错误，以及业务查询失败时报告流程获得明确的失败结果。 |
| 已登记工具恢复；端点与登记不符 | 可控 MCP 依次返回 A/B、A/B/C；分别以登记含 C 和不含 C 运行。下一次成功刷新能恢复登记的 C，端点多出的 C 或契约漂移的 B 被排除，A 正常。并发提问核对各自的调用目标。 |
| 固定版本升级 | 同时提供两个按版本可区分的端点，在原进程发布新版后继续命中旧端点。保持应用镜像和 Data ID 相同，只编辑对应 Nacos 配置中的版本并增加另一个服务，重启后验证新版本和新增服务可用。另一 Agent 的配置独立生效。 |
| 接入失败与部分回答；执行中故障 | 覆盖启动不可达、列表超时、远程 MCP 业务失败和连接中断。检查传给模型的失败信息和成功工具结果，分别经 JSON/SSE 检查部分回答与无关提问。脚本模型验证错误信息传递；真实提问另核对模型确实按业务事实回答。 |
| 后台恢复 | 用可控重试间隔恢复同版端点，验证没有用户请求时也能开始恢复。随后请求调用成功，故障期间请求不等待重连，退出 lifespan 后停止恢复。 |
| 真实 Nacos/MCP 联调（必验） | 使用已配置的真实服务。核对版本、登记工具、端点实际工具和 Agent 可见工具。用业务调用入口执行已批准的查询，再经 `POST /api/runs` 核对模型只可调用实际向其开放的工具；按实际绑定分别记录可验证的场景，核对实际调用、返回数据与最终回答，记录脱敏结果及运行 ID。对只批准部分工具的服务，从登记定义中找出未授权项，核实模型看不到它。如果当前绑定只包含整服务授权，仍可验证真实调用；真实环境的工具隔离场景保持待验。 |

默认后端回归继续在 `backend/` 执行 `uv run --locked python -m unittest discover -s tests`。真实联调单独显式运行，使用现有可复用环境。尚未取得真实结果时，规格的联调项保持未勾选。

## 待确认问题

- **现场资料待填。** 填写运行所需的 Nacos 地址、命名空间、鉴权和 Data ID；端点需要凭据时再填写对应的本地凭据。联调直接使用该配置选定的服务和工具。
- **现场差异按需记录。** 若实际环境偏离 3.3.1 基线，或使用企业 OIDC、网关签名、私有 CA、双向 TLS、自定义 SSE 路径，请提供实际版本、鉴权方式及接入说明。私钥、密码和令牌通过本地配置提供。实现时据此核对适配，保持证书验证启用。

## 修订记录

| 日期 | 改动 | 原因 |
|---|---|---|
| 2026-12-08 | 初稿，给出工具装配、固定版本核对、故障恢复与真实联调配置 | 将已确认规格展开为可实施、可验收的设计 |
| 2026-12-08 | 调整专用与共享 MCP 的环境绑定，改由 Nacos 配置中心分发，区分注册发现和端点执行授权 | 避免每次部署在环境变量中抄写服务与工具清单 |
| 2026-12-08 | 将每个 Agent 的服务名、版本和工具范围统一到该环境的一份 Nacos 配置 | 使新增服务和升级版本都只改一处 |
| 2026-12-08 | 加入业务显式调用入口和可选的 `modelTools`，补充配置示例及双入口验收 | 支持业务流程的必需步骤，并可单独收窄模型自主调用的范围 |
| 2026-12-08 | 工具发现限时 5 秒，单次远程执行限时 20 秒，整轮请求限时 90 秒 | 真实搜索曾触及发现预算，为查询留出执行时间并保留故障回答时间 |
