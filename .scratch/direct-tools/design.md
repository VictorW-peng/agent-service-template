# 静态 MCP 与 HTTP／SDK 直连设计

规格：[spec.md](spec.md)　·　MVP 任务 02　·　M07-04、M12-03

**静态 MCP 与 Nacos 共用现有工具目录。业务代码与模型可调用同一个直连函数。** 模板按发起方核对授权和结果可见范围，沿用现有运行、工具事件和历史读取流程。

## 模块与接口

### 已确认范围与现状差异

对照[规格的实现决策](spec.md#implementation-decisions)、[术语表](../../docs/GLOSSARY.md)和下列决策，已确认的行为均已纳入规格。没有需要改变方向的分歧。实现需处理以下差异。

| 依据 | 当前差异 | 设计处理 |
| --- | --- | --- |
| [ADR 0002](../../docs/adr/0002-mcp-service-version-binding.md)、[ADR 0003](../../docs/adr/0003-nacos-sdk-subscriptions.md)、[ADR 0010](../../docs/adr/0010-mcp-service-sources.md) | 旧约定把 Nacos 作为唯一来源。目录按 Nacos 全量名单删除服务，只有启用 Nacos 才启动后台恢复 | ADR 0010 已修订唯一来源约定。按服务区分来源，限制全量更新的作用范围，任一来源启用即可恢复 |
| 规格「静态 MCP 绑定」 | 现有核验依赖注册中心提供的输入定义，断线时会清空当前端点 | 静态服务单独保留固定地址和本进程首次核验的定义，复用原有的端点列举及发送前核验 |
| [ADR 0005](../../docs/adr/0005-business-agent-execution.md)、[ADR 0011](../../docs/adr/0011-direct-service-calls.md) | 普通本地函数由 SDK 直接调用。同步调用可能阻塞，返回值和异常原文可能先进入 SDK 消息 | 只对声明了 `@direct_tool` 的函数共用执行逻辑。在产生工具消息前完成筛选和错误转换 |
| 规格「失败、记录与公开结果」 | 业务摘要把来源写死为 `mcp`，MCP 超时与一般失败使用同一提示 | 摘要取实际来源，明确反馈超时，保留已发出但无确认的 `unknown` 审计状态 |

### 目标位置和依赖方向

以下后端路径相对 `backend/app/`。新增两个模块，其余改动放回已有职责所在处。

| 位置 | 职责及接口 |
| --- | --- |
| `bootstrap.py`、`framework/config/paths.py` | 在应用生命周期中按项目根目录解析可选配置路径，装配工具目录和直连客户端。保留现有 `create_app`、数据库和测试工厂入口 |
| **新增** `framework/tools/static_mcp.py` | `load_static(path)` 读取并校验文件，返回按服务名索引的 `(Binding, Endpoint)`。只读文件和环境，不连接端点 |
| `framework/tools/nacos.py`、`catalog.py` | 前者保留 SDK 监听、精确版本订阅和解析。把已有的名单、URL、凭据校验提成同包可调用函数。后者接收静态条目，统一管理发现、冲突、恢复与关闭 |
| `framework/tools/policy.py`、`mcp_transport.py`、`runtime.py`、`audit.py` | 复用 `match`、`authorized`、`MCPTransport`、`RunTools`、`Invocation` 和 `publish_summary`。保留单一的 MCP 发送路径 |
| `framework/extensions.py`、`extensions.py` | 前者定义装饰器、直连调用错误和 `Run.call_direct`，像 `_call_mcp` 一样接收执行回调。后者从 `app.extensions` 对业务包导出 |
| **新增** `framework/agentscope/direct.py` | 集中生成直连函数的业务参数定义，绑定客户端，处理两种发起方共用的校验、执行、错误和公开结果 |
| `framework/agentscope/service.py`、`agent.py`、`tools.py` | `AgentService` 关联本次 `Attempt`，`RunToolBinding` 把运行能力交给 `RunToolkit`，按已批准的函数引用分派。工具消息仍走现有 `events.py` 和 `storage.py` |

保持[业务代码归属](../../docs/adr/0004-business-code-ownership.md)和 `test_imports.py` 的依赖矩阵。业务包只经 `app.extensions` 使用模板能力。装配由 `bootstrap` 完成，`framework/agentscope` 可同时使用 `extensions` 和 `tools`。两者不互相导入，`tools` 不导入 AgentScope。运行协调、数据库和前端不感知直连函数。示例留在 `examples/`，默认助手和框架测试不导入示例包。

### 直连函数接口

| 接口 | 调用约定 |
| --- | --- |
| `direct_tool(*, http=None, timeout=20, public_result=None)` | 装饰器在原 Python 函数上附加只读声明，返回原函数，保留名称、注解和文档。超时以秒计，须为有限正数。默认值与现有 MCP 单次默认值一致，彼此独立 |
| `Run.call_direct(self, fn, /, *, summarize=None, **arguments)` | 异步方法。业务代码传入已声明的函数引用，取得完整结果。无需在模型名单中注册。`summarize` 是可选的公开摘要回调，不能用模型给出的名称查找函数 |
| `BusinessApp.local_tools` | 沿用函数元组，显式注册才允许模型选择。注册直连函数时要求提供可调用的 `public_result`，缺失时在现有启动校验中指出函数名。普通函数不受此要求影响 |
| `DirectCallError` | 业务代码可按 `kind` 区分 `denied`、`invalid_arguments`、`timeout` 和 `failed`。只携带安全说明。必需步骤可沿用 `BusinessFailure`，可选步骤由业务代码决定如何继续 |

以下示例展示同一函数的两个入口。只有业务代码需要查询时，省去注册和 `public_result` 即可。

```python
import os
import httpx
from app.extensions import direct_tool

def samples_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=os.environ["SAMPLES_BASE_URL"],
        headers={"Authorization": os.environ["SAMPLES_AUTH"]},
    )

@direct_tool(http=samples_http, timeout=8, public_result=lambda r: {"status": r["status"]})
async def query_sample(client: httpx.AsyncClient, /, sample_id: str) -> dict:
    """查询样品状态。"""
    response = await client.get("/samples", params={"id": sample_id})
    response.raise_for_status()
    return response.json()
```

业务钩子内调用 `await run.call_direct(query_sample, sample_id="S001")`。模型入口在已有应用声明中加入 `local_tools=(query_sample,)`，此时模型参数只有 `sample_id`。SDK 函数省去 `http` 和客户端首参，直接使用业务团队已有的同步或异步 SDK。

### 客户端如何交给函数

比较三个接口的接缝和维护成本。

| 接法 | 调用方收益 | 维护与验证成本 |
| --- | --- | --- |
| 从当前上下文取客户端 | 函数只写业务参数 | 要管理隐式上下文在子任务、取消和保存后钩子中的生效与失效 |
| 给关键字参数加隐藏类型注解 | 显式按名称接收客户端 | 业务方需理解特殊注解，且仍须独立拒绝伪造的同名输入 |
| **模板预绑定首参** | 原函数可直接传测试客户端，业务参数沿用 SDK 提取规则 | HTTP 函数约定首个参数专供位置传入，绑定和验证集中在直连模块 |

选第三种。HTTP 函数用标准库 `functools.partial` 预绑定首参。用 `partial(fn, None)` 生成参数定义和校验签名，执行时才用 `partial(fn, client)`。占位函数绝不执行。这样 `local_tools` 仍接收原函数，无需改写签名。HTTP 传输接缝直接使用原生客户端工厂，生产和测试分别使用实际传输及 `httpx.MockTransport`。

## 数据结构

### 静态配置

新增可选环境变量 `AGENT_STATIC_MCP_FILE`。未设置或留空时不读文件。绝对路径直接使用，相对路径按项目根目录解析，避免受启动工作目录影响。与 `NACOS_MCP_POLICY_DATA_ID` 独立。部署方在启用静态绑定时将文件只读挂载到容器，并将变量指向容器内路径。保留默认 Compose 启动方式。

```json
{
  "samples": {
    "url": "https://samples.example.test/mcp",
    "transport": "streamable_http",
    "tools": ["sample_status", "read_internal"],
    "modelTools": ["sample_status"],
    "headersFromEnv": {"Authorization": "MCP_SAMPLES_AUTH"},
    "credentialOrigin": "https://samples.example.test"
  }
}
```

- UTF-8 JSON 顶层为服务名到绑定的对象。拒绝重复键、空服务名和未知字段。必填 `url`、`transport`、`tools`。地址复用现有 HTTP(S) 校验，传输只取已有的 `streamable_http` 或 `sse`。不接收版本、登记定义或明文凭据。
- 两个名单只接受非空工具名组成的数组，不接受 `*`。空 `tools` 表示无授权。静态 `modelTools` 缺省归一为显式空集，必须是 `tools` 子集。保留 Nacos 的 `None` 继承语义。例中业务可调用两个工具，模型只可选 `sample_status`。
- 无认证时同时省略最后两个字段。需要认证时成对提供，复用 `MCP_*` 环境引用及协议、主机、端口核对。先校验整份文件和凭据，再开始发现。错误只指出服务、字段和原因，避免输出原文、请求头或密钥。

### 进程内状态

| 现有类型 | 变化与不变量 |
| --- | --- |
| `Binding`、`Endpoint` | 静态绑定用 `version=None`，审计显示 `-`，不伪造登记版本。Nacos 仍要求精确版本。静态端点起初的 `schemas` 为空 |
| `Catalog` | 继续用按服务名索引的 `services`。额外保留启动时的静态服务名集合，按其与 Nacos 声明的交集识别冲突。冲突条目从可调用目录移除，静态名称仍保留至重启 |
| `Service` | 新增可选 `static_endpoint`，保存固定目标和已核验的输入定义快照。`endpoint`、`targets` 仍只表示当前可用状态。`offline` 不能清掉固定目标和已核验定义。沿用 `epoch`、`pending` 和重试状态 |
| `Run`、`Attempt` | 每次尝试绑定一个直连执行入口，显式传入运行状态检查、事件发送和应用级客户端获取函数。运行只保存引用，不拥有 HTTP 客户端 |
| `Invocation` | 继续用 `invocation_id` 关联一次调用。`initiator` 为 `business` 或 `model`，`source` 为 `mcp` 或 `local`。静态和 Nacos 都属于 MCP，直连函数属于本地 |

没有数据库迁移、事件格式变更或新增对外 HTTP 接口。存量运行按现有规则读取，不需要补写记录。

## 关键流程

### 1. 启动、变更与服务冲突

1. 在 FastAPI 生命周期中加载静态文件，将校验结果作为 `open_catalog` 的可选关键字参数 `static_bindings` 传入，省略时按空映射处理。业务模块导入和独立数据库迁移不创建客户端。未配置任何 MCP 来源时，默认助手无需访问注册中心或 MCP 端点。
2. 静态条目交给现有 `refresh`，有 Data ID 时才启动 Nacos 读取和订阅。两者并行，沿用有界的首轮发现等待。只要任一来源启用就启动现有的一个 `recover` 任务。无 Nacos 时跳过配置重读、服务订阅和注册核对。
3. `read_policy` 只将排除冲突后的 Nacos 名单与目录中的 Nacos 条目比较。`apply_bindings` 的全量删除、换版和 `apply_bindings({})` 只影响 Nacos 条目。`policy_failed` 和 `resync` 只描述 Nacos 状态。静态条目核验通过即可发布，不等待注册订阅。首次未读到 Nacos 时，静态工具照常可用，此时无法识别尚未读到的冲突。
4. `NacosRegistry.read_bindings` 在过滤无效条目前保留本次配置声明的服务名。`Catalog` 仅对当前修订处理这些名字，先检查同名再决定是否跳过重复发布。冲突项立即从目录移除、清空目标并递增 `epoch`，沿用 `retire` 清理遗留任务。Nacos 不装配启动时已由静态配置占用的名字。断连、删除绑定或撤权都不能让静态项重新出现。修正重复声明后重启，按新配置重新核对。
5. 不同服务的工具重名走 `model_targets`。本地优先，多个模型获准的远端同名工具全部从模型名单隐藏。业务代码仍按服务名和原名调用。模型名单、`GET /api/app` 和不可用提示均不得列出仅业务代码获准的工具。

### 2. 静态发现和发送前复核

| 阶段 | 处理 |
| --- | --- |
| 取得候选端点 | 在 `Catalog.discover` 的候选选择处区分来源。静态只取固定端点，Nacos 沿用订阅和解析。共用发现时限、分页列举、凭据来源检查和后续匹配 |
| 首次核验 | 只取 `tools` 内、名称唯一的工具。对尚无基准的工具，用本次列出的输入定义构造候选 `Endpoint.schemas`，交给 `policy.match` 和 `checked_validator`。只把通过的定义复制进固定端点快照，其他工具独立可用 |
| 后续刷新 | 已有基准只用 `contracts_match` 比对，禁止用新列表覆盖基准。工具缺失、重名或定义不符时移出当前目标。恢复原定义后可重新核验，新定义必须重启才可接受。提交发现结果前检查目录仍持有同一 `Service` 且 `epoch` 未变 |
| 下线与恢复 | 短暂列举失败沿用已有退避和复核规则。静态重试走 `refresh`，不调用 `recheck` 查询 Nacos。恢复只列举和核验，不重做工具调用 |

`Catalog.for_run` 继续产生一次运行的 `RunTools`。两类 MCP 调用都走 `RunTools._call`，先核对目标、发起方和原始参数。只有 Nacos 目标需要 `verify_policy` 和 `recheck`。两类目标在 `MCPTransport.call` 的同一会话重新列举工具，发送前通过 `before_send` 对照当前目录再次确认权限。模型已经选择工具也不能绕过撤权或冲突停用。

若发送前才发现定义不符，传输模块用可识别的 `ToolCallError` 子类报告，避免解析错误文案。静态调用只移除仍对应旧目标的该项工具，保留核验基准，阻止较早的发现结果写回。沿用现有单次发送方式和 `MCP_CALL_TIMEOUT_SECONDS`，超时提示保留“无法核实结果”并明确指出调用超时。

### 3. 两种发起方共用直连执行

1. **声明和装配。** 装饰器只记录 `http`、`timeout` 和 `public_result`。模型可选的函数在 `validate_local_tools` 检查，业务专用函数首次传给 `run.call_direct` 时做同样的声明检查，免去第二份注册表。带 `http` 的函数须为异步函数并接收客户端首参，其余参数可按关键字传入。拒绝把 `summarize` 当作直连函数的业务参数。
2. **关联运行。** 在 `AgentService.execute` 创建 `Attempt` 时绑定直连执行入口，与 `_call_mcp` 一同传给 `Run`。模型侧从 `RunToolBinding(attempt)` 将同一入口交给 `RunToolkit`。显式使用本次 `check_active`、`run_id`、`emit` 和调用记录，覆盖中间件与 `after_saved`。仅列出公开工具时不需要活动运行，也不创建 HTTP 客户端。
3. **授权。** 业务路径要求代码传入带声明的函数对象，允许未注册给模型的函数。模型路径只从 `RunToolkit._approved` 取显式注册的工具，核对名称、原函数和公开规则。禁止把模型提供的名称转交给 `run.call_direct`，也不允许中间件扩大原有名单。
4. **参数。** 用 AgentScope `FunctionTool` 从业务参数生成输入定义。直连入口在 `RunToolkit.call_tool` 的普通本地函数分支之前分流，保留原始 JSON。与业务传入的关键字参数共用 `signature.bind`、已声明字段检查及 `policy.checked_validator`。拒绝多余字段、错误类型和无效 JSON，不能让 SDK 修复后的值覆盖原始输入。客户端只能由模板绑定。普通本地函数继续走原分支。
5. **调用。** 执行前检查运行仍有效。异步函数直接等待，同步 SDK 交给 `asyncio.to_thread`。用 `asyncio.timeout` 限制单次等待，整轮截止时间及停止操作仍由运行协调控制。取消继续传播，清理时不发布迟到结果。同步函数已经进入线程时，取消等待无法终止其在途操作。
6. **返回。** 业务路径返回完整值。模型路径将绑定本次运行的异步执行函数交给 `FunctionTool`，显式传入业务名称、描述、输入定义和现有本地工具权限。该执行函数只返回筛选后的 `ToolChunk`，再沿用 `ToolResponse.append_chunk` 生成工具消息。每次调用只执行一次业务函数，绝不把原始结果交给 SDK 自动转成文本。

### 4. HTTP 客户端生命周期

`http` 是业务代码指定的同步无参工厂，返回配置好固定 `base_url` 和认证的原生 `httpx.AsyncClient`。一个服务复用同一个工厂引用，不同凭据使用不同工厂。工厂在首次合法调用时才执行，仅读取服务端配置、构造客户端，不发请求。

应用在 `lifespan` 内用 `AsyncExitStack` 管理按工厂引用索引的客户端。取得客户端、注册 `aclose`、安装请求钩子和存入映射之间不挂起，避免并发首次使用时重复创建。运行关闭后再关闭客户端，正常退出和启动异常均释放已创建的资源。勿放入每轮关闭的 `Attempt.clients`。

复用已有的来源比较逻辑，在 HTTPX 原生请求钩子里按创建时固定的协议、主机和有效端口核对每次实际请求，包括绝对 URL 和重定向。来源不符时在发送前拒绝。客户端由业务函数借用，不修改共享认证、不自行关闭。连接复用、请求方法、数据格式、认证和响应解析沿用原生能力。MCP 会话继续使用现有传输模块，二者不共用带凭据的实例。

### 5. 错误、调用记录和结果

复用 `Invocation`。业务调用创建一次记录。模型调用按 `reply_id` 和 `tool_call_id` 取 `active_model_call`，沿用事件已分配的标识。利用 `Invocation.audit` 的终态去重，避免工具执行和 `TOOL_RESULT_END` 分别记一次结束。保留 SDK 的工具状态和现有对外字段。

| 情形 | 调用方看到的结果 | 审计与调用次数 |
| --- | --- | --- |
| 未授权、参数无效 | 分别提示拒绝或参数无效，业务直连能读到对应的错误类别 | `denied` 或 `invalid_arguments`，下游零次执行 |
| 已确认的下游错误、公开结果转换失败 | 安全失败说明，不含原始响应或异常 | `failed`，不重新执行 |
| 超时、断连或停止 | 超时与普通失败分开提示，停止沿用原有终态 | 尚未发送时不记为已执行。已发出而无确认记 `unknown`，不自动重放 |
| 成功 | 依发起方按下表返回 | `success`，回放不再调用 |

MCP 以 `before_send` 为发送分界。直连函数封装的第三方 SDK 可能看不到网络发送时点，进入业务函数后若超时或取消且没有明确回执，保守记录为 `unknown`。这不代表下游已经完成操作。调用前拒绝和已确认失败分别按上表处理。

AgentScope 2.0.12 可能在进入 `RunToolkit.call_tool` 前拒绝输入，并把校验错误写入消息。对直连和静态 MCP 工具，在现有 `TemplateAgent` 适配处通过 `_handle_error_tool_call` 将这类拒绝映射到安全提示并复用原调用记录，再委托父类生成事件。只处理这两类工具的预检错误，保留普通函数、已有 Nacos 工具和未知工具原有行为，不修改 SDK 源码。

| 发起方 | 输出处理 |
| --- | --- |
| 业务代码 | 不调用 `public_result`。默认仅记脱敏日志。显式提供 `summarize` 时复用 `publish_summary`，把固定的 `source="mcp"` 改为 `invocation.source`。摘要无效或回调报错时省略展示，保留完整业务结果 |
| 模型 | 只对成功的直连结果执行一次 `public_result`。复用摘要的非空文本或字典检查和 JSON 复制逻辑。无效或抛错时仅返回安全错误。字典用同一份公开副本生成文本和 `structured_content`，避免原始值进入 SDK 上下文、事件或存储 |

模型结果必须在生成第一条工具输出前筛选。`Attempt._receive` 会立即转发工具增量，`SessionStorage.read_replies` 和 `runtime.content.project` 还会从已保存消息恢复结果。只在网页或 SSE 层删除字段无法保护后续追问和历史回放。

### 实施与回退顺序

1. 先补静态文件和目录接入，复用两种传输及现有 Nacos 回归。再接入直连声明、原生客户端和两种发起方。两部分只共用已有的运行与调用记录，不引入统一连接器。
2. 在 `.env.example` 和部署说明记录可选文件路径及只读挂载方式。在 `examples/direct-tools/` 提供一份静态示例与可复制的 HTTP、SDK 函数，按[业务开发指南](../../docs/business-agent.md#接入工具)说明注册与调用。保持原 Nacos 部署、默认应用及镜像依赖不变。
3. 现有应用无需迁移。回退时先撤下新增的直连函数引用和注册，取消静态文件配置及挂载，再恢复原版。不得因撤下某个来源自动把服务转交给另一来源。

## 测试设计

### 离线验收入口

沿用[规格「验收入口」](spec.md#验收入口)。在 `backend/tests/` 复用 `support.runs.with_model`、`wait_run`、`replay` 及现有隔离数据库。仅在测试进程内覆盖同名环境变量，使用测试专属静态文件和凭据标记。主流程走实际应用启动、工具装配、运行和存储。只在外部接缝替换依赖。

- 模型用现有可控响应，捕获模型请求的工具定义、参数和后续消息。Nacos 用 `support.mcp.Registry`，控制名单、断连、撤权时序。至少一条静态启动用例走默认 `open_catalog`，避免测试工厂跳过真实文件加载。
- MCP 沿用 `test_mcp_acceptance` 的可控会话和 `test_mcp_transport` 的两种本机传输。HTTP 工厂使用 `httpx.MockTransport`，SDK 用同步和异步替身。通过事件控制调用停顿和恢复，记录下游收到的目标、参数和次数。
- 用 `GET /api/app` 和模型实际收到的工具名单交叉核对。经 `POST /api/runs` 发起运行，对照 `GET /api/runs/{rid}`、`GET /api/sessions/{sid}`、会话事件实时订阅及按游标补读。断言可观察的授权、结果与次数，不绑定私有函数调用顺序。

### 行为覆盖

验收编号按[规格清单](spec.md#验收清单)顺序，故事编号指[用户故事](spec.md#user-stories)。各行同时给出设计落点与验证判据。

| 验收 | 故事 | 设计落点 | 离线验证与通过条件 |
| --- | --- | --- | --- |
| 01 无 Nacos 接入 | 1、2、9 | 静态配置、流程 1 | 无 Data ID 时从示例加载固定地址，两种传输均能调用。编辑文件不改变当前名单，重启后生效。两种来源均关闭时默认助手与本地工具可用 |
| 02 配置与凭据 | 2、7 | 静态配置、流程 1 | 不可读文件、错误字段、通配符、越权名单、缺失凭据和来源不符均在发现前报错。核对目标零请求，启动输出无密钥 |
| 03 两层授权 | 4、5 | 流程 1、2 | 覆盖缺省、空集和子集。业务专用工具可按服务名调用，模型不可见且伪造请求零执行。端点增加名单外工具不扩大权限 |
| 04 契约与恢复 | 6、8 | 流程 2 | 控制首次离线、恢复、分页重名、不可校验定义以及选择后发送前变更。检查旧请求未发出，其他工具可用，重启才能接受新定义 |
| 05 来源并存 | 3、8 | 流程 1 | 不同来源各调用成功。Nacos 初始离线时静态可用，重连出现同名后双方都停用。再断连、撤权或旧发现请求迟到均不能绕过冲突 |
| 06 Nacos 兼容 | 3、4、5 | 流程 1、2 | 回归精确版本、授权继承、同名工具和热更新。复现发送前撤权与发送后撤权，分别验证零执行和允许完成，静态名单不被刷新删除 |
| 07 两种发起方 | 10、11 | 直连函数接口、流程 3 | 同一函数先由代码调用，再注册给模型。无公开回调时拒绝注册。模型只见业务参数，伪造客户端、额外键、可被 SDK 修复的错类型均不能到达下游 |
| 08 HTTP 与 SDK 示例 | 9、11、12 | 客户端首参、流程 3、4 | 用同一业务输入核对 HTTP 请求和两类 SDK 的结果。绝对地址或重定向改目标时不发送凭据。并发使用不同服务时认证不串用，退出后客户端已关闭 |
| 09 调用失败与超时 | 8、12、15 | 流程 2 至 5 | 对 MCP、HTTP 和 SDK 分别模拟拒绝、非法参数、失败和超时。让同步 SDK 停在执行中，其他请求及停止操作仍可处理。区分发送前后，延迟完成无二次发布或重放 |
| 10 结果可见性 | 13、14、15 | 流程 3、5 | 在原值和异常中放入私有标记，依次验证默认隐藏、公开摘要、模型筛选、筛选失败。对照下一次模型输入、实时事件、终稿、历史和补读，均无越权字段 |
| 11 调用记录 | 16 | 进程内状态、流程 5 | 用 `run_id`、`invocation_id` 关联调用和审计，同一次调用只有一条开始和一条结束记录。检查来源、发起方、状态与下游次数一致，日志不含敏感值 |

### 内部约束与执行检查

- 导入与升级。沿用 `framework/test_imports.py` 检查依赖方向。核对没有修改业务目录、数据库表、前端、依赖清单或锁文件。按示例说明把业务示例放入隔离测试应用，避免让框架测试反向依赖 `examples`。
- 目录与并发。在 `test_catalog` 现有异步接缝控制迟到的刷新和 Nacos 重读。验证旧任务不能写回，静态恢复不发注册查询，关闭后无遗留发现任务。用 `test_mcp_transport` 核对实际发送前的契约校验。
- SDK 适配。沿用 `test_tool_boundary`、`test_extensions` 和 `test_timeouts`。检查首参绑定后签名、文档、必填项和默认值，覆盖 SDK 预检拒绝及业务 `after_saved` 路径。确认客户端按应用而非按运行释放，普通函数仍走原调用方式。
- 实施后在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`。将实际版本、命令、结果和跳过原因逐项记回规格及实施工单。仅做后端离线验收，不要求真实 Nacos、模型或厂商系统，不新增调试接口。

## 待确认问题

没有影响实施方向的未决项。配置变量名、冲突消除后重启、客户端首参绑定和直连默认 20 秒是本设计选定的实现细节。评审重点为两个来源的授权隔离、客户端生命周期和筛选时机。

评审人待填，评审结论待填，实施工时待填。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-18 | 初稿，确定静态绑定、直连函数接口和离线验收映射 | 复用现有工具、HTTP 和运行机制，让业务应用按需接入专用服务 |
