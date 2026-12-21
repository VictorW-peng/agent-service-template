# 业务 Agent 开发与模板解耦设计

[规格](spec.md) · [用户故事](spec.md#user-stories) · [实现决策](spec.md#implementation-decisions) · [验收清单](spec.md#验收清单) · [术语](../../docs/GLOSSARY.md)

| 评审状态 | 评审人 | 评审日期 | 评审结论 | 实施负责人 | 工时估算 |
| --- | --- | --- | --- | --- | --- |
| 分层方案已实施，待真实环境验收 | 用户 | 2026-12-15 | 默认只交付聊天助手，业务示例另议 | Codex | 待估算 |

**本轮目标**　前后端各由一个装配入口组合框架和应用。新项目使用可直接运行的通用聊天助手，配置模型和数据库即可从网页和 HTTP API 交叉追问。原生 Agent、工具、上下文、路由、独立数据和结果展示均通过同一助手的公开接口按需启用。现有工单 01–16 保留原验收记录，本轮按[工单 17–22](#实施顺序)单独验证。

## 模块与接口

### 1. 代码归属与装配

对应[源码归属和交付](spec.md#源码归属和交付)、[ADR 0001](../../docs/adr/0001-independent-template-releases.md) 和 [ADR 0004](../../docs/adr/0004-business-code-ownership.md)。以下是本轮实施后的目标结构，省略无逻辑的包标记和未改动的工程文件。路径以仓库根目录为准。保留现有 Python 和前端工程，仍构建一个应用镜像。

#### 后端目录与依赖

```text
backend/
├── pyproject.toml、uv.lock
├── app/
│   ├── main.py                       app.main:app、create_app
│   ├── bootstrap.py                  加载 application，校验声明，装配与释放资源
│   ├── migrate.py                    python -m app.migrate
│   ├── extensions.py                 公开扩展的兼容导出
│   ├── db/errors.py                  历史修订需要的异常导出
│   ├── business/                     受保护，初始只提供通用聊天助手
│   │   ├── __init__.py               导出 application
│   │   ├── agent.py                  AgentData、BusinessApp、展示配置
│   │   ├── prompts/system.md         通用提示词
│   │   └── db/versions/              可选，派生项目的独立修订
│   └── framework/
│       ├── extensions.py             公开声明、本轮能力与短事务
│       ├── config/
│       │   ├── paths.py              项目根、清单、应用和资源路径
│       │   └── settings.py           配置、环境覆盖、稳定身份与连接参数
│       ├── api/
│       │   ├── app.py                健康检查与应用信息
│       │   ├── runs.py               发问、查询、停止、重试和授权
│       │   ├── sessions.py           列表、详情与删除
│       │   ├── events.py             SSE 编码、游标与心跳
│       │   ├── schemas.py            请求模型和公开字段
│       │   ├── errors.py             HTTP 状态与安全文案
│       │   └── site.py               静态资源和页面直达
│       ├── runtime/
│       │   ├── contracts.py          AcceptedRun、执行、回复读取、存储、事件回调契约
│       │   ├── errors.py             运行异常、BusinessFailure 和公开错误限制
│       │   ├── content.py            合并已保存的回复、工具调用和事件
│       │   ├── runs.py               受理、派发、超时、停止、重试、终态与关闭
│       │   ├── sessions.py           协调快照、标题、回复、删除与清理
│       │   ├── events.py             订阅、增量回放、唤醒与调用配对
│       │   └── recovery.py           中断恢复、待清理会话与受理结果核对
│       ├── agentscope/
│       │   ├── service.py            SDK 生命周期、排队、执行、停止与保存确认
│       │   ├── agent.py              组装原生子类、中间件与每轮绑定
│       │   ├── model.py              模型客户端、流式分片和模型异常
│       │   ├── events.py             RunBus、Attempt 和 SDK 事件转换
│       │   ├── tools.py              RunToolkit、ModelTool 与 FunctionTool 适配
│       │   ├── storage.py            SDK 回复、标题、工作区读取及清理
│       │   └── schema.py             提供 SDK 表清单和官方修订路径
│       ├── tools/
│       │   ├── catalog.py            服务目录、刷新、监听和恢复
│       │   ├── runtime.py            RunTools、本轮快照、分发与发送前复核
│       │   ├── policy.py             版本、范围、重名与参数约束
│       │   ├── audit.py              调用身份、审计状态与公开摘要
│       │   ├── nacos.py              注册发现和订阅
│       │   └── mcp_transport.py      MCP 连接、列举和调用
│       └── db/
│           ├── declarations.py       BusinessSchema、TableGrant 与路径校验
│           ├── errors.py             DatabaseStartupError 和启动诊断
│           ├── connection.py         连接与目标库识别
│           ├── startup.py            启动、迁移、验证和释放
│           ├── migrations.py         迁移锁与独立修订历史
│           ├── permissions.py        运行角色和迁移角色的权限
│           ├── schema.py             agent_app 表、索引和约束
│           ├── store.py              会话锁、原子受理、终态、查询和事件持久化
│           └── alembic/
│               ├── env.py            迁移执行环境
│               └── versions/         原样迁入，保留文件内容与版本号
│                   ├── 0001_runs.py
│                   ├── 0002_audit_defaults.py
│                   └── 0003_run_context.py
└── tests/                             见测试目录
```

下表限定项目内的源码导入方向。实际调用时，`bootstrap.py` 把执行器、回复读取器、运行存储和事务工厂传给使用方。适配层可以引用运行契约，运行协调无需导入任何适配实现。

| 使用方 | 允许依赖 | 原代码如何迁移 |
| --- | --- | --- |
| `main.py`、`migrate.py` | `bootstrap` 的 Web 或迁移装配函数 | 保留公开命令及 `create_app` 注入参数。只有 `bootstrap.py` 读取 `app.business.application`，同时装配框架实现。 |
| `business/` | `app.extensions`、AgentScope 原生 API、业务自身依赖 | 新项目分开定义与资源，已派生项目仍可在 `__init__.py` 直接定义。导入期间只构造声明和读取本地资源。 |
| `framework/extensions.py` | 运行契约及错误、`db/declarations.py`、声明所需的外部类型 | 从 `app/extensions.py` 移入实现。`Run` 接受受控调用和事务函数，路由通过注入的短事务工厂取得连接，去掉 `request.app.state.runs.store.engine` 访问链。 |
| `api/` | `runtime/`、扩展声明、装配参数 | 接收原 `main.py` 的接口、原 `runs.py` 的公开投影和 `site.py`。调用运行服务读取历史与操作会话，不直接调用 Store 或 SDK。 |
| `runtime/` | 标准库和运行模块自身 | 从 `agent.py`、`store.py` 提取共享输入与异常，整合 `runs.py`、`run_content.py`。会话协调按契约分别取存储记录与 SDK 回复。运行层决定何时可以完成，存储在锁内原子提交。 |
| `agentscope/` | 运行契约、扩展声明、工具和配置 | 拆分原 `agent.py`，接收 `tools/catalog.py` 中的 SDK 工具包装和旧 `db/` 内的 SDK 元数据读取。转换 SDK 类型与异常后交给运行层。 |
| `tools/` | 配置及工具模块自身 | 原目录的订阅、传输保留，`catalog.py` 拆出授权、调用与审计。工具层提供与 SDK 无关的函数和调用结果，不构造 Agent。 |
| `db/` | 运行契约及错误、配置、自有声明 | 原 `store.py` 和 `db/` 归入此处。把 `db/business.py` 拆成数据声明与路径定位。SDK 修订信息由装配方提供。数据库层只读写持久化数据。 |
| `config/` | 自有路径及配置读取 | 归并原 `settings.py`、启动和迁移的路径计算。定位 `app/business`、清单、静态产物时同时覆盖源码树和容器目录，配置导入不建立连接。 |

`app.extensions` 只转导出公开声明和能力。`app.db.errors` 只转导出 `framework.db.errors` 中同一个 `DatabaseStartupError`，供已发布的 `0003_run_context` 继续使用。新框架实现直接引用定义处，历史修订是保留该旧导入的唯一例外。

#### 运行层与适配层如何协作

| 操作 | 运行层负责 | 适配层负责 |
| --- | --- | --- |
| 受理与重试 | 通过运行服务向 API 提供重试来源。接收校验后的输入及可选上下文快照，指示存储原子受理，确认提交后再派发。 | API 使用请求身份授权，无上下文声明时跳过。存储在锁内核对来源和活动运行。HTTP 处理函数不再构造 `runs.store.accept(...)` 等存储调用。 |
| 执行与停止 | 传入 `AcceptedRun`、成功起点、停止信号和事件回调。管理截止时间、取消及终态，保存成功前不推进追问起点。 | SDK 适配器还原状态、排队、执行原生流、确认回复和状态，按需等待 `after_saved`，返回执行结果。持久化层原子提交终态。 |
| 会话快照 | 先通过存储契约读可见运行及游标，再通过回复读取契约取标题与终稿。跨事务读取后重查可见性和游标，合并同轮内容。 | 存储只提供快照数据，SDK 适配器只读取自己管理的消息。跨事务协调从原 `Store.session` 移到 `runtime/sessions.py`，避免并发删除后重新显示旧会话。 |
| 异常与展示 | 使用运行错误和统一的公开字段限制。错误码长度与现有 `error_code` 的 64 字符约束一致，运行层无需读取 SQLAlchemy 表定义。 | 在适配器中把模型访问拒绝、回复截断、数据库不可用和提交结果不明转换为契约错误。API 负责 HTTP 映射，数据库列长度通过测试与运行约束核对。 |

标准 API 先注册，可选相对路径路由挂在 `/api/business`，最后挂载静态站点。Web 启动顺序为数据库迁移和权限验证 → 打开工具目录 → 打开 SDK → 恢复未完成运行 → 就绪。退出时停止接收请求，清理运行并逆序关闭。独立迁移只加载声明和必要的表及修订信息，不启动模型、工具订阅或 SDK 工作者。

#### 前端目录与依赖

```text
frontend/
├── package.json、package-lock.json
├── public/business/                    可选，受保护的静态资源
├── src/
│   ├── main.tsx                        应用挂载、装配与标准路由
│   ├── base.css                        字体、主题变量和基础样式
│   ├── chat/index.ts                   兼容旧导入
│   ├── business/App.tsx                受保护，默认导出 App 与具名 chatOptions
│   └── framework/
│       ├── api/
│       │   ├── index.ts                公开请求、错误与应用信息接口
│       │   ├── client.ts               请求前缀、响应和 ApiError
│       │   └── app.ts                  AppInfo、应用信息与健康检查
│       ├── components/
│       │   ├── Icon.tsx                图标与图标按钮
│       │   └── Modal.tsx               通用弹窗与关闭交互
│       ├── hooks/useCopy.ts            复制、提示及定时清理
│       └── chat/
│           ├── index.ts                对外组件、绑定和类型
│           ├── ChatProvider.tsx        会话绑定表和工具结果渲染器
│           ├── ChatPage.tsx            完整对话、共享历史和地址同步
│           ├── ChatPanel.tsx           按容器宽度布局的内嵌对话
│           ├── ChatDrawer.tsx          侧栏开合、焦点恢复和面板挂载
│           ├── api.ts                  会话、运行、停止、重试和 SSE
│           ├── types.ts                运行、会话、工具与公开组件类型
│           ├── context.ts              绑定表和渲染器上下文
│           ├── style.css               三种入口的局部样式
│           ├── hooks/
│           │   ├── useChatBinding.ts   关联键、会话选择与待受理请求
│           │   ├── useSession.ts       快照、订阅、游标恢复和删除
│           │   └── useConversation.ts  发送、追问、停止、重试与执行状态
│           └── components/
│               ├── Conversation.tsx    组合消息、输入、目录和详情
│               ├── MessageList.tsx     Markdown、阅读位置、输出与复制
│               ├── MessageInput.tsx    输入、发送和停止
│               ├── Navigation.tsx      会话历史、搜索和删除
│               ├── Outline.tsx         提问目录与定位
│               ├── RunDetails.tsx      运行状态和工具调用
│               └── ToolResult.tsx      自定义展示与文本、JSON 通用展示
├── scripts/check-imports.mjs           源码依赖检查
└── tests/                               见测试目录
```

| 使用方 | 允许依赖 | 原代码如何迁移 |
| --- | --- | --- |
| `main.tsx` | `business/App`、`framework/chat` 公开导出、`base.css` | 仅在此同时加载应用与框架。在稳定根节点装配 `ChatProvider`，保留标准地址。 |
| `business/` | `framework/chat`、`framework/api` 的公开导出、已有 `../chat` 兼容入口 | 默认根页面直接渲染完整聊天。独立页面可单独调用通用请求接口，无需依赖 Chat。 |
| `chat/index.ts` | 两个框架公开入口 | 原样转导出 `ChatPage`、`ChatPanel`、`ChatDrawer`、`useChatBinding`、`ChatOptions`、`ChatBinding`、`ToolRenderer` 和 `request`。无第二份实现。 |
| `framework/chat/` | 本模块、通用 HTTP、基础组件和通用 Hooks | 原 `ChatPanel.tsx` 拆分绑定、面板和侧栏。`Conversation` 提取动作与展示，`RunDetails` 分出结果展示。完整页和面板共用 `Conversation`，侧栏承载面板。 |
| `chat/hooks` 与 `chat/components` | 组件可用对话 Hooks、类型和上下文，Hooks 可用对话 API、类型和上下文 | `useSession` 统一恢复，`useChatBinding` 统一选择。模块内部直接引用定义文件，避免从自身 `index.ts` 循环导入。 |
| `framework/api/`、`components/`、`hooks/` | 浏览器、React 及各自通用依赖 | `run.ts` 的 HTTP 与应用信息归入通用 API，聊天协议归入 `chat/api.ts` 和 `chat/types.ts`。从导航提取通用弹窗和图标，移动 `useCopy`。三者均不导入 Chat 或业务实现。 |

#### 升级保护与交付范围

五个受保护目录为 `backend/app/business/`、`frontend/src/business/`、`frontend/public/business/`、`backend/tests/business/` 和 `frontend/tests/business/`。初始模板只需后端助手声明及资源、前端根页面。未启用的目录无需创建。`init` 仅核对初始树并建立清单。升级时由派生项目自行决定是否采用新布局，模板不能代写上述目录。

本轮不新增、复制、整理或移动任何示例。模板的运行、构建、回归和升级均不要求根目录或子项目存在 `examples/`。已有文件按普通仓库内容处理，升级脚本不解析示例配置。通用助手的提示词、推荐问题、请求参数、路由、工具和渲染逻辑不包含领域约定。Console 留待单独规划。

### 2. Agent 接口的取舍

对应[Agent 定义和运行服务](spec.md#agent-定义和运行服务)和 [ADR 0005](../../docs/adr/0005-business-agent-execution.md)。

采用一个类型明确的 `BusinessApp`，每次尝试按需调用一次 `bind(run)`。显式传递本轮输入、上下文和受控能力，避免在 HTTP 任务、SDK 工作者与收尾任务之间维护隐式当前会话。启动时校验显式声明，避免按文件名发现扩展时漏掉必要回调。业务步骤的先后与可选失败由普通 Python 控制，模板只等待一个必要收尾函数。

### 3. 业务开发者使用的接口

新项目的 `backend/app/business/__init__.py` 只做 `from .agent import application`。默认助手的定义如下，`prompts/system.md` 只包含通用回复要求。`GET /api/app` 继续提供展示配置，环境中的 `AGENT_DISPLAY_NAME`、`AGENT_WELCOME`、`AGENT_SUGGESTIONS` 各自优先，其次用声明，显示名缺省取应用清单名。

```python
# backend/app/business/agent.py
from pathlib import Path

from agentscope.app.storage import AgentData
from app.extensions import Branding, BusinessApp

prompt = Path(__file__).with_name("prompts").joinpath("system.md").read_text(encoding="utf-8").strip()
application = BusinessApp(
    agent=AgentData(name="assistant", system_prompt=prompt),
    branding=Branding(
        welcome="有什么可以帮你？",
        suggestions=("帮我起草一封工作邮件", "如何把一个复杂任务拆成可执行的步骤？"),
    ),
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

启动时检查声明类型、上下文约束、回调可绑定的参数、子类和本地工具重名。声明缺失或错误直接指出入口与字段。每轮的对象和缓存相互隔离。

默认声明只设置原生 `AgentData` 和展示信息。需要定制时，可以通过 `local_tools` 注册函数，在 `bind` 返回的 `RunHooks` 中提供原生 `MiddlewareBase` 与 `after_saved`，或者直接传入 `Agent` 子类。子类用 `run_for(self)` 取得当前尝试的能力。所有方式共享受理、排队、流式回复、状态保存、停止和恢复机制。测试用临时声明覆盖这些组合，发布版本无需提供任何领域标识或专属资源。

### 4. SDK 适配与工具授权

[锁定版本](../../backend/pyproject.toml)为 AgentScope 2.0.12。[SDK 装配过程](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_chat.py#L1141-L1336)先收集中间件、构造工具集，再实例化 `custom_agent_cls`。执行时消费 `reply_stream`。因此保留现有 `RunToolBinding` 的接缝，在 `framework/agentscope/agent.py` 绑定每轮对象，在 `framework/agentscope/tools.py` 将获准的函数和远端调用包装为 SDK 工具。

1. `initialize` 深复制业务 `AgentData`，将副本的 `id` 设为当前稳定标识，保留 `name`、提示词及原生 `chat_config`。延续关闭 `compression_tool_enabled` 的约束，避免默认工具回流。`AGENT_PRINCIPAL_ID`、`AGENT_ID` 及缺省清单名的身份派生算法保持原样。展示名、应用版本、模板基线都不参与派生。
2. `AgentService.execute` 为尝试创建 `Attempt`，绑定会话事件总线。`extra_agent_middlewares` 在 SDK 工作者中按会话找到它，沿用模型客户端追踪。首次绑定时取得 `catalog.for_run(run_id)`，组装受控 `Run` 和 `bind(run)` 结果后复用。中间件工厂将绑定交给内部适配器，不把原始凭据、目录或消息总线交给业务。
3. 应用启动时为选定的 `agent_cls` 生成一个内部派生类，交给 `custom_agent_cls`。其构造函数取出并移除绑定，替换为本轮 `RunToolkit`，保留不可用能力提示、SDK 必要中间件，再附加本轮业务中间件。传递 SDK 的模型、状态、配置和工作区给 `super().__init__(**kwargs)`。构造后将本轮对象关联到 Agent 实例供 `run_for` 读取，核对模型、状态、工作区及受控工具集，发现替换就停止执行。业务工具只有显式注册和环境绑定两条来源，原生中间件的 `list_tools` 不作为额外注册入口。
4. 子类遵守[原生流式接口](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/agent/_agent.py#L279-L316)，透传构造参数，保留事件、取消和状态写回。只重写 `reply` 不会改变这条调用路径。适配器包住整个流，记录逃出的异常到 `Attempt.failure` 后重新抛出，取消单独传播。即使中间件转发了回复结束事件后才出错，也不会把 SDK 保留的完成标记误认作整轮成功。参见 [SDK 对回复后异常的处理](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_chat.py#L561-L593)。
5. 执行退出时解除绑定，关闭本轮模型客户端，释放缓存和工具调用能力。运行数据不存放在类属性、进程单例或跨会话对象中。业务代码和模板运行在同一个可信 Python 进程，适配器防止正常定制意外放宽权限，不能隔离蓄意自行联网的代码。

按[工具授权和结果展示](spec.md#工具授权和结果展示)与 [ADR 0003](../../docs/adr/0003-nacos-sdk-subscriptions.md) 保留现有两条调用路径。

| 发起方 | 调用入口 | 授权约束 |
| --- | --- | --- |
| 业务代码 | `run.call_mcp` 固定以 `business` 调用 `RunTools.call`。 | 由调用方显式选定服务和工具，按 `tools` 校验。不可转交模型自由提供的工具名。 |
| 模型 | 本地函数经 `open_catalog(local_tools=...)` 显式注册。远端通过 `RunToolkit → ModelTool` 固定以 `model` 调用。 | `modelTools` 只能收窄 `tools`，省略时继承，空列表关闭模型侧远端调用。 |

本地重名在启动时报错。沿用远端重名消歧规则，本地与远端重名保留本地，多个远端同名不向模型暴露该名称。业务显式调用仍按服务区分。`GET /api/app` 的工具清单只反映可向模型展示的能力。沿用 Nacos 精确版本、凭据引用、定义比对和订阅恢复。在 `framework/tools/mcp_transport.py` 实际发送前再次核验本轮目标和已生效权限，撤销模型权限不影响仍获准的业务预查，撤销 `tools` 同时阻止双方。断连时只沿用本进程已验证的范围，重连刷新。已发请求允许完成，结果不明时不自动重放。

### 5. 对话模块与业务页面

对应[对话入口和业务上下文](spec.md#对话入口和业务上下文)和 [ADR 0007](../../docs/adr/0007-chat-entry-points.md)。`main.tsx` 从同一个文件导入 `App` 和 `chatOptions`。`/chat/{session_id}` 始终渲染完整页，`/chat` 打开新对话，其余地址交给 `App`。默认应用的 `/` 也是完整页。

```tsx
// frontend/src/business/App.tsx
import { ChatPage, type ChatOptions } from "../framework/chat"

export const chatOptions = { home: "/" } satisfies ChatOptions

export default function App() {
  return <ChatPage />
}
```

三种入口都是可用的 React 实现。宿主可以通过公开的 `useChatBinding` 选择会话，把同一个绑定交给 `ChatPanel` 或 `ChatDrawer`。无需为侧栏和内嵌增加生产演示页，也无需默认同时展示三种布局。

| 导出接口 | 谁管理什么 |
| --- | --- |
| `ChatPage` | 包装完整对话页，保留共享历史、搜索、删除、新对话、复制直达链接、提问目录和运行详情。完整页独占地址同步、标题和历史列表轮询。 |
| `useChatBinding({key, context?, sessionId?})` | 按业务键关联会话，可显式选择已知会话。键只在宿主中使用，`context` 在发送本轮时取快照。业务方决定何时切换键或开始新会话。 |
| `ChatDrawer({binding, open, onClose})`、`ChatPanel({binding})` | 同一对话内容分别放在侧边栏和父容器。两个入口都不改地址、标题和主页面滚动位置。 |
| `ChatOptions { home, renderers }` | 业务按公开的发起方、来源、工具名和结果结构匹配展示函数。首个可识别的函数接收只读公开结果。无匹配、数据不合预期或展示失败时保留文本或结构化结果。 |

三种入口共用 `useConversation` 的发送与停止逻辑、`useSession` 的快照与 SSE 恢复、`RunDetails` 和 `ToolResult` 的详情。全屏高度与视口断点限制在完整页，其他入口按容器宽度布局。滚动定位限定在实例内，关闭侧栏把焦点还给触发按钮。桌面侧栏打开期间宿主仍可操作。保留现有交互，若调整可见行为，先按[现行原型](../../docs/prototype/web-app.html)的方式走查。

## 数据结构

### 1. HTTP 与业务上下文

`POST /api/runs` 保留 `input` 和可省略的 `session_id`。默认首问只需要 `{"input":"帮我把这段话整理成提纲"}`。只有声明 `ContextPolicy` 后才接受额外的 `context`。

- 根据声明在应用装配时确定严格的请求模型。未声明时直接用现有 `RunRequest`，声明后增加具体类型的可省略字段。显式 `null`、类型错误、未知字段或额外的身份、历史、工具权限字段返回 422。保留去首尾空白后 1 至 16000 字的输入约束。业务授权函数也处理缺省上下文，普通聊天允许省略。
- 业务模型只承载规范化对象标识，授权函数从可信请求身份或部署授权范围核对存在性、归属和访问权。对象无权或归属不符统一返回 403，授权依赖不可用返回 503。只保存模型按 JSON 导出的标识。请求头、用户令牌、权限快照、对象详情和页面整份数据都不入库。
- 成功受理仍为 202 和 `{session_id, run_id}`。未知或已删除的会话、运行返回 404，同会话并发返回 409 与 `active_run_id`。缺模型配置、数据库不可用或提交确认丢失沿用 503。最后一种情形先查历史确认，避免多次发问。
- `POST /api/runs/{rid}/retry` 沿用无请求体的调用方式，拒绝替换问题、会话和对象的字段。`GET /api/runs/{rid}` 与 `GET /api/sessions/{sid}` 的运行视图增加 `original_run_id`。受理事件继续只含公开输入与关联标识。统一用字段白名单输出，不把原始 `context` 加入历史或事件。

### 2. 运行与原始运行

保留 `framework/db/schema.py` 中 `agent_app.t_run` 的上下文和重试列。沿用内部数值行标识和外部字符串标识的区分。状态编码、活动运行唯一索引、会话的 `context_head_run_id` 和事件游标不变。

| 列 | 类型与空值 | 写入与读取 |
| --- | --- | --- |
| `business_context` | `JSONB NULL`，离线测试用现有 `json_type` | 普通聊天与旧数据为 SQL NULL。受理前校验引用能按字段名保存并原样恢复，重试在授权前还原为 `C`。执行时核对持久化值，复用本次授权的实例。字段演进由业务迁移保留旧对象的含义。 |
| `original_run_id` | `BIGINT NULL`，沿用 `row_id` | 首次提问以 NULL 代表自身。重试存 `source.original_run_id` 或 `source.id`。按同一会话解析 `COALESCE(original_run_id, id)` 对应的 `run_no`，对外始终提供字符串。 |
| `retry_of_run_id`、`base_run_id` | 现有列 | 分别指向被重试的那次尝试和本轮读取成功状态的起点。新问题的直接来源为空，起点取受理时的成功头。 |

沿用 `0002_audit_defaults` 后已发布的 `0003_run_context`，此次目录移动不追加修订。该修订从无直接来源的行开始，按会话递归沿 `retry_of_run_id` 向后回填已有重试链。验证每个可见的重试都能定位同一会话的根，遇到断链、环或跨会话引用时报出迁移阶段并回滚。已逻辑删除且可能正在分批清理的会话跳过，沿用启动清理。新增列不引入妨碍分批删除的外键。单运行查询补查根的公开标识，整会话查询复用已有行映射，`Store.execution` 将三个公开标识交给本轮。旧会话无需改写 SDK 状态。

### 3. 工具调用、审计与公开视图

继续使用现有审计日志和 `agent_app.log_session_event`，内部调用不另建面向用户的明细表。调用的身份与展示内容分开处理。

| 内容 | 生成和关联规则 |
| --- | --- |
| 调用身份 | 每次调用分配独立 `invocation_id`，关联 `run_id`。模型调用按 SDK 的 `(reply_id, tool_call_id)` 关联请求和结果，业务预查生成独立 `tool_call_id`，`reply_id=null`。名称只供展示。 |
| 分类 | `initiator=business/model` 表示由谁决定调用，`source=local/mcp` 表示工具来自哪里。由受控路径填写。拒绝未登记的名称时来源无法确定，记录未知，不能错标成本地执行。 |
| 审计 | 记录调用标识、发起方、来源、已知的服务与精确版本、工具名、阶段和结果。无请求参数、返回正文、凭据或异常原文。成功、失败、拒绝与结果未知分别记录。发出后断连、取消且无法证明结果，或进程退出只留下开始记录，按未知处理。 |
| 公开结果 | 沿用 `tool.started/output/finished`、文本和结构化 `output` 及既有工具 `status`。新记录增加 `initiator` 和 `invocation_id`。模型已有展示保持兼容。业务预查仅当 `summarize(result)` 显式返回允许公开的文本或 JSON 对象时展示该摘要。 |

模型端从 `TOOL_CALL_START` 取得关联信息，通过工具集、权限决策和 `TOOL_RESULT_*` 归并同一次调用。在进入执行前被拒绝也要可追溯，多个候选服务只描述一次拒绝。业务端从 `run.call_mcp` 开始记录，区分发送前失败和发送后未确认。工具执行状态独立于本轮成败，例如模型可对工具失败给出解释。

摘要在服务端只生成一次。`run.call_mcp` 仅向公开事件写入 `summarize` 明确返回的值。未配置、返回空值、抛错或无法序列化时不发布，记录脱敏诊断，禁止回退到原始结果。成功时把脱敏后的开始和完成事件按顺序提交，同一调用使用不同的 `source_entry_id`。私有记录不占公开序号。业务原始结果不写入 SDK 回复，模型输入也只用业务主动选出的字段。已交给模型的事实可能进入公开正文，需在交给模型前筛选。

`runtime/content.py`、`Runs.subscribe`、`public_run`、`encode_event` 和前端使用同一公开字段及身份规则。新记录按 `(run_id, invocation_id)` 归并，SDK 终稿用回复与工具调用标识映射回同一条模型记录。恢复游标时从已提交的开始事件补全身份。旧记录缺少新增字段时沿用原配对规则，无法唯一归属的分开展示。排除业务预查参与旧数据的单回复推断，避免被后续模型结果覆盖。

### 4. 独立业务迁移

对应[数据与迁移](spec.md#数据与迁移)。`BusinessSchema(name, metadata, versions, grants)` 声明一个可选的业务域。`metadata` 为带 schema 的 SQLAlchemy 元数据，`versions` 为业务包内的 Alembic 修订目录，`grants` 按表列出所需 CRUD 子集和需取号的列。名称限合法、非保留、无冲突的数据库标识符，校验表归属及列名，权限按枚举生成，标识符由方言引用。请求和环境中的任意 SQL 片段不得进入声明。

| schema | 修订来源 | 所有权 |
| --- | --- | --- |
| `agentscope` | 当前 SDK 安装包 | 保持 SDK 表、连接 `search_path` 和所需权限。 |
| `agent_app` | `backend/app/framework/db/alembic/versions/` | 模板独立追加修订，管理会话、运行和公开事件。 |
| 声明的业务域 | `backend/app/business/db/versions/` | 有声明才加载。管理员先准备 schema、所有者及使用权，业务团队管理领域表及迁移。 |

各自拥有 `<schema>.alembic_version` 和唯一迁移头。复用 `framework/db/alembic/env.py`，每次只设置当前修订目录和版本表 schema。业务 DDL 和 SQL 显式限定 schema，不改变 SDK 的默认搜索路径。业务数据以公开运行标识做关联，删除会话时不级联删除业务记录。

## 关键流程

### 1. 首问、追问和重试

1. HTTP 校验请求。新问题用本次提交的对象。重试先按应用归属和会话可见性读取来源运行的不可变输入、对象引用和关联标识，按业务模型还原。历史引用无法解释时拒绝重试并提示需要适配，禁止改用当前页面对象。旧的无对象问题仍按普通聊天处理。
2. 已声明上下文时调用授权函数。远端鉴权等待放在会话锁外，失败不创建会话或运行，也不派发执行请求。受理后到实际读写之间若授权可能变化，业务读写端仍要检查当前权限。MCP 工具权限独立复核。
3. `Store._admit` 在短事务内锁定会话，重试时重读同一来源并核对仍可见及对象未变，检查活动运行。由锁内记录决定输入、起点和直接来源，创建本轮及 `run.accepted`。提交后才派发并返回 202。继续沿用提交确认丢失时的核对和中断路径。
4. `Store.execution` 只读取起点的 `success_state`。SDK 会话可能留有最近一次失败尝试的临时状态，每轮入队前都用所选状态重建，起点为空时用全新 `AgentState`。输入只排队一次，SDK 回复和工具事件均关联同一次尝试。

以下用 A、B、C 表示三次成功提问。默认聊天无需上下文。若按需启用了上下文，重试仍读取来源运行保存的引用。

| 操作 | 新运行 | 对话起点 | 直接来源 | 原始运行 | 结束后的成功头 |
| --- | --- | --- | --- | --- | --- |
| 首问 | A | 空 | 空 | A | A |
| 提问 | B | A | 空 | B | B |
| 追问 | C | B | 空 | C | C |
| 重做 B，必要步骤失败 | B1 | A | B | B | C |
| 重试 B1，成功 | B2 | A | B1 | B | B2 |
| 手动再发同样文字，成功 | D | B2 | 空 | D | D |

若重试 B 时原引用的权限已撤销，在受理前拒绝，C 仍是成功头。会话关联只影响接续，不改变共享历史的可见范围。

### 2. 从流式回答到业务成功

对应[运行成败、重试和业务写入](spec.md#运行成败重试和业务写入)及 [ADR 0006](../../docs/adr/0006-stream-before-persistence.md)。

```mermaid
flowchart TD
    A[运行已受理] --> B[可选预查与原生推理]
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

- `AgentService.execute` 检查 SDK 工作者返回值、`Attempt.failure`、各回复结束原因和已持久化状态。按回复、文本块顺序从已保存消息取出与历史一致的正文，交给 `after_saved`。无有效回复、截断、取消或状态保存未确认时跳过收尾回调。预查缓存仅在本轮复用。
- `after_saved` 在 SDK 工作者之外、释放本轮能力之前等待一次，计入 `Runs.execute` 现有 90 秒执行预算。回调期间运行仍为 `running`，正文可读。必要步骤成功或无需执行才允许完成。业务可捕获可选步骤的异常。必要步骤失败可抛出 `BusinessFailure` 的子类，由类属性声明固定的 `code` 和 `public_message`。网页和 HTTP 采用同一公开错误，未识别异常显示通用失败。原始异常、外部响应和凭据不回显。
- 受理、工具事件与终态仍须先提交再发布。正文沿用当前写入路径，兼容 ADR 0006 允许的先展示后批量保存。若有待写正文，正常完成、停止或失败都先排空，再提交终态。异常退出只恢复已保存内容，末段正文可能缺失。本次拆分不另行实现正文缓冲队列。
- `Store.finish` 在原会话锁内先返回已有终态。正常收尾时如已提交 `stopping` 则结束为 `stopped`，清除候选成功状态和不匹配的错误。仅 `completed` 在同一事务中写入 `success_state`、推进 `context_head_run_id` 并记录 `run.ended`。数据库临时不可用时，`Runs.finish` 只重试这一事务，不重新调用模型、工具或收尾回调。若成功已先提交，后到的停止返回原终态。
- `Runs.stop` 先持久化指定运行的停止请求，再置位该运行的停止信号。队列等待和推理沿用现有定向中止。为可等待的预查和收尾回调保留当前任务引用，登记前后检查停止，取消后等待其退出。区分用户停止、执行超时和服务关闭。关闭或重启恢复仍未确认结束的记录为 `interrupted`，包括未结束的 `stopping`。不自动续跑，不影响其他会话。
- 外部写入和模板终态可能先后提交。需要查重时，使用者可将 `original_run_id` 与自有操作标识组合，并用 `run_id` 区分尝试。写入已成功但确认丢失时，由调用方核对、复用或补偿。模板只提供关联信息，无法保证外部写入只发生一次。

### 3. 会话切换与恢复

会话关联表由应用根部的 `ChatProvider` 持有。每个键记录已选 `session_id`、待受理的请求标识和选择代次，业务上下文取自当前页面。全局模式固定一个键，按对象模式使用宿主传入的稳定键，每次新建模式在进入对象时生成新键。只有首次发送才创建会话，打开或收起侧栏不会换键。

1. 发送时捕获键、代次、会话和已序列化的上下文。相同键受理中禁用重复发送。202 即使迟到也只绑定原键的同一代，不能覆盖后来手动选择的会话。已切页或侧栏已卸载时仍记住原关联。只有当前完整页的首次受理可替换地址。
2. 切换关联键后，按对象模式取消旧的快照读取、订阅和计时器，清理当前视图的草稿、详情和滚动定位。按会话、运行和订阅代次过滤迟到的结果。全局模式仍显示同一历史，新问题带当前可选引用，用户点 B 的重试只发 B 的运行标识。
3. 收起只断开视图订阅。重开按原会话取快照，从 `cursor` 续订，沿用 `Last-Event-ID`、`reset`、序号缺口重取和 `run.ended` 拉取终稿。显式停止才请求 `POST /api/runs/{rid}/stop`。收到删除事件或 404 后清除失效关联，提示用户新建。
4. 完整页刷新依靠直达链接。默认嵌入关联保留在当前应用实例内，跨整页刷新需要宿主保存并回传 `sessionId`，仍可从共享历史找回。关联表不保存业务快照或权限，重新打开、切换和刷新均不回写已受理的运行。

### 4. 单 Agent 与多 Agent 走查

这是用户故事 28 的设计评审材料。以同一请求、相同服务身份和同一会话 为例。

| 检查点 | 单 Agent | 多 Agent 分工 |
| --- | --- | --- |
| 提问 | 一个 `POST /api/runs`，助手执行后回答。 | 同一个请求交给主 Agent。本轮内部可分工处理经筛选的输入，主 Agent 汇总。客户端无需指定角色。 |
| 工具与输出 | 通过本轮工具集查询，沿一个回复流输出。 | 内部角色复用本轮约束，模型选择仍走模型授权。内部输出只作为汇总输入，主 Agent 独占对外回复流和 SDK 会话状态。 |
| 停止 | 对返回的 `run_id` 停止，取消本轮工作。 | 主 Agent 在本轮任务组中等待子任务，停止传播到子任务并等待退出。迟到结果不得另发终态。 |
| 查询与重试 | 按同一 `session_id`、`run_id` 查历史与结果。 | 仍只出现一条运行和一个成功起点，必要步骤由主流程统一确认。重试只增加一条新的对外运行。 |

两列都使用相同的 HTTP 契约、停止目标和历史投影。评审只核对接口是否容纳这种协作，调度、子任务持久化和协作管理留在[范围之外](spec.md#out-of-scope)。

### 5. 数据库启动和已有数据

1. `framework/db/startup.py` 让应用启动和独立迁移命令共用声明、连接与同库检查。无业务声明时仍只处理两个现有 schema。有声明时按 SDK、模板、业务的顺序处理，执行 DDL 前校验业务 schema 已由管理员创建并授权。
2. `framework/db/migrations.py` 以同一迁移连接在现有 `MIGRATION_LOCK` 事务中串行升级。提前检查各目录只有一个头，记录迁移前已存在的受管对象。任何修订报错回滚事务，业务修订不得自行提交或重置其他版本表。
3. `framework/db/permissions.py` 汇总各自的表、序列和版本表权限。沿用正式环境迁移与运行身份分离的约定。仅为本次新建的受管对象补齐声明权限，版本表只读，不因重复启动恢复已撤销的授权。检查多余权限时限于声明的受管对象，保留现有继承权限异常处理。
4. 迁移事务提交后再用运行连接检查各 schema 的版本、表、`USAGE`、所需读写和序列权限。失败时指出 schema、阶段、对象和安全错误分类，终止启动或让命令非零退出。此时已提交的迁移仍在，修复权限后复验。未就绪前不开放业务写入。
5. 旧项目若已在 `agent_app` 维护领域表，先核对已部署修订、表和引用关系。升级前备份，在副本演练一次性衔接修订，将业务表及所需依赖迁入业务域，核验行数、关联、序列、权限和数据内容。旧私有迁移头须先通过经审查的衔接路径收敛到可识别的模板基线，再启用独立历史。禁止通过改写已发布修订、直接改版本号或重建库跳过数据迁移。具体脚本取决于旧库清单。

### 6. 初始化、升级和发布

在 [template.py](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/template.py) 保留现有三个命令和[发布流程](../../docs/releases/README.md)。保护必须发生在 Git 合并之前，单纯检查冲突无法阻止无冲突的自动覆盖。

1. `init` 沿用初始提交树与正式标签核对，设置 `created_from` 和 `baseline`。已存在清单时拒绝再次初始化，业务文件不变。模板日常回归直接运行初始树中的应用。
2. `upgrade` 沿用干净升级分支、无待处理升级、版本递增、正式标签及祖先关系检查。继续保护 `application.json`、环境文件和会阻挡合并的本地文件。按路径段匹配五个目录，校验大小写别名、父路径文件冲突和符号链接。无法保证保护时在改工作区前退出。
3. 以当前业务提交为准，用独立临时 Git 索引分别构造旧基线和新标签的合并输入。两棵树都去掉受保护子树，再填入当前业务提交中相同路径的条目，保留文件模式和删除状态。这样三个输入在业务目录完全一致。使用显式合并基线，关闭重命名推断，跨目录移动按路径处理。模板侧对保护区的新增、修改、删除和改名只列入适配报告。临时输入只供本次三方合并使用，实际基线和目标始终指向原正式标签。清理临时索引，不把上游提交接入业务分支历史。
4. 合并前后对比保护区文件集合、内容和模式，包括上游新增文件与本地忽略文件同名的情况。冲突仅由团队在保护区外处理。团队可主动修改业务代码适配新接口，审查共享依赖、锁文件、部署配置的差异。团队验证通过后再执行 `finish`。命令核对原分支、开始提交、旧基线、目标声明和未解决冲突，只前移 `baseline`，不替代回归验证。单独摘取修复不执行 `finish`。
5. **首次跨越拆分版本。** 已部署的旧脚本没有目录保护。发布说明要先指导团队单独采纳已审查的升级脚本，保留旧基线，再执行整版升级。旧基线没有业务目录时，由团队从目标标签选取缺失的最小入口，逐项迁入旧提示词、本地工具注册、展示配置、路由和数据修订。保留原清单名、主体与 Agent 标识，验证旧链接能读、旧会话能追问。以后每版说明标明接口变化、手动适配步骤和兼容性影响。
6. [release.py](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/release.py) 继续从已提交的业务版本构建一个镜像。[Dockerfile](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/Dockerfile) 和 [.dockerignore](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/.dockerignore) 已覆盖 `backend/app`、`frontend/src` 及 `frontend/public`。现有构建白名单排除了 `frontend/scripts/`。把依赖检查接入 `npm run build` 时，同步只放行该目录下的 `check-imports.mjs` 及必要父目录。镜像构建阶段检查实际交付的源码，测试目录的依赖检查在完整仓库执行。运行镜像只复制前端构建产物。默认提示词随助手包、模板修订随框架包、可选业务修订随业务包进入镜像，前端资源进入静态产物。示例与测试不进入运行镜像。通过 Compose 和 `GET /api/health` 核对 `app`、`version`、`template_version`。部署前核对数据库与回滚镜像的兼容性。

## 测试设计

### 测试接缝与正式入口

按[验收入口](spec.md#验收入口)在隔离的派生仓库中使用同一个聊天助手。先按默认配置通过正式前端和 `app.main:app` 双向问答，再用公开接口逐项启用临时配置。按 `session_id`、`run_id` 和调用标识比对网页、快照、SSE、审计、端点收件记录和持久化结果。默认路径和按需路径都不加载示例。

初始化与隔离验证分开准备。`init` 会比对根提交与模板标签，先使用匹配的初始树完成初始化，再用不含示例的隔离副本验证运行和构建。需要覆盖无示例的初始化及升级时，用同样不含示例的本地测试标签与初始树，保留标签核对规则。

| 验证范围 | 使用的输入和观察方式 |
| --- | --- |
| 默认交付 | 在不含根目录及子项目示例的干净副本验证，不删除工作区文件。只配置模型和数据库，确认首页、旧链接、续问、停止、重试和重启恢复。模型工具为空，只有两个基础 schema。 |
| 原生扩展 | 用中性测试函数和可暂停的模型、Nacos、MCP 替身，分别注入 `AgentData`、原生中间件、子类、工具、公开摘要与必要步骤。至少一条用例经普通 `application` 声明和正式服务启动，覆盖模型调用、工具详情和回放。 |
| 可选上下文和持久化 | 测试为同一助手临时指定不透明标识、授权回调、相对路由和表声明，验证原引用重试、撤权、短事务及独立迁移。用测试记录核对重复尝试和写入确认，无需外部业务系统。 |
| 三种入口 | 默认首页和会话链接直接验证。由测试宿主使用公开导出挂载同一助手的侧栏或面板，以不同键控制选择，在真实浏览器中操作。覆盖慢受理、乱序回放和工具展示。生产代码不增加专用路由、测试开关或假数据。 |
| 数据和重启 | SQLite 用于离线回放。真实迁移锁、权限、旧修订和重启使用已获准的 PostgreSQL 测试库，核对修订版本、会话和成功起点。 |

#### 测试目录

```text
backend/tests/
├── browser_service.py                  Playwright 后端和可控模型
├── check_restart.py                    多阶段进程中断与恢复
├── support/
│   ├── __init__.py
│   ├── http_fixture.py                 HTTP 测试库
│   ├── store_fixture.py                会话与运行数据
│   ├── runs.py                         with_model、model_stream、wait_run、replay
│   ├── mcp.py                          注册中心、端点、目录测试工厂
│   └── migrations.py                   迁移链辅助函数
├── framework/
│   ├── __init__.py
│   ├── test_imports.py                 Python 静态依赖检查
│   └── test_*.py                       所有通用回归，含业务扩展契约
└── business/                           可选，业务自有用例，带 __init__.py
frontend/tests/
├── framework/
│   ├── chat.spec.ts                    浏览器端到端
│   ├── contract.spec.ts                请求、事件和交互契约
│   ├── embedded.spec.ts                三种入口、会话绑定与工具展示
│   ├── host.config.ts、host.html、host.tsx  独立的浏览器测试宿主
│   ├── imports.mjs                     前端依赖规则回归
│   └── teardown.ts                     回收浏览器测试会话
└── business/                           可选，业务自有用例
```

`test_runs.py` 和 `test_extensions.py` 现有的 `examples.clock` 引用换成测试内的中性函数。把 `test_runs.py`、`test_mcp_acceptance.py` 等文件中被其他用例复用的辅助函数移入 `support/`。现有验证上下文、路由和数据声明的 `test_business_*.py` 属于框架契约测试。受保护目录只放派生项目自己的测试。 同步调整 `browser_service.py`、`check_restart.py` 和测试补丁对旧站点、存储、Agent 服务和夹具的引用，保持两个进程入口的原命令有效。

#### 依赖检查

- 后端在 `test_imports.py` 使用标准库 AST，前端在 `scripts/check-imports.mjs` 使用工程已有的 TypeScript 解析器，接入 `npm run build`。解析相对路径、别名和转导出，类型导入同样检查。以文件和目标模块报告违规，不能只匹配目录名字符串。
- 正向用例覆盖装配入口、公开导出、历史修订、测试支持包。反向用例覆盖框架导入业务、运行层导入具体框架或第三方库、业务直连框架内部、前端通用层反向依赖 Chat、业务测试导入框架用例、模板引用示例。使用内存片段或测试夹具验证检查器能报错。
- 保留 `unittest discover`、Playwright 和重启脚本入口。`test:contract` 指向 `tests/framework/contract.spec.ts`，普通端到端运行继续发现 `tests/business/`。检查迁移前后收集到的测试，防止只因遗漏用例而通过。
- 派生应用若曾导入测试文件或非公开实现，升级说明列明公开替代入口，由应用维护者自行适配。检查器不得改写受保护目录。

### 验收对应表

沿用[原验收清单](spec.md#验收清单)的编号以供追溯。下表给出同一聊天助手的回归观察点，按需扩展使用中性测试配置。原有通过记录见工单 01–16，本轮完成情况以[分层验收](spec.md#分层验收)和工单 17–22 为准。

| 编号 | 验收项 | 故事 | 主要设计落点 | 应观察的证据 |
| --- | --- | --- | --- | --- |
| 01 | 默认聊天助手 | 1、3、4 | 模块 1、3，流程 6 | 模板和独立仓库用网页首问、API 续问，模型工具为空，不含示例，第二次初始化保留定制。 |
| 02 | 基础定制 | 2、6 | 模块 3、4 | 只改业务目录，用模型收件记录和网页核对提示词、本地工具、欢迎内容、推荐问题和结果。 |
| 03 | 升级保护 | 5、25 | 模块 1，流程 6 | 在两个连续目标版覆盖业务增删改名、共享文件冲突、忽略文件碰撞和旧脚本过渡。比较保护目录清单、内容、模式、`created_from` 和 `finish` 前后的基线。 |
| 04 | 正式镜像 | 27 | 流程 5、6 | 聊天助手镜像通过 Compose 启动。核对提示词、同源页面、接口、修订、健康版本和真实模型的连续两问。 |
| 05 | 多 Agent 协作边界 | 28 | 流程 4 | 逐列检查输入、工具、回复、停止、查询和重试。记录评审结论，不要求实现调度器。 |
| 06 | 原生中间件 | 7、9 | 模块 3、4 | 预查一次，连续两次推理均见允许的状态，另一会话没有该标记，模型只能选择获准工具。 |
| 07 | 原生 Agent 子类 | 8 | 模块 4，流程 2 | 让子类生成可辨识的流式内容，核对默认工具未回流，定向停止、重试、刷新和追问可用。 |
| 08 | 分开授权和撤权 | 9、19 | 模块 4 | 覆盖省略、空列表、超集、重名、伪造名称和越权对象。分别撤销模型与双方权限，对比发送前后实际请求次数及重连行为。 |
| 09 | 内部调用与公开摘要 | 10、11 | 数据 3 | 在预查中置入私有标记。分别关闭、开启、破坏摘要函数，检查模型输入、审计、SSE、重连、历史和详情无越界内容或游标缺口。 |
| 10 | 工具详情 | 10、11 | 模块 5，数据 3 | 本地与远端同名、交错、跨回复复用调用 ID、旧记录缺标识、拒绝和中断时逐项对照。刷新前后定制和通用展示一致。 |
| 11 | 交互原型 | 12、13、14、17 | 模块 5，流程 3 | 涉及 UI 变化时先直接打开 HTML，走查完整页、宽屏窄容器、键盘焦点、侧栏收起重开、切换会话和查看详情。 |
| 12 | 应用首页与三种对话入口 | 12、13、14 | 模块 1、5 | 直接访问并刷新聊天首页和会话链接，用测试宿主核对按需路由。三种入口都能发送、续问、读流、停止、重试和看详情，嵌入时地址、标题和页面位置不变。 |
| 13 | 会话关联 | 16、17 | 流程 3 | 三种键策略分别切换键 X、Y、X。让首问 202 或回答迟到，收起再开，核对关联、请求次数和正文归属。 |
| 14 | 兼容与恢复 | 13、18 | 数据 1，流程 1、3 | 旧客户端双向续问，检查 422、409、删除后 404、错误游标、重连、刷新和共享历史。 |
| 15 | 可选上下文校验 | 15、19 | 数据 1，流程 1 | 不传上下文可聊天。启用声明后校验引用，错类型、未知字段、归属不符、无权及授权不可用时不受理。 |
| 16 | 历史对象与当前权限 | 15、20 | 流程 1 | 切换引用后重试，核对只用原引用。撤权或试图替换对象后无新运行或工具调用。 |
| 17 | 必要和可选步骤 | 7、21、22 | 模块 4，流程 2 | 暂停必要步骤时正文可读且尚未成功。覆盖必要步骤成功、失败、超时、可选失败及回复结束后中间件抛错，核对错误文案和成功头。 |
| 18 | 成功起点与中断 | 20、23 | 流程 1、2 | 重做 B 检查模型从 A 接续。收尾时停止、终态提交竞争及重启后均核对实际成功头、可恢复正文和未重放的工具记录。 |
| 19 | 连续重试与幂等 | 24 | 数据 2，流程 1、2 | 测试回调写入后失败，连续重试两次，核对运行链和按原始运行去重的记录。重试终态事务不再调用回调，手动同文新问更换原始运行。 |
| 20 | 按需启用业务数据 | 25、26 | 数据 4，流程 5 | 无声明只出现两个 schema。有声明时核对管理员准备、独立迁移与启动的各自版本和重复启动后的测试数据。 |
| 21 | 独立升级与权限 | 25、26 | 数据 2、4，流程 5 | 分别追加两条迁移历史，验证旧重试链、会话和测试数据。缺权限、重复迁移头或修订失败时命令失败，未就绪的应用不能写入。 |

### 回归入口

| 工作目录 | 实施阶段的验证方式 |
| --- | --- |
| 仓库根目录 | `python -m unittest discover -s scripts/tests`。扩展 [test_lifecycle.py](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/test_lifecycle.py)，在独立仓库使用 `python scripts/template.py init chat-assistant 0.1.0`、`python scripts/template.py upgrade <目标标签>` 和 `python scripts/template.py finish`。 |
| `backend/` | `uv run --locked python -m unittest discover -s tests`。扩展运行、原生 SDK、MCP、存储和迁移用例。`uv run --locked python tests/check_restart.py` 验证中断恢复。获准测试库另跑 `uv run --locked python -m app.migrate` 和 PostgreSQL 恢复用例。 |
| `frontend/` | `npm run build`、`npm run test:contract`、`npm run test:e2e`。核对类型、构建、依赖规则、三种聊天入口与扩展后的正式入口。 |
| 已获准联调环境 | 按 [README](../../README.md) 验证单镜像部署、真实模型和追问。涉及真实环境绑定变更时，从 Nacos 页面发布并核对同一进程的调用记录。 |

## 实施顺序

工单 17–22 的内容与直接依赖已于 2026-12-15 确认。先让现有入口在没有示例时独立工作，再按路径替换内部实现。各步都保留可运行的正式入口和现有回归。迁移期间需要的内部转发在最后一项清理，公开兼容入口长期保留。

| 工单 | 直接依赖 | 可独立核对的结果 |
| --- | --- | --- |
| [17 默认聊天助手独立运行](issues/17-chat-without-examples.md) | 无 | 正式助手可启动，无示例时问答和通用测试可运行。 |
| [18 独立迁移与旧会话](issues/18-storage-migration.md) | 17 | 独立命令与 Web 共用迁移，旧会话可读可续。 |
| [19 运行协调与恢复](issues/19-run-lifecycle.md) | 18 | 运行契约可用替身独立验证，实际问答可停止、重试和恢复。 |
| [20 原生 Agent 与工具接入](issues/20-native-agent-tools.md) | 19 | 同一助手支持原生扩展、受控工具和可选数据能力。 |
| [21 三种聊天入口](issues/21-chat-entry-points.md) | 17 | 完整页、侧栏、内嵌在同一套会话协议上可用，可与 18–20 并行。 |
| [22 分层检查与升级交付](issues/22-layered-delivery.md) | 20、21 | 分层检查、受保护升级和正式镜像回归通过。 |

## 实施前核对

| 事项 | 核对时点 |
| --- | --- |
| 存量数据 | 已有私有修订的派生应用升级前，核对修订头、对象依赖及回填耗时，再确定衔接方案。 |
| 验收环境 | 联调前核对获准使用的 PostgreSQL、模型、Nacos、MCP 和 Compose 环境，未执行项明确记录原因。 |

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-14 | 首版，提交设计评审 | 明确业务开发入口、运行成败与重试、对话复用、升级保护、独立迁移和验收方法。 |
| 2026-12-15 | 确认前后端分层、公开导入、测试和工单 17–22 | 默认交付与验收统一使用通用聊天助手。示例另议，保留既有验收记录。 |
| 2026-12-15 | 按合入版本同步默认声明、测试目录和启动校验 | 默认助手保留两个推荐问题。前端使用独立的测试宿主。启动时按 SDK 生成的必填参数及全部参数分别检查本地函数的关键字绑定，不执行工具。 |
