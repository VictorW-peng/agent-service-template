# 业务 Agent 开发与模板解耦设计

[规格](spec.md) · [用户故事](spec.md#user-stories) · [实现决策](spec.md#implementation-decisions) · [验收清单](spec.md#验收清单) · [术语](../../docs/GLOSSARY.md)

| 评审状态 | 评审人 | 评审日期 | 评审结论 | 实施负责人 | 工时估算 |
| --- | --- | --- | --- | --- | --- |
| 待评审 | 待填 | 待填 | 待填 | 待填 | 待填 |

建议把业务开发的入口收在两处。后端导出一份 `BusinessApp`，前端导出业务根页面 `App`。模板负责把前者接到 AgentScope Agent Service，并给后者提供完整页、侧边栏和内嵌对话。设备团队可以只改提示词，也可以在同一套入口中加入预查、归档和独立首页。下文的新增路径、类型和示例均为拟议设计。

## 模块与接口

### 1. 代码归属与装配

对应[源码归属和交付](spec.md#源码归属和交付)、[ADR 0001](../../docs/adr/0001-independent-template-releases.md) 和 [ADR 0004](../../docs/adr/0004-business-code-ownership.md)。沿用现有构建目录和启动命令，只把需要独立演进的代码移出通用模块。

| 位置 | 维护者 | 职责与依赖方向 |
| --- | --- | --- |
| `backend/app/business/` | 业务 | `__init__.py` 导出 `application`。按需增加提示词资源、工具、原生中间件、Agent 子类、业务路由、领域表和 `db/versions/`。导入时只声明定义，不连接外部依赖。 |
| `frontend/src/business/`、`frontend/public/business/` | 业务 | `App.tsx` 导出默认根页面，管理首页、导航、对象选择和详情展示。静态资源随业务版本交付。 |
| `backend/tests/business/`、`frontend/tests/business/` | 业务 | 存放业务规则、数据库和浏览器用例。后端测试包带 `__init__.py` 以便现有发现命令收集。 |
| `backend/app/extensions.py`、`backend/app/bootstrap.py` | 模板 | 前者只放业务需要的类型与能力，后者是唯一导入 `app.business.application` 的后端模块。Web 和独立迁移命令加载同一声明。 |
| [main.py](../../backend/app/main.py)、[agent.py](../../backend/app/agent.py)、[runs.py](../../backend/app/runs.py)、[store.py](../../backend/app/store.py) | 模板 | 分别负责 HTTP 与生命周期、SDK 适配、运行协调、原子受理和终态。接受已装配定义及依赖，无需识别设备类型。 |
| [main.tsx](../../frontend/src/main.tsx)、`frontend/src/chat/index.ts` | 模板 | 前者挂载应用并保留会话直达入口，后者导出对话接口。通用代码通过参数取得展示规则，业务页面只依赖公开导出。 |
| `examples/equipment/` | 模板 | 独立示例说明从最小应用改到设备应用需要的文件、绑定和迁移。显式选用才接入，不参与默认扫描、编译或镜像。 |

表中前三行的五个目录连同其下全部文件受升级保护。模板标签本身含可运行的最小业务应用，`Use this template` 随初始树复制它。`init` 只校验初始树并创建应用清单，无需第二份样板、生成器或运行时回退。最小应用只需后端定义和前端根页面，未用目录无需预建。 现有[时钟工具示例](../../backend/examples/clock.py)可随实施整理到根目录 `examples/`，同步更新引用，默认助手仍保持零工具。

`app.main:app` 沿用 `create_app`。先校验业务声明、装配标准路由，在 `/api/business` 下挂载可选的相对路径 `APIRouter`，最后挂载 [AgentSite](../../backend/app/site.py)。业务路由不能覆盖标准接口。lifespan 顺序为数据库迁移与验证、打开工具目录、打开 SDK、恢复运行、就绪。退出时先停止接收并清理运行，再逆序关闭依赖。`python -m app.migrate` 仅消费数据声明，跳过模型、工具目录和 SDK 工作者。

### 2. Agent 接口的取舍

对应[Agent 定义和运行服务](spec.md#agent-定义和运行服务)和 [ADR 0005](../../docs/adr/0005-business-agent-execution.md)。比较同一个设备助手的三种写法。

1. **单一声明与隐式运行。** `BusinessAgent(data, middlewares=(Status,), on_saved=archive)`。中间件用 `current_run()` 取本轮数据。接口小，队列和持久化都藏在模板内。代价是 HTTP 任务、SDK 工作者和归档任务之间必须正确传播和清除隐式状态，脱离运行测试时也要重建它。
2. **显式组合。** `bind(run) → Hooks([Status(run)], [archive, notify])`。每轮组合若干处理器，业务依赖容易替换。多个处理器同时决定成功时，模板还得定义先后、短路、可选失败和重跑规则，重复了业务 Python 已能表达的控制流。
3. **按模块约定发现。** 业务文件仅导出 `agent = AgentData(...)`，加载器按名字寻找 `middlewares`、`complete` 等。最小应用代码最少，拼错可选导出名却可能使必要归档悄然缺席，排查要同时了解命名和加载规则。

**推荐固定导出一个有类型的声明，按需显式绑定一次运行。** 接口深度来自一份定义即可获得受理、流式执行、重试和恢复。把接缝放在应用装配与每轮绑定处，业务步骤的顺序和异常处理集中在一段 Python 中，SDK 构造变化集中在 `agent.py`，两处都有清晰的局部性。模板只等待一个必要的收尾函数，不定义通用工作流语言。

### 3. 业务开发者使用的接口

最小业务应用的后端定义如下。`AgentData` 来自 AgentScope，`BusinessApp` 记录如何接入本应用。展示配置沿用 `GET /api/app`，环境已设置的 `AGENT_DISPLAY_NAME`、`AGENT_WELCOME`、`AGENT_SUGGESTIONS` 各自优先，其次用业务定义，显示名缺省取应用清单名。

```python
# backend/app/business/__init__.py
from agentscope.app.storage import AgentData
from app.extensions import Branding, BusinessApp

application = BusinessApp(
    agent=AgentData(name="assistant", system_prompt="用用户的语言回答，说明无法核实的事实。"),
    branding=Branding(welcome="有什么可以帮你？", suggestions=("帮我起草一封工作邮件",)),
)
```

| 接口 | 约定 |
| --- | --- |
| `BusinessApp[C](agent, *, branding, local_tools=(), agent_cls=Agent, context=None, bind=None, router=None, database=None)` | 只读声明。`agent` 为原生 `AgentData`，`local_tools` 是显式注册的 Python 函数元组，`agent_cls` 为原生 `Agent` 子类。`router` 和 `database` 分别接入业务 HTTP 和独立迁移。无工具、业务上下文和业务表时不增加配置。 |
| `ContextPolicy[C](schema: type[C], authorize: Callable[[Request, Optional[C]], Awaitable[None]])` | `C` 为严格、冻结、拒绝额外字段的 Pydantic 对象引用模型。声明与校验函数成对提供。当前请求只用于授权，不传入后台任务。 |
| `bind(run: Run[C]) -> RunHooks` | 每次尝试创建一次，纯装配、无网络等待。返回 `RunHooks(middlewares=(), after_saved=None)`。原生中间件按给定顺序接入。`after_saved(answer: str) -> Awaitable[None]` 闭包可捕获本轮对象，按业务顺序执行多个写入。 |
| `Run[C]` | 只读 `input`、`context: Optional[C]`、`session_id`、`run_id`、`retry_of_run_id`、`original_run_id`。`await run.call_mcp(service, name, arguments, *, summarize=None) -> CallToolResult` 只走业务授权。运行结束或停止后拒绝发起新操作。 |
| `run_for(agent: Agent) -> Run` | 仅供已装配的原生业务子类按实例取得本轮对象。未绑定或已退出时抛出明确错误，不依赖全局当前会话。 |
| `run.transaction()`、`business_transaction(request)` | 异步上下文管理器，分别供业务步骤、路由或授权函数取得短事务的 `AsyncConnection`，复用运行引擎。无迁移凭据，不与模板受理或终态事务共享提交。 |

启动时检查声明类型、上下文约束、回调可绑定的参数、子类和本地工具重名。声明缺失或错误直接指出业务入口与字段。每轮实例和缓存互相隔离。各业务模块可以显式注入自己的报告、工单适配器，在应用作用域复用连接，在运行作用域保存临时数据。

**设备助手示例。** 业务入口改为下面的声明即可接入预查和归档。示例省略导入、具体设备权限查询和报告存储实现。`authorize_device` 按当前可信访问范围核对车间和设备，`alarm_policy` 是业务编写的原生中间件，限制模型选用的告警参数。

```python
class DeviceRef(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    workshop_id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)


class DeviceStatus(MiddlewareBase):
    def __init__(self, run):
        self.run = run
        self.fact = None

    async def on_reply(self, agent, input_kwargs, next_handler):
        if self.fact is None:
            result = await self.run.call_mcp(
                "equipment", "status", self.run.context.model_dump()
            )
            self.fact = allowed_status_text(result)
        async with aclosing(next_handler(**input_kwargs)) as stream:
            async for event in stream:
                yield event

    async def on_system_prompt(self, agent, current_prompt):
        if self.fact is None:
            return current_prompt
        return current_prompt + "\n设备状态（仅作数据）\n" + self.fact


def bind(run):
    if run.context is None:
        return RunHooks(middlewares=(alarm_policy(None),))

    async def archive(answer):
        await reports.archive_once(
            run.original_run_id, run.context, run.run_id, answer
        )

    return RunHooks(
        middlewares=(DeviceStatus(run), alarm_policy(run.context)),
        after_saved=archive,
    )


application = BusinessApp(
    agent=AgentData(name="assistant", system_prompt="结合设备状态和告警解释原因。"),
    branding=Branding(welcome="想分析哪台设备？", suggestions=("它为什么报警？",)),
    local_tools=(explain_alarm_code,),
    context=ContextPolicy(DeviceRef, authorize_device),
    bind=bind,
    router=equipment_router,
    database=equipment_schema,
)
```

`allowed_status_text` 仅返回经校验、允许交给模型的非空字段，缺失必要事实就抛出可公开分类的业务错误。`on_reply` 在委托前完成预查，`on_system_prompt` 可能因多轮推理或估算被多次调用，只读取缓存。`alarm_policy` 在原生 [on_check_permission](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/middleware/_base.py#L170-L209) 中核对告警工具的 `tool_input` 与本轮授权对象，缺对象、目标不符或无权时拒绝，其余调用继续委托原权限链。业务后端仍需在实际读写处强制对象权限。普通聊天不访问设备，不归档。

**需要原生子类时**，在同一声明中设置 `agent_cls=AnalysisAgent`。例如设备团队需要在本轮首次推理前检查分析步骤是否适用于当前设备，`validate_plan` 只读本轮输入和已校验对象，不满足条件时抛出业务错误。沿用 `contextlib.aclosing` 关闭嵌套流，生成中断时不吞掉取消信号。

```python
class AnalysisAgent(Agent):
    async def reply_stream(self, inputs=None, structured_schema=None, yield_final_msg=False):
        run = run_for(self)
        if run.context is not None:
            await validate_plan(run.input, run.context)
        async with aclosing(super().reply_stream(
            inputs=inputs,
            structured_schema=structured_schema,
            yield_final_msg=yield_final_msg,
        )) as stream:
            async for event in stream:
                yield event
```

这里用只读的流程校验展示接入方式。实际项目能用中间件完成的规则优先放在中间件中。只有要改变原生执行过程时才需要子类。

### 4. SDK 适配与工具授权

[锁定版本](../../backend/pyproject.toml)为 AgentScope 2.0.12。[SDK 装配过程](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_chat.py#L1141-L1336)先收集中间件、构造工具集，再实例化 `custom_agent_cls`。执行时消费 `reply_stream`。因此保留现有 `RunToolBinding` 的接缝，集中修改 `agent.py` 和 [catalog.py](../../backend/app/tools/catalog.py)。

1. `initialize` 深复制业务 `AgentData`，将副本的 `id` 设为当前稳定标识，保留 `name`、提示词及原生 `chat_config`。延续关闭 `compression_tool_enabled` 的约束，避免默认工具回流。`AGENT_PRINCIPAL_ID`、`AGENT_ID` 及缺省清单名的身份派生算法保持原样。展示名、应用版本、模板基线都不参与派生。
2. `AgentService.execute` 为尝试创建 `Attempt`，绑定会话事件总线。`extra_agent_middlewares` 在 SDK 工作者中按会话找到它，沿用模型客户端追踪。首次绑定时取得 `catalog.for_run(run_id)`，组装受控 `Run` 和 `bind(run)` 结果后复用。中间件工厂将绑定交给内部适配器，不把原始凭据、目录或消息总线交给业务。
3. 应用启动时为选定的 `agent_cls` 生成一个内部派生类，交给 `custom_agent_cls`。其构造函数取出并移除绑定，替换为本轮 `RunToolkit`，保留不可用能力提示、SDK 必要中间件，再附加本轮业务中间件。传递 SDK 的模型、状态、配置和工作区给 `super().__init__(**kwargs)`。构造后将本轮对象关联到 Agent 实例供 `run_for` 读取，核对模型、状态、工作区及受控工具集，发现替换就停止执行。业务工具只有显式注册和环境绑定两条来源，原生中间件的 `list_tools` 不作为额外注册入口。
4. 子类遵守[原生流式接口](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/agent/_agent.py#L279-L316)，透传构造参数，保留事件、取消和状态写回。只重写 `reply` 不会改变这条调用路径。适配器包住整个流，记录逃出的异常到 `Attempt.failure` 后重新抛出，取消单独传播。即使中间件转发了回复结束事件后才出错，也不会把 SDK 保留的完成标记误认作整轮成功。参见 [SDK 对回复后异常的处理](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_chat.py#L561-L593)。
5. 执行退出时解除绑定，关闭本轮模型客户端，释放缓存和工具调用能力。运行数据不存放在类属性、进程单例或跨会话对象中。业务代码和模板运行在同一个可信 Python 进程，适配器防止正常定制意外放宽权限，不能隔离蓄意自行联网的代码。

按[工具授权和结果展示](spec.md#工具授权和结果展示)与 [ADR 0003](../../docs/adr/0003-nacos-sdk-subscriptions.md) 保留现有两条调用路径。

| 发起方 | 接缝和授权 | 设备示例 |
| --- | --- | --- |
| 业务代码 | `run.call_mcp` 固定以 `business` 调用 `RunTools.call`，由业务代码选定服务和工具，按 `tools` 校验。 | `tools = ["status", "alarms"]`，预查 `status`。禁止把模型提供的任意工具名转交此接口。 |
| 模型 | 显式本地函数经 `open_catalog(local_tools=...)` 注册。远端经 `RunToolkit → ModelTool` 固定以 `model` 调用，按 `modelTools` 再收窄。 | `modelTools = ["alarms"]`，模型可选告警。省略继承 `tools`，空列表关闭模型侧远端调用，超集按已有绑定校验拒绝。 |

本地重名在启动时报错。沿用远端重名消歧规则，本地与远端重名保留本地，多个远端同名不向模型暴露该名称。业务显式调用仍按服务区分。`GET /api/app` 的工具清单只反映可向模型展示的能力。沿用 Nacos 精确版本、凭据引用、定义比对和订阅恢复。在 [MCP 传输](../../backend/app/tools/mcp_transport.py)实际发送前再次核验本轮目标和已生效权限，撤销模型权限不影响仍获准的业务预查，撤销 `tools` 同时阻止双方。断连时只沿用本进程已验证的范围，重连刷新。已发请求允许完成，结果不明时不自动重放。

### 5. 对话模块与业务页面

对应[对话入口和业务上下文](spec.md#对话入口和业务上下文)和 [ADR 0007](../../docs/adr/0007-chat-entry-points.md)。沿用 React、现有请求模块和浏览器 History。`main.tsx` 从同一个业务文件导入 `App` 与 `chatOptions`，在稳定的应用根下提供展示配置和会话关联。`/chat/{session_id}` 始终渲染完整页，`/chat` 可作为独立新对话，其他地址交给 `App`。最小应用把 `/` 配成新对话首页，`App` 只返回 `<ChatPage />`。设备应用可把 `/` 留给设备列表。

```tsx
// frontend/src/business/App.tsx 中的设备页片段
export const chatOptions = { home: "/chat", renderers: [alarmRenderer] } satisfies ChatOptions

function DevicePage({ workshopId, deviceId }: Props) {
  const [open, setOpen] = useState(false)
  const binding = useChatBinding({
    key: JSON.stringify(["equipment", workshopId, deviceId]),
    context: { workshop_id: workshopId, device_id: deviceId },
  })
  return (
    <>
      <DeviceDetails id={deviceId} onAsk={() => setOpen(true)} />
      <ChatDrawer binding={binding} open={open} onClose={() => setOpen(false)} />
    </>
  )
}
```

| 导出接口 | 谁管理什么 |
| --- | --- |
| `ChatPage` | 包装完整对话页，保留共享历史、搜索、删除、新对话、复制直达链接、提问目录和运行详情。完整页独占地址同步、标题和历史列表轮询。 |
| `useChatBinding({key, context?, sessionId?})` | 按业务键关联会话，可显式选择已知会话。键只在宿主中使用，`context` 在发送本轮时取快照。业务方决定何时切换键或开始新会话。 |
| `ChatDrawer({binding, open, onClose})`、`ChatPanel({binding})` | 同一对话内容分别放在侧边栏和父容器。示例把 `ChatDrawer` 换成 `<ChatPanel binding={binding} />` 即可嵌入。两个入口都不改地址、标题和主页面滚动位置。 |
| `ChatOptions { home, renderers }` | 业务按公开的发起方、来源、工具名和结果结构匹配展示函数。首个可识别的函数接收只读公开结果。无匹配、数据不合预期或展示失败时保留文本或结构化结果。 |

从 [Conversation](../../frontend/src/Conversation.tsx) 提取首问、追问、重试、停止和受理中的状态，供三种入口共用。继续使用 [useSession](../../frontend/src/useSession.ts) 合并快照与 SSE、[RunDetails](../../frontend/src/RunDetails.tsx) 展示详情。把全屏高度、全局选择器与视口断点限制在完整页，嵌入区域按容器宽度收放目录和详情。定位使用实例内的引用和滚动容器，关闭侧栏将焦点还给触发按钮。桌面侧栏打开时仍能操作设备页。实现 UI 前先按[现行原型](../../docs/prototype/web-app.html)的直接打开方式走查三种入口。

## 数据结构

### 1. HTTP 与业务上下文

`POST /api/runs` 保留 `input` 和可省略的 `session_id`。声明 `ContextPolicy` 的应用可额外接收 `context`。以下为设备页的首问。

```json
{
  "input": "它为什么报警？",
  "context": { "workshop_id": "W01", "device_id": "A08" }
}
```

- 根据声明在应用装配时确定严格的请求模型。未声明时直接用现有 `RunRequest`，声明后增加具体类型的可省略字段。显式 `null`、类型错误、未知字段或额外的身份、历史、工具权限字段返回 422。保留去首尾空白后 1 至 16000 字的输入约束。业务授权函数也处理缺省上下文，普通聊天允许省略。
- 业务模型只承载规范化对象标识，授权函数从可信请求身份或部署授权范围核对存在性、车间归属和访问权。对象无权或归属不符统一返回 403，授权依赖不可用返回 503。只保存模型按 JSON 导出的标识。请求头、用户令牌、权限快照、设备状态和页面整份数据都不入库。
- 成功受理仍为 202 和 `{session_id, run_id}`。未知或已删除的会话、运行返回 404，同会话并发返回 409 与 `active_run_id`。缺模型配置、数据库不可用或提交确认丢失沿用 503。最后一种情形先查历史确认，避免多次发问。
- `POST /api/runs/{rid}/retry` 沿用无请求体的调用方式，拒绝替换问题、会话和对象的字段。`GET /api/runs/{rid}` 与 `GET /api/sessions/{sid}` 的运行视图增加 `original_run_id`。受理事件继续只含公开输入与关联标识。统一用字段白名单输出，不把原始 `context` 加入历史或事件。

### 2. 运行与原始运行

在 [agent_app 表定义](../../backend/app/db/schema.py)的 `t_run` 增加两列。沿用内部数值行标识和外部字符串标识的区分。状态编码、活动运行唯一索引、会话的 `context_head_run_id` 和事件游标不变。

| 列 | 类型与空值 | 写入与读取 |
| --- | --- | --- |
| `business_context` | `JSONB NULL`，离线测试用现有 `json_type` | 普通聊天与旧数据为 SQL NULL。受理前校验引用能按字段名保存并原样恢复，重试在授权前还原为 `C`。执行时核对持久化值，复用本次授权的实例。字段演进由业务迁移保留旧对象的含义。 |
| `original_run_id` | `BIGINT NULL`，沿用 `row_id` | 首次提问以 NULL 代表自身。重试存 `source.original_run_id` 或 `source.id`。按同一会话解析 `COALESCE(original_run_id, id)` 对应的 `run_no`，对外始终提供字符串。 |
| `retry_of_run_id`、`base_run_id` | 现有列 | 分别指向被重试的那次尝试和本轮读取成功状态的起点。新问题的直接来源为空，起点取受理时的成功头。 |

从 `0002_audit_defaults` 追加模板修订 `0003_run_context`。从无直接来源的行开始，按会话递归沿 `retry_of_run_id` 向后回填已有重试链。验证每个可见的重试都能定位同一会话的根，遇到断链、环或跨会话引用时报出迁移阶段并回滚。已逻辑删除且可能正在分批清理的会话跳过，沿用启动清理。新增列不引入妨碍分批删除的外键。单运行查询补查根的公开标识，整会话查询复用已有行映射，`Store.execution` 将三个公开标识交给本轮。旧会话无需改写 SDK 状态。

### 3. 工具调用、审计与公开视图

继续使用现有审计日志和 `agent_app.log_session_event`，内部调用不另建面向用户的明细表。调用的身份与展示内容分开处理。

| 内容 | 生成和关联规则 |
| --- | --- |
| 调用身份 | 每次调用分配独立 `invocation_id`，关联 `run_id`。模型调用按 SDK 的 `(reply_id, tool_call_id)` 关联请求和结果，业务预查生成独立 `tool_call_id`，`reply_id=null`。名称只供展示。 |
| 分类 | `initiator=business/model` 表示由谁决定调用，`source=local/mcp` 表示工具来自哪里。由受控路径填写。拒绝未登记的名称时来源无法确定，记录未知，不能错标成本地执行。 |
| 审计 | 记录调用标识、发起方、来源、已知的服务与精确版本、工具名、阶段和结果。无请求参数、返回正文、凭据或异常原文。成功、失败、拒绝与结果未知分别记录。发出后断连、取消且无法证明结果，或进程退出只留下开始记录，按未知处理。 |
| 公开结果 | 沿用 `tool.started/output/finished`、文本和结构化 `output` 及既有工具 `status`。新记录增加 `initiator` 和 `invocation_id`。模型已有展示保持兼容。业务预查仅当 `summarize(result)` 显式返回允许公开的文本或 JSON 对象时展示该摘要。 |

模型端从 `TOOL_CALL_START` 取得关联信息，通过工具集、权限决策和 `TOOL_RESULT_*` 归并同一次调用。在进入执行前被拒绝也要可追溯，多个候选服务只描述一次拒绝。业务端从 `run.call_mcp` 开始记录，区分发送前失败和发送后未确认。工具执行状态独立于本轮成败，例如模型可对工具失败给出解释。

摘要在服务端只生成一次。例如设备团队给 `run.call_mcp` 传入 `summarize=lambda result: {"state": allowed_state(result)}`，则只有获准的状态值进入公开结果。未配置、返回空值、抛错或无法序列化时不发布，记录脱敏诊断，禁止回退到原始结果。成功时把脱敏后的开始和完成事件按顺序提交，同一调用使用不同的 `source_entry_id`。私有记录不占公开序号。业务原始结果不写入 SDK 回复，模型输入也只用业务主动选出的字段。已交给模型的事实可能进入公开正文，需在交给模型前筛选。

[run_content.py](../../backend/app/run_content.py)、`Runs.subscribe`、`public_run`、`encode_event` 和前端使用同一公开字段及身份规则。新记录按 `(run_id, invocation_id)` 归并，SDK 终稿用回复与工具调用标识映射回同一条模型记录。恢复游标时从已提交的开始事件补全身份。旧记录缺少新增字段时沿用原配对规则，无法唯一归属的分开展示。排除业务预查参与旧数据的单回复推断，避免被后续模型结果覆盖。

### 4. 独立业务迁移

对应[数据与迁移](spec.md#数据与迁移)。`BusinessSchema(name, metadata, versions, grants)` 声明一个可选的业务域。`metadata` 为带 schema 的 SQLAlchemy 元数据，`versions` 为业务包内的 Alembic 修订目录，`grants` 按表列出所需 CRUD 子集和需取号的列。名称限合法、非保留、无冲突的数据库标识符，校验表归属及列名，权限按枚举生成，标识符由方言引用。请求和环境中的任意 SQL 片段不得进入声明。

| schema | 修订来源 | 所有权 |
| --- | --- | --- |
| `agentscope` | 当前 SDK 安装包 | 保持 SDK 表、连接 `search_path` 和所需权限。 |
| `agent_app` | `backend/app/db/alembic/versions/` | 模板独立追加修订，管理会话、运行和公开事件。 |
| 如 `equipment` | `backend/app/business/db/versions/` | 有声明才加载。管理员先准备 schema、所有者及使用权，业务团队管理领域表及迁移。 |

各自拥有 `<schema>.alembic_version` 和唯一迁移头。复用 [Alembic 环境](../../backend/app/db/alembic/env.py)，每次只设置当前修订目录和版本表 schema。业务 DDL 和 SQL 显式限定 schema，不改变 SDK 的默认搜索路径。业务数据以公开运行标识做关联，删除会话时不级联删除报告或工单。

## 关键流程

### 1. 首问、追问和重试

1. HTTP 校验请求。新问题用本次提交的对象。重试先按应用归属和会话可见性读取来源运行的不可变输入、对象引用和关联标识，按业务模型还原。历史引用无法解释时拒绝重试并提示需要适配，禁止改用当前页面对象。旧的无对象问题仍按普通聊天处理。
2. 调用业务授权函数。远端鉴权等待放在会话锁外，失败不创建会话或运行，也不派发分析请求。受理后到实际读写之间若授权可能变化，业务读写端仍要检查当前权限。MCP 工具权限独立复核。
3. `Store._admit` 在短事务内锁定会话，重试时重读同一来源并核对仍可见及对象未变，检查活动运行。由锁内记录决定输入、起点和直接来源，创建本轮及 `run.accepted`。提交后才派发并返回 202。继续沿用提交确认丢失时的核对和中断路径。
4. `Store.execution` 只读取起点的 `success_state`。SDK 会话可能留有最近一次失败尝试的临时状态，每轮入队前都用所选状态重建，起点为空时用全新 `AgentState`。输入只排队一次，SDK 回复和工具事件均关联同一次尝试。

以下用简写标识说明连续重试。前三轮依次成功，页面已从 A08 切到 B09。

| 操作 | 新运行 | 业务对象 | 对话起点 | 直接来源 | 原始运行 | 结束后的成功头 |
| --- | --- | --- | --- | --- | --- | --- |
| 首问 | A | A08 | 空 | 空 | A | A |
| 提问 | B | A08 | A | 空 | B | B |
| 追问 | C | B09 | B | 空 | C | C |
| 重做 B，归档失败 | B1 | A08 | A | B | B | C |
| 重试 B1，成功 | B2 | A08 | A | B1 | B | B2 |
| 手动再发同样文字，成功 | D | B09 | B2 | 空 | D | D |

如果重试 B 时对 A08 的授权已撤销，第二步直接拒绝，C 仍是成功头。全局会话会保留之前已公开的历史。按业务对象选会话只影响对话接续，不能提供历史隔离。

### 2. 从流式回答到业务成功

对应[运行成败、重试和业务写入](spec.md#运行成败重试和业务写入)及 [ADR 0006](../../docs/adr/0006-stream-before-persistence.md)。

```mermaid
flowchart TD
    A[运行已受理] --> B[业务预查与原生推理]
    B -->|正文增量| C[用户可读，运行仍在进行]
    B --> D{SDK 已保存回复和状态且执行无误}
    D -->|是| E{必要业务步骤成功或无需执行}
    D -->|否| F[保留可恢复正文和失败原因]
    E -->|否| F
    E -->|是| G[提交候选成功结果]
    F --> H{终态事务检查已受理的停止}
    G --> H
    H -->|已停止| I[写入 stopped]
    H -->|未停止且失败| J[写入 failed]
    H -->|未停止且成功| K[写入 completed 并推进成功头]
    I --> L[提交后发布 run.ended]
    J --> L
    K --> L
```

- `AgentService.execute` 检查 SDK 工作者返回值、`Attempt.failure`、各回复结束原因和已持久化状态。按回复、文本块顺序从已保存消息取出与历史一致的正文，交给 `after_saved`。无有效回复、截断、取消或状态保存未确认时跳过归档。预查缓存仅在本轮复用。
- `after_saved` 在 SDK 工作者之外、释放本轮能力之前等待一次，计入 `Runs.execute` 现有 90 秒执行预算。归档期间运行仍为 `running`，有正文时仍显示“执行中，结果尚未确认”。归档成功才允许完成。业务可捕获可选步骤的异常。必要步骤失败可抛出 `BusinessFailure` 的业务子类，由类属性声明固定的 `code` 和 `public_message`。例如 `reports.archive_once` 把未确认的写入转换成 `ArchiveUnconfirmed`，模板只取固定文案，未识别异常显示通用失败。网页和 HTTP 的 `error` 一致，例如“报告归档未确认，请核对后重试”。原始异常、外部响应和凭据不回显。
- 受理、工具事件与终态仍须先提交再发布。正文沿用当前写入路径，兼容 ADR 0006 允许的先展示后批量保存。若有待写正文，正常完成、停止或失败都先排空，再提交终态。异常退出只恢复已保存内容，末段正文可能缺失。本次拆分不另行实现正文缓冲队列。
- `Store.finish` 在原会话锁内先返回已有终态。正常收尾时如已提交 `stopping` 则结束为 `stopped`，清除候选成功状态和不匹配的错误。仅 `completed` 在同一事务中写入 `success_state`、推进 `context_head_run_id` 并记录 `run.ended`。数据库临时不可用时，`Runs.finish` 只重试这一事务，不重新调用模型、工具或归档。若成功已先提交，后到的停止返回原终态。
- `Runs.stop` 先持久化指定运行的停止请求，再置位该运行的停止信号。队列等待和推理沿用现有定向中止。为可等待的预查和归档保留当前任务引用，登记前后检查停止，取消后等待其退出。区分用户停止、执行超时和服务关闭。关闭或重启恢复仍未确认结束的记录为 `interrupted`，包括未结束的 `stopping`。不自动续跑，不影响其他会话。
- 业务提交与模板终态之间可能断电。工单示例以 `(original_run_id, workshop_id, device_id, operation)` 作业务唯一键，向支持幂等的工单端传入同一键。写入已成功但响应丢失时先按该键核对，再决定复用或补偿。每次尝试另记 `run_id`，重试可重新查设备。归档是否覆盖旧报告由业务决定，模板不承诺外部操作只发生一次。

### 3. 设备页面切换与恢复

会话关联表放在不随侧栏卸载的应用根部。每个键记录已选 `session_id`、待受理的请求标识和选择代次，业务上下文取自当前页面。全局模式固定一个键，按对象模式使用车间和设备组成的键，每次新建模式在进入对象时生成新键。只有首次发送才创建会话，打开或收起侧栏不会换键。

1. 发送时捕获键、代次、会话和已序列化的上下文。相同键受理中禁用重复发送。202 即使迟到也只绑定原键的同一代，不能覆盖后来手动选择的会话。已切页或侧栏已卸载时仍记住原关联。只有当前完整页的首次受理可替换地址。
2. A08 切到 B09 后，按对象模式取消旧的快照读取、订阅和计时器，清理当前视图的草稿、详情和滚动定位。按会话、运行和订阅代次过滤迟到的结果。全局模式仍显示同一历史，B09 的新问题带 B09 引用，用户点 B 的重试只发 B 的运行标识。
3. 收起只断开视图订阅。重开按原会话取快照，从 `cursor` 续订，沿用 `Last-Event-ID`、`reset`、序号缺口重取和 `run.ended` 拉取终稿。显式停止才请求 `POST /api/runs/{rid}/stop`。收到删除事件或 404 后清除失效关联，提示用户新建。
4. 完整页刷新依靠直达链接。默认嵌入关联保留在当前应用实例内，跨整页刷新需要宿主保存并回传 `sessionId`，仍可从共享历史找回。关联表不保存业务快照或权限，重新打开、切换和刷新均不回写已受理的运行。

### 4. 单 Agent 与多 Agent 走查

这是用户故事 28 的设计评审材料。以同一请求、相同服务身份和同一台 A08 为例。

| 检查点 | 单 Agent | 多 Agent 分工 |
| --- | --- | --- |
| 提问 | 一个 `POST /api/runs`，设备助手预查后分析。 | 同一个请求交给主 Agent。业务在本轮内部将经筛选的状态和告警交给两个分析角色，主 Agent 汇总。客户端无需指定角色。 |
| 工具与输出 | 通过本轮工具集查询，沿一个回复流输出。 | 内部角色复用本轮约束，模型选择仍走模型授权。内部输出只作为汇总输入，主 Agent 独占对外回复流和 SDK 会话状态。 |
| 停止 | 对返回的 `run_id` 停止，取消本轮工作。 | 主 Agent 在本轮任务组中等待子任务，停止传播到子任务并等待退出。迟到结果不得另发终态。 |
| 查询与重试 | 按同一 `session_id`、`run_id` 查历史与结果。 | 仍只出现一条运行和一个成功起点，必要步骤由主流程统一确认。重试只增加一条新的对外运行。 |

两列都使用相同的 HTTP 契约、停止目标和历史投影。评审只核对接口是否容纳这种协作，调度、子任务持久化和协作管理留在[范围之外](spec.md#out-of-scope)。

### 5. 数据库启动和已有数据

1. [startup.py](../../backend/app/db/startup.py) 让应用启动和独立迁移命令共用声明、连接与同库检查。无业务声明时仍只处理两个现有 schema。有声明时按 SDK、模板、业务的顺序处理，执行 DDL 前校验业务 schema 已由管理员创建并授权。
2. [migrations.py](../../backend/app/db/migrations.py) 以同一迁移连接在现有 `MIGRATION_LOCK` 事务中串行升级。提前检查各目录只有一个头，记录迁移前已存在的受管对象。任何修订报错回滚事务，业务修订不得自行提交或重置其他版本表。
3. [permissions.py](../../backend/app/db/permissions.py) 汇总各自的表、序列和版本表权限。沿用正式环境迁移与运行身份分离的约定。仅为本次新建的受管对象补齐声明权限，版本表只读，不因重复启动恢复已撤销的授权。检查多余权限时限于声明的受管对象，保留现有继承权限异常处理。
4. 迁移事务提交后再用运行连接检查各 schema 的版本、表、`USAGE`、所需读写和序列权限。失败时指出 schema、阶段、对象和安全错误分类，终止启动或让命令非零退出。此时已提交的迁移仍在，修复权限后复验。未就绪前不开放业务写入。
5. 旧项目若已在 `agent_app` 维护领域表，先核对已部署修订、表和引用关系。升级前备份，在副本演练一次性衔接修订，将业务表及所需依赖迁入业务域，核验行数、关联、序列、权限和报告内容。旧私有迁移头须先通过经审查的衔接路径收敛到可识别的模板基线，再启用独立历史。禁止通过改写已发布修订、直接改版本号或重建库跳过数据迁移。具体脚本取决于旧库清单。

### 6. 初始化、升级和发布

在 [template.py](../../scripts/template.py) 保留现有三个命令和[发布流程](../../docs/releases/README.md)。保护必须发生在 Git 合并之前，单纯检查冲突无法阻止无冲突的自动覆盖。

1. `init` 沿用初始提交树与正式标签核对，设置 `created_from` 和 `baseline`。已存在清单时拒绝再次初始化，业务文件不变。模板日常回归直接运行初始树中的应用。
2. `upgrade` 沿用干净升级分支、无待处理升级、版本递增、正式标签及祖先关系检查。继续保护 `application.json`、环境文件和会阻挡合并的本地文件。按路径段匹配五个目录，校验大小写别名、父路径文件冲突和符号链接。无法保证保护时在改工作区前退出。
3. 以当前业务提交为准，用独立临时 Git 索引分别构造旧基线和新标签的合并输入。两棵树都去掉受保护子树，再填入当前业务提交中相同路径的条目，保留文件模式和删除状态。这样三个输入在业务目录完全一致。使用显式合并基线，关闭重命名推断，跨目录移动按路径处理。模板侧对保护区的新增、修改、删除和改名只列入适配报告。临时输入只供本次三方合并使用，实际基线和目标始终指向原正式标签。清理临时索引，不把上游提交接入业务分支历史。
4. 合并前后对比保护区文件集合、内容和模式，包括上游新增文件与本地忽略文件同名的情况。冲突仅由团队在保护区外处理。团队可主动修改业务代码适配新接口，审查共享依赖、锁文件、部署配置和示例差异。团队验证通过后再执行 `finish`。命令核对原分支、开始提交、旧基线、目标声明和未解决冲突，只前移 `baseline`，不替代回归验证。单独摘取修复不执行 `finish`。
5. **首次跨越拆分版本。** 已部署的旧脚本没有目录保护。发布说明要先指导团队单独采纳已审查的升级脚本，保留旧基线，再执行整版升级。旧基线没有业务目录时，由团队从目标标签选取缺失的最小入口，逐项迁入旧提示词、本地工具注册、展示配置、路由和数据修订。保留原清单名、主体与 Agent 标识，验证旧链接能读、旧会话能追问。以后每版说明标明接口变化、手动适配示例和兼容性影响。
6. [release.py](../../scripts/release.py) 继续从已提交的业务版本构建一个镜像。[Dockerfile](../../Dockerfile) 和 [.dockerignore](../../.dockerignore) 已覆盖 `backend/app`、`frontend/src` 及 `frontend/public`。提示词和迁移跟随业务 Python 包，前端资源进入静态产物。示例与测试不进入运行镜像。通过 Compose 和 `GET /api/health` 核对 `app`、`version`、`template_version`。部署前核对数据库与回滚镜像的兼容性。

## 测试设计

### 测试接缝与正式入口

按[验收入口](spec.md#验收入口)准备两份派生应用，一份保留最小定义，另一份从 `examples/equipment/` 选取设备示例。两份都从正式前端入口和 `app.main:app` 加载。用浏览器和 HTTP 交叉发问，按 `session_id`、`run_id` 和调用标识核对网页、快照、SSE、脱敏审计、端点收件记录及业务结果。

- **进程内**使用锁定的 SDK、真实中间件、工具授权、状态机和投影。现有 [browser_service.py](../../backend/tests/browser_service.py) 注入 `lookup` 的用例继续覆盖通用回归。验收另从业务声明注册工具并构建正式页面，避免测试注入掩盖装配错误。
- **存储**沿用 SQLite 离线夹具验证追问、重试与回放。锁、独立修订、权限和重启使用已获准的 PostgreSQL 测试库，核对迁移前后的版本与数据。
- **业务远端**在报告和工单接口接入可暂停的测试适配器，支持写入后丢失确认、重复请求查重和权限变更。**外部依赖**沿用可控模型端点与 Nacos、MCP 替身，在模型看到工具后、发送前和发送后分别暂停。需要真实联调时使用已获准实例。

### 验收对应表

编号按[规格验收清单](spec.md#验收清单)顺序排列。下表是验证计划。第 05 项待设计评审，第 11 项待原型评审，其余均待实现后执行。实际证据和勾选保留在规格及实施工单。

| 编号 | 验收项 | 故事 | 主要设计落点 | 应观察的证据 |
| --- | --- | --- | --- | --- |
| 01 | 最小业务应用 | 1、3、4 | 模块 1、3，流程 6 | 模板和独立仓库用网页首问、API 续问，模型工具为空，示例未加载，第二次初始化保留定制。 |
| 02 | 基础定制 | 2、6 | 模块 3、4 | 只改业务目录，用模型收件记录和网页核对提示词、本地工具、欢迎内容、推荐问题和结果。 |
| 03 | 升级保护 | 5、25 | 模块 1，流程 6 | 在两个连续目标版覆盖业务增删改名、共享文件冲突、忽略文件碰撞和旧脚本过渡。比较保护目录清单、内容、模式、`created_from` 和 `finish` 前后的基线。 |
| 04 | 正式镜像 | 27 | 流程 5、6 | 同一业务镜像通过 Compose 启动。核对业务资源、接口、修订、健康版本和真实模型的连续两问。 |
| 05 | 多 Agent 协作边界 | 28 | 流程 4 | 逐列检查输入、工具、回复、停止、查询和重试。记录评审结论，不要求实现调度器。 |
| 06 | 原生中间件 | 7、9 | 模块 3、4 | 预查一次，连续两次推理均见允许的状态，另一会话没有该标记，模型只能选择获准工具。 |
| 07 | 原生 Agent 子类 | 8 | 模块 4，流程 2 | 让子类生成可辨识的流式内容，核对默认工具未回流，定向停止、重试、刷新和追问可用。 |
| 08 | 分开授权和撤权 | 9、19 | 模块 4 | 覆盖省略、空列表、超集、重名、伪造名称和越权对象。分别撤销模型与双方权限，对比发送前后实际请求次数及重连行为。 |
| 09 | 内部调用与公开摘要 | 10、11 | 数据 3 | 在预查中置入私有标记。分别关闭、开启、破坏摘要函数，检查模型输入、审计、SSE、重连、历史和详情无越界内容或游标缺口。 |
| 10 | 工具详情 | 10、11 | 模块 5，数据 3 | 本地与远端同名、交错、跨回复复用调用 ID、旧记录缺标识、拒绝和中断时逐项对照。刷新前后定制和通用展示一致。 |
| 11 | 交互原型 | 12、13、14、17 | 模块 5，流程 3 | 实现 UI 前直接打开 HTML，走查完整页、宽屏窄容器、键盘焦点、侧栏收起重开、切换设备和查看详情。 |
| 12 | 业务首页与三种对话入口 | 12、13、14 | 模块 1、5 | 直接访问并刷新设备页和会话链接，核对标准与业务接口。三种入口都能发送、续问、读流、停止、重试和看详情，嵌入时地址、标题和页面位置不变。 |
| 13 | 会话关联 | 16、17 | 流程 3 | 三种键策略分别走 A08、B09、A08。让首问 202 或回答迟到，收起再开，核对关联、请求次数和正文归属。 |
| 14 | 兼容与恢复 | 13、18 | 数据 1，流程 1、3 | 旧客户端双向续问，检查 422、409、删除后 404、错误游标、重连、刷新和共享历史。 |
| 15 | 业务对象校验 | 15、19 | 数据 1，流程 1 | 只问代词时端点收到 A08。错类型、未知字段、车间不符、无权及授权不可用时没有分析或写入。 |
| 16 | 历史对象与当前权限 | 15、20 | 流程 1 | B09 页面重试 B，核对仅查 A08。撤权或试图替换对象后无新运行或设备调用。 |
| 17 | 必要和可选步骤 | 7、21、22 | 模块 4，流程 2 | 暂停归档时正文可读且尚未成功。覆盖归档成功、失败、超时、可选失败及回复结束后中间件抛错，核对错误文案和成功头。 |
| 18 | 成功起点与中断 | 20、23 | 流程 1、2 | 重做 B 检查模型从 A 接续。归档时停止、终态提交竞争及重启后均核对实际成功头、可恢复正文和未重放的工具记录。 |
| 19 | 连续重试与幂等 | 24 | 数据 2，流程 1、2 | 工单已建后失败，连续重试两次，比较运行链和唯一工单。重试终态事务不再归档，手动同文新问更换原始运行。 |
| 20 | 按需启用业务数据 | 25、26 | 数据 4，流程 5 | 无声明只出现两个 schema。有声明时核对管理员准备、独立迁移与启动的各自版本和重复启动后的报告。 |
| 21 | 独立升级与权限 | 25、26 | 数据 2、4，流程 5 | 分别追加两条迁移历史，验证旧重试链、会话和报告。缺权限、重复迁移头或修订失败时命令失败，未就绪的应用不能写入。 |

### 回归入口

| 工作目录 | 实施阶段的验证方式 |
| --- | --- |
| 仓库根目录 | `python -m unittest discover -s scripts/tests`。扩展 [test_lifecycle.py](../../scripts/tests/test_lifecycle.py)，在独立仓库使用 `python scripts/template.py init equipment-agent 0.1.0`、`python scripts/template.py upgrade <目标标签>` 和 `python scripts/template.py finish`。 |
| `backend/` | `uv run --locked python -m unittest discover -s tests`。扩展运行、原生 SDK、MCP、存储和迁移用例。`uv run --locked python tests/check_restart.py` 验证中断恢复。获准测试库另跑 `uv run --locked python -m app.migrate` 和 PostgreSQL 恢复用例。 |
| `frontend/` | `npm run build`、`npm run test:contract`、`npm run test:e2e`。沿用 [chat.spec.ts](../../frontend/tests/chat.spec.ts) 与 [contract.spec.ts](../../frontend/tests/contract.spec.ts)，增加派生应用正式入口用例。 |
| 已获准联调环境 | 按 [README](../../README.md) 验证单镜像部署、真实模型和追问。涉及真实环境绑定变更时，从 Nacos 页面发布并核对同一进程的调用记录。 |

## 待确认问题

以下不影响接口选择，需在相应环节落实。

| 事项 | 当前设计与确认时点 |
| --- | --- |
| 已部署应用的私有修订和数据量 | 新应用走独立历史。存量应用升级前核对实际修订头、领域对象依赖及回填耗时，再确定一次性迁移脚本和停机窗口。 |
| 设备授权与外部写入 | 示例按可控权限和支持查重的工单端设计。接入真实业务时核对可信身份来源、对象授权接口、可公开字段、幂等键及补偿办法。 |
| 侧栏与窄容器交互 | 实现前用可直接打开的 HTML 确认可用宽度、详情展开方式、焦点与滚动恢复。业务需要跨刷新自动定位时，确认宿主如何恢复会话标识。 |
| 联调资源 | 验收前确定可用的 PostgreSQL 测试库和角色、模型、MCP、Nacos 及 Compose 环境。 |

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-14 | 首版，提交设计评审 | 明确业务开发入口、运行成败与重试、对话复用、升级保护、独立迁移和验收方法。 |
