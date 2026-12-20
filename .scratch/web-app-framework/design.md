# Agent 服务模板第一阶段前后端设计

规格：[Web 对话与 Agent Service](spec.md)　｜　[现行原型与打开方式](spec.md#further-notes)　｜　[术语](../../docs/GLOSSARY.md)

评审状态：2026-12-11 已确认按本设计实施。网页和 HTTP API 是当前 Agent 模板的两个对等入口，任一入口均可创建会话、查看历史和继续提问。后端按 `session_id` 组织运行记录并恢复上下文。每轮由哪个入口发起，都归入同一会话历史。

## 模块与接口

### 部署与模块职责

一个 Uvicorn worker 同源提供 Web 静态资源和模板 HTTP API。FastAPI 的 lifespan 启动 PostgreSQL 连接、Nacos Catalog、AgentScope Agent Service 和运行事件处理；完成启动恢复后开放写请求。Agent Service 在本进程内使用，模板仅公开下表中的业务路由。固定内部主体和 Agent 由应用环境确定。浏览器无需传身份、模型、Agent ID 或历史消息。

首期按部署共享会话。页面面向当前 Agent 模板，员工认证、按用户隔离历史、Agent 切换和模型选择均在首期范围之外。

| 模块（拟落点） | 对外职责 | 由模块内部负责 |
| --- | --- | --- |
| 应用入口（`backend/app/main.py`） | 校验请求、返回状态码，提供健康、应用信息、会话、运行和 SSE 路由 | 沿用静态站点挂载，先注册 API；启动和关闭时显式进入、退出内嵌 Agent Service 的 lifespan。静态回退保持未知 API 返回 404 |
| 会话与运行（`backend/app/runs.py`、`store.py`） | 受理新输入、重试、停止，以及查询、删除和订阅 | 分配 ID，按会话串行受理命令，保存状态与事件，选择续问上下文。HTTP 调用者只需理解会话和运行 |
| AgentScope 适配（`backend/app/agent.py`） | 按已受理的运行派发、收集事件、完成后返回可恢复状态、中断指定尝试 | 封装 2.0.12 的队列项、消息、回复 ID、模型构造、工具装配及 Task 生命周期。SDK 的版本相关调用集中在这里 |
| 工具目录（`backend/app/tools/`） | 按 `run_id` 取得本次可调用的工具集，另提供可公开的工具名称与说明 | 复用 `Catalog.for_run`、`RunTools` 和现有 Nacos/MCP 发送前复核；本地注册支持零至多个 Python 函数 |
| 页面（`frontend/src/`） | 欢迎、会话栏、对话、运行详情、移动端抽屉 | 拆开当前 `main.tsx` 中的布局、运行状态和输入交互。`run.ts` 改为创建、查询与订阅客户端；页面组件不拼装模型消息 |
| 业务扩展 | 替换应用标识、欢迎内容、推荐问题和详情展示 | 后端返回安全的公开配置。前端按已注册的工具或结果类型选择详情组件，未知类型使用内置的文本或结构化数据显示 |

### 模板 HTTP API

| 方法与路径 | 请求、响应与约束 |
| --- | --- |
| `GET /api/health`、`GET /api/app` | 沿用健康接口已有应用、版本和模型配置字段。应用信息返回展示名称、欢迎语、推荐问题、可展示工具。零工具返回空列表。凭据、内部工作区路径和模型连接信息没有公开字段 |
| `POST /api/runs` | JSON 仅含必填字符串 `input` 和可选非空字符串 `session_id`。沿用用户输入去首尾空白、长度 1–16000 的约束。省略会话 ID 即新建；提供 ID 只在现有会话中运行。返回 `202 {"session_id":"S1","run_id":"R1"}`。客户端取得 ID 后查询结果或订阅会话 |
| `GET /api/sessions` | 按最近活动列出当前应用的可见会话，含 ID、标题、更新时间、活动运行 ID。新会话默认取首个问题的简短标题。页面点“新对话”先打开空白草稿，首次提交才建服务端记录 |
| `GET /api/sessions/{sid}` | 返回一致的会话快照，含会话摘要、按受理顺序排列的运行和工具结果、`active_run_id`、`context_head_run_id`、`cursor`。刷新和跨入口打开会话共用此接口 |
| `GET /api/runs/{rid}` | 返回该次输入、状态、当前已保存回答、错误、各工具结果、重试来源及会话 ID。请求期间处于活动状态也可读取 |
| `GET /api/sessions/{sid}/events?after=…` | 返回会话级 SSE，连接可跨多轮；首连使用会话快照的游标，后续可带 `Last-Event-ID`。每个业务事件有事件 ID，运行事件含 `session_id`、`run_id`。心跳用 SSE 注释 |
| `POST /api/runs/{rid}/stop` | 仅作用于该尝试。首次受理或正在停止返回 202；已终止返回 200 和既有终态。以最终快照或终态事件确定实际结果 |
| `POST /api/runs/{rid}/retry` | 用原问题、原上下文起点创建新运行，返回 202 和两个 ID。失败后的“重试”和成功后的“重新生成”共用此操作 |
| `DELETE /api/sessions/{sid}` | 确认删除当前部署的共享历史。成功返回 204。任一运行尚未结束返回 409。删除后会话、所属运行和订阅均不可再查询 |

校验失败返回 422，包括只传 `messages`、混传 `input` 与 `messages`、未知字段或非字符串输入；不产生会话和运行。目标不存在或不属本应用返回 404，同会话已有活动运行时返回 409，并告知活动运行 ID。数据库不可写或模型未配置时，受理前返回 503。提交确认丢失时返回 503，按本次运行 ID 等待原事务结束，已落库的运行标为中断，无记录则结束核对。连接数耗尽（53300）时仅重试终态写入。受理后发生的错误写入对应运行，提供安全的错误原因和 `run_id` 供定位。

**调用方迁移。** 本次为替换契约。现有页面、HTTP 测试、README 和联调脚本同步迁移。原先通过 POST 等待最终 JSON 的调用方改为查询运行；原先在 POST 响应体消费 SSE 的改为订阅会话。传入的文本 `input` 是唯一的新用户输入。断线时客户端恢复读取；自动重复 POST 可能另建一次运行。

### 官方 Web UI 的调用路径与模板分工

| 用户动作 | 官方 Web UI 与 Agent Service 2.0.12 | 模板补充的行为 |
| --- | --- | --- |
| 新建、打开、追问 | `POST /sessions/` 创建会话。已有会话先读 `GET /sessions/{sid}/messages`，取得消息、`is_running` 和 `event_cursor`。发送时 `POST /chat/` 仅提交 Agent、会话 ID 和本轮 `UserMsg`，普通输入返回 `queue_item_id`。 | 固定 Agent 和内部主体，接受 `input` 及可选 `session_id`。受理时就提供可跨重启查询的 `run_id`，同会话已有活动运行时返回 409。 |
| 流式回答、工具和历史 | 页面带游标订阅 `GET /sessions/{sid}/stream`。SDK 发布会话事件，收尾时持久化回复及其中的工具内容块，再更新会话当前状态。 | 沿用“先读历史，再接事件”的流程。模板按运行关联 SDK 消息，将持久化后的增量发布到对外 SSE，游标可跨应用进程重启。 |
| 停止、删除、重试 | 官方停止以会话为目标。官方删除可先取消该会话的活动执行。SDK 的 SQL 存储在会话行更新当前 `AgentState`。 | 停止前锁定具体运行；只允许删除没有活动运行的会话。为旧轮重试保留每次成功时的状态版本，并记录哪一次成功结果供下轮使用。 |

[官方会话客户端](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/examples/web_ui/frontend/src/api/session.ts) · [页面发送及历史恢复](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/examples/web_ui/frontend/src/hooks/useMessages.ts) · [官方删除和中断](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_router/_session.py) · [SDK 状态写入](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/storage/_sql/_storage.py#L1288-L1307)

### Agent Service 如何接入

1. 用 `create_app` 组合 `AsyncSQLAlchemyStorage`、`InMemoryMessageBus` 和本地工作区管理器。内嵌应用的管理路由不挂载到外网。按应用与环境配置稳定的内部主体、Agent 标识及工作区目录，幂等准备 Agent 配置和模型凭据引用。关闭首期用不到的调度、渠道、索引 worker 与工具后台卸载，显式给会话标题以免额外模型请求。[服务工厂](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_app.py) · [生命周期](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_lifespan.py)
2. 后端生成本次用户消息 ID，在受理事务中与运行绑定，随后使用官方普通聊天输入队列派发。队列项 ID 由 SDK 生成；队列受理返回与 `chat_input_started` 事件都可按输入消息 ID 关联，任一先到均安全。每次收到 `ReplyStartEvent`，将 `reply_id` 按出现顺序绑定到同一运行，一次运行可能产生多条回复。事件订阅者不会触发第二次派发。[输入队列](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_manager/_chat_input_queue.py)
3. 注入进程内总线适配器。官方 `publish_session_event` 先写内存日志，再调用 `bus.publish`。在会话事件的 publish 接口按“本次服务启动标识、会话 ID、`_entry_id`”去重，其他总线操作照常转发。内存序号可能在重启后从头分配。按次序保存输入受理、回复开始、文本增量、工具结果和结束原因；增量可合并为小批，状态改变前先提交已有增量。记录成功后才向页面发送。适配器也处理 `chat_input_failed`、队列取消和回复开始前的异常。[会话事件发布点](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_bus_ops.py)
4. 使用 `extra_credentials` 注册模板的模型凭据引用类型，数据库仅保存引用和非敏感配置。其模型类从后端环境解析 OpenAI 兼容端点和密钥，复用 `CheckedOpenAIChatModel` 的超时与流截断检测；适配官方模型构造参数并在请求生命周期内正确关闭所建客户端。模型或 SDK 的实际终止原因参与运行终态判断。[模型解析](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_model.py) · [现有模型接入](https://github.com/VictorW-peng/agent-service-template/blob/b861ae7b2a85d5d279ecb0d5215518d470dfa084/backend/app/agent.py)
5. 官方 `extra_agent_tools` 追加工具，单用这个钩子无法实现默认零工具。利用异步 `extra_agent_middlewares` 工厂按活动会话取得 `run_id` 和 `RunTools`，以当前调用专用对象交给 `custom_agent_cls`。自定义 Agent 在构造时取出并移除该传递对象，以本轮的 `RunToolkit` 替换官方预装的工具集，同时保留服务注入的模型、会话状态和所需中间件。关闭 `compression_tool_enabled`；只接受普通文本输入，不注册客户端工具。找不到本轮绑定时该次运行失败。验收以实际发往模型的工具定义为准。[Agent 装配](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_chat.py) · [内建工具](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_toolkit.py)
6. 将当前目录中写死的单个本地函数改成显式注册集合，默认空。可删除的 Python 示例放在示例目录，由派生项目主动引入。模型提示词、错误处理、工具标签和欢迎页移除时间工具专属分支。多个本地工具重名需在注册时报告；本地与远端同名沿用现行规约，本地名称保留、冲突远端不向模型发布。模型调用与业务代码直调继续遵守各自授权，已有端点定义校验和发送前撤权复核复用原实现。[现有 Catalog](https://github.com/VictorW-peng/agent-service-template/blob/b861ae7b2a85d5d279ecb0d5215518d470dfa084/backend/app/tools/catalog.py) · [Nacos 订阅约定](../../docs/adr/0003-nacos-sdk-subscriptions.md)

## 数据结构

### PostgreSQL 服务、连接与迁移

部署复用用户提供的外部 PostgreSQL 测试库，Compose 运行单个应用进程。按公司规范使用 PostgreSQL 14 及以上、UTF8、`TIMESTAMPTZ` 和 `Asia/Shanghai` 会话时区。数据库按业务线、系统、环境命名，例如 `ai_agent_test`。一个环境使用一个数据库，其中 `agentscope` 存放 SDK 对象，`agent_app` 存放模板对象。[PostgreSQL 数据库设计规范 v1.1](../../../../app-service-platform/standards/database/postgresql-database-standard-v1.1.md)

| 部署环节 | 设计约定 |
| --- | --- |
| 配置 | 用户在仓库根目录的 `.env` 填写 `POSTGRESQL_DATABASE_URL`，格式见 [.env.example](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/.env.example)。应用将该值传入 SQLAlchemy 和 AgentScope 官方存储；正式环境另配 `POSTGRESQL_MIGRATION_URL`，开发环境省略时沿用运行连接。驱动采用 `postgresql+asyncpg`，TLS 默认 `prefer`，正式部署的两条连接均显式配置 `require` 或 `verify-full`，仅获准的非 TLS 测试连接使用 `disable`，密码中的保留字符做 URL 编码。Compose 通过现有 `env_file` 注入。日志和健康接口不回显连接串。 |
| 连接生命周期 | FastAPI lifespan 调用 SQLAlchemy `create_async_engine(url)` 创建一个异步引擎。使用 AgentScope 2.0.12 的 `AsyncSQLAlchemyStorage(url, engine=engine, create_tables=False, auto_migrate=False)`，模板表通过 SQLAlchemy Core 的 `engine.connect()` 和 `engine.begin()` 访问。两者共享原生连接池，各自划定事务。退出 Agent Service 后由创建方执行 `await engine.dispose()`。[SDK 存储构造函数](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/storage/_sql/_storage.py) |
| 角色与 schema | 由库管理员预建两个 schema，分别授予迁移角色建表权限。开发环境可在两个 schema 内以同一账号执行迁移和业务读写。正式部署的运行账号仅授予 CONNECT、schema USAGE、所需表 DML 和序列使用权限，新建对象由迁移身份按运行所需操作授权。已有对象按首次部署文档核对权限，升级收回旧版多授的表读写权限。SDK 的表名未限定 schema，由应用为运行连接和迁移连接设置 `search_path=agentscope`。模板 ORM 与迁移显式限定 `agent_app`。 |
| 迁移与启动 | 用获准的迁移身份执行锁定版本 SDK 自带的 Alembic 迁移，再执行模板 Alembic 迁移。SDK 版本表落在 `agentscope.alembic_version`，模板通过 `version_table_schema` 使用 `agent_app.alembic_version`。启动阶段先在事务中取得迁移锁并自动升级，随后关闭迁移连接，使用运行账号核对两组版本，缺表或版本不匹配时报错。生产变更按规范评审 DDL、备份并明确回退点。[SDK 迁移入口](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/storage/_sql/_alembic/env.py) |

外部服务连接统一使用已有框架或官方客户端。PostgreSQL 由 AgentScope SQL 存储和 SQLAlchemy 管理驱动、连接池与释放，模型、Nacos 和 MCP 复用各自现有 SDK。模板负责配置、业务事务和错误映射，不另写连接器、连接池、重连循环或协议客户端。

### 数据表与约束

SDK 的 `agentscope` schema 是会话归属、标题、消息和当前 `AgentState` 的数据来源，沿用官方 SQL 结构及迁移。模板以公开的 `session_id` 作为同一个 SDK 会话的 ID。运行按受理顺序查询；回复和工具结果按 SDK 消息 ID 读取，避免按聊天记录的位置推断轮次。模板的 `agent_app` schema 仅增加三张业务表，表内关联使用 `BIGINT` 行 ID。

| 模板表 | 一行的含义 | 字段、约束与读写 |
| --- | --- | --- |
| `t_session` | 一个 SDK 会话的控制记录 | `session_no` 唯一，对应 SDK 会话 ID；`context_head_run_id` 可空，指向本会话最近一次确认成功的运行；`revision BIGINT` 为已提交的最后事件序号。`is_deleted` 控制可见性并标记待完成的删除。按部署隔离的数据库和固定 SDK 主体、Agent 限定范围。列表从 SDK 取标题，以控制行最近活动时间排序，活动 ID 来自本会话的运行。 |
| `t_run` | 一条输入的一次执行尝试 | `run_no` 和 `input_msg_id` 各自唯一；保存 `session_id, input, queue_item_id, reply_ids, base_run_id, retry_of_run_id, status, error_code, error_message, finished_at`。`reply_ids` 为有序去重的 SDK 回复 ID 列表，受理时为空。`success_state JSONB` 仅在确认成功时写入一次，保存 SDK 序列化的完整状态，历史列表查询跳过该列。按 `(session_id,id)` 读运行历史，活动状态在 `session_id` 上有部分唯一索引。最终回答及工具内容按关联 ID 读 SDK。 |
| `log_session_event` | 一次可恢复的状态变化或输出增量 | `(session_id,seq)` 唯一。保存 `run_id, event_type, payload JSONB`，按事件携带 SDK 消息 ID、内容块标识或同消息内的顺序、`tool_call_id`、工具来源和可展示的结果变化。只在工具结束时才取得的结构化结果，须在对外发布前随该事件提交。有 SDK 来源标识时按 `(session_id,boot_id,source_entry_id)` 唯一去重。追加事件支持小批提交，批中保留事件顺序。 |

`base_run_id` 指向本次执行前的成功状态，`retry_of_run_id` 指向用户选择重试的尝试，两者均限定在当前会话。首轮起点为空。成功状态快照跟随运行保存，工具调用详情从 SDK 消息块和已提交事件组合读取。

每张模板表均有独立的 `id BIGSERIAL` 主键，以及 `created_at, updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP`、`created_by, updated_by VARCHAR(64)`、`is_deleted SMALLINT NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1))`。写入方在更新时同步更新 `updated_at`，审计主体使用应用服务标识。迁移为表和各列填写中文注释，按 `pk_`、`uk_`、`idx_` 命名约束与索引。关联完整性在同一会话事务中校验，常用关系由上述索引覆盖。

运行状态用 `SMALLINT + CHECK` 存储，API 稳定输出 `accepted(1), running(2), stopping(3), completed(4), failed(5), stopped(6), interrupted(7)` 对应的英文状态。活动唯一索引限定 `status IN (1,2,3)`。工具状态由 SDK 内容块和事件推导为执行中、成功、失败或结果未知。受理后派发失败、排队停止和进程重启都可直接进入相应终态。状态仅向前推进。共享删除用会话的 `is_deleted` 立即屏蔽读取，保留该行供后台完成清理。

流式文本和工具输出按增量追加，终态事件仅保存状态、错误和消息引用。SDK 已落库的完整回答和工具结果无需额外写一份终稿。首期事件与运行快照保留到共享会话删除，事件量达到规范的 500 万行或 10 GB 阈值时评估分区和归档。

### 快照、工具结果与事件游标

1. **提交与发布。** 通过 `SELECT ... FOR UPDATE` 串行更新控制行。同一事务记录运行变化、递增 `revision`、写入 `log_session_event`；提交后才通知订阅者。公开事件包括 `run.accepted`、`run.started`、`answer.delta`、`tool.started`、`tool.output`、`tool.finished`、`run.stopping`、`run.ended`。SDK 给出回复结束事件时仍需等待运行收尾。终态 SSE 提供运行 ID，客户端用运行详情核准最终显示。
2. **快照的读取边界。** 在同一个一致性读事务取控制行、运行及截至 `revision` 的已提交事件。活动运行按这批事件构造页面，避免把 SDK 已写但尚未确认的终态提前显示。对于终态运行，通过 SDK 存储接口读已关联的回复消息，按消息和内容块渲染已保存的文本、工具结果。SDK 与模板各自提交事务，读取 SDK 后复核控制行可见性和 `revision`；若期间有变动，按新游标补入已提交的变化，再读取新增的终态引用；删除后返回 404。
3. **合并规则。** 每个回复和工具调用都归入对应 `run_id`。同一回复块已有 SDK 终稿时直接采用，事件中覆盖同一内容的增量不再拼接；缺少已落库块时，按事件顺序恢复该块。旧工具片段缺少回复 ID 时，实时与活动快照将其单列，终态有唯一归属时才与对应回复合并。工具按运行、回复和 `tool_call_id` 配对，从事件补充工具来源；只有开始或部分输出的调用在中断后标为结果未知，并保留已知片段。详情只返回可公开的工具结果。[SDK 消息与工具块](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/message/_base.py)
4. **重连。** 对外游标携带会话 ID 和模板序号。先注册提交唤醒，再读 `seq > cursor` 的已提交事件；下一轮心跳也检查漏掉的通知。客户端按序号去重。SDK 的进程内回放游标仅用于 SDK 流衔接，重启后的对外订阅从 PostgreSQL 继续。游标失效时发送 `reset` 让客户端重取快照；会话删除时已有订阅收到删除通知后关闭。

- 升级前的 `messages` 历史和原型用的浏览器存储都没有权威服务端运行 ID，本次从空的 PostgreSQL 会话历史起步。用 Alembic 管理模板新增表，SDK SQL 表使用定版迁移。单个应用进程在启动时自动完成两组迁移和版本核验。两组迁移使用独立的版本记录，固定依赖包括 `agentscope[service,storage-sql]==2.0.12`、SQLAlchemy asyncio、Alembic 和 `asyncpg`。部署读取已配置的数据库 URL，工作区配置持久卷。相同基础镜像下，包含 Agent Service 与 SQL 存储依赖的功能镜像较基线增加 213.5 MiB，见[部署验收](issues/05-deployment.md)。

## 关键流程

### 1. 首次受理与同一会话的并发控制

1. 校验请求。新会话分配一个供 SDK 和模板共用的 ID；已有会话锁定其控制行并确认可见。确认无活动运行后，写入控制行或更新其序号，保存输入、`run_id`、`input_msg_id` 和 `base_run_id`，追加受理事件，提交后才返回 202。受理与 SDK 创建之间的短暂窗口，列表照常显示该运行，标题暂取首个输入；SDK 会话建立后从 SDK 读取标题。并发提交、删除和重试以同一控制行锁和活动唯一索引裁决。
2. 受理成功后由应用持有派发任务。SDK 的 SQL 方法自行提交，因此在模板事务外，按同一会话 ID 幂等创建或打开 SDK 会话，配置工作区、模型，装入起始检查点，然后入队。已经受理但派发明确失败时写 `failed`；若入队结果不明，先按已绑定的输入消息核对队列或开始事件，避免重投。断开 POST 连接不取消已受理的运行。进程若在提交与入队之间退出，按重启规则处理。
3. 处理 SDK 的开始、增量和工具事件。用开始事件中的输入消息 ID 锁定运行，随后的回复 ID 和工具调用 ID 都挂在这条运行记录上。在队列消费者发布开始事件时，取进程内注册表中的确切 Task，保存到本次运行并登记完成回调。回调只负责唤醒收尾逻辑，收尾读回 SDK 消息和状态。受理锁不能跨越等待 SDK 事件或任务退出的操作。模型端超时、拒绝或截断沿用现有错误分类。[上游队列调度](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_manager/_wakeup_dispatcher.py)

### 2. 终态、停止和重启

- **确认成功。** `ReplyEndEvent` 可能早于 SDK 回复和状态落库。执行任务退出、最后一批输出提交后，核对本次回复 ID、真实结束原因，以及本次执行成功调用 SDK `update_session_state` 的证据。在一个模板事务内写 `t_run.success_state`、将状态置为 `completed`、更新 `context_head_run_id`、追加终态事件并释放活动槽。失败、停止和中断只更新本次运行与事件。缺少状态写入证据时不能确认成功。[SDK 收尾写入顺序](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/app/_service/_chat.py#L1661-L1706)
- **按运行停止。** 首先锁定会话核对目标活动 ID，再持久化停止意图。派发前检查停止意图；尚在队列时按确切队列项移除；进入认领窗口时在开始处理处检查停止意图，并绑定此轮实际的 Task。已执行则取消该句柄，等待框架清理和持久化。晚来的停止操作只会处理原尝试。取消和自然完成相遇时，以该尝试真实结束原因记终态；已发出的外部工具可能产生副作用。
- **服务重启。** 开放写请求前，逐会话锁定并处理遗留的 `accepted/running/stopping`。在同一事务置为 `interrupted` 并追加一次终态事件，下一次启动只处理仍活动的记录。正常关闭时也区分用户停止与服务退出。恢复中断运行时只读 SDK 消息，保留当前成功指针，下一次派发时装回其快照。

| 进程退出时留在 PG 的数据 | 重启后页面和 API 的结果 | 下一次执行 |
| --- | --- | --- |
| 模板已受理；尚未入 SDK 队列，甚至还没有 SDK 会话 | 按原会话和运行 ID 显示输入与中断状态，回复为空。 | 用户决定是否重试。需要时用同一 ID 建立 SDK 会话。 |
| 已显示文本、已完成或执行中的工具；SDK 尚未写全回复 | 从已提交的事件恢复片段、调用来源和已知结果，未收到终态的调用标为结果未知。中断记录供两个入口继续查询。 | 保留原成功起点，恢复、订阅和查询都不会重调工具。 |
| SDK 已保存回复或最新状态；模板成功事务尚未提交 | 按绑定的消息 ID 读取已落库内容，并与已提交事件去重；运行仍标中断。 | 沿模板最后确认的成功状态继续，即使 SDK 当前状态已前移。 |
| 模板成功事务已提交 | 保留原成功记录及其 SDK 消息。即使当时客户端未收到最后通知，也能从游标或快照补读。 | 从该成功运行的快照继续。 |
- **删除共享历史。** 持会话控制行锁检查活动槽，活动时返回 409。空闲时在事务内标记删除，使会话和所属运行立即不可查询。提交后核实 SDK 会话归属，清理会话工作文件并通过 SDK 消息映射分批删除超出 1,000 条的消息，最后交由 SDK 清理余下消息和会话。随后按主键顺序清理 `log_session_event` 和 `t_run`（含成功快照），每批最多 1,000 行并单独提交，最后移除控制行。SDK 会话尚未创建或已经清理都视为该步骤已完成。进程重启后从删除标记继续执行。并发发送要么先受理使删除返回 409，要么在删除后返回 404。

### 3. 后端上下文与旧轮重试

普通运行受理时把 `context_head_run_id` 固定为本次 `base_run_id`。重试创建新的 `run_id` 与输入消息 ID，复制所选尝试的 `input`、`base_run_id`，并把 `retry_of_run_id` 指向所选尝试。派发前独占 SDK 会话，通过 SDK 状态接口装入起点运行的 `success_state`（首轮为初始 AgentState），再向原生队列提交本轮新消息。状态包含消息上下文、摘要、工具与中间件状态。失败或中断时即使 SDK 保存过部分状态，下次仍按成功指针选取起点。[SDK 状态结构](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/state/_state.py#L209-L295)

**追问沿用最近成功的结果。** 例如 A → B → C 都已完成，用户重新生成 B，得到 B′。B′ 的输入上下文为 A。若 B′ 成功，后续提问接在 A → B′ 后；若 B′ 失败、被停止或因重启中断，指针仍指向 C，新问题沿 A → B → C 继续。两次 B 和原 C 都保留在历史中，详情标明重试来源及当前追问所依据的运行。因为续问只传 `session_id`，同一时刻需要唯一的当前上下文。保存每次成功后的完整 SDK 状态会增加数据库占用，换取原上下文重试和明确的重启行为。

### 4. 共享会话、双向续问与页面实时更新

#### 页面路由与直达链接

网页以 `/` 表示新对话草稿，以 `/chat/{session_id}` 定位共享会话。公开会话标识只有 `session_id`，沿用模板和 AgentScope 已约定的值，无需维护 `chat_id` 映射。构造链接时将该 ID 编码为一个 URL 路径段。API 首问的 202 响应仍只需返回 `session_id` 与 `run_id`，调用方据此可构造同一部署下的网页地址。

| 用户操作 | 地址与数据行为 |
| --- | --- |
| 打开新对话并首次发送 | 停留在草稿地址直到收到 202，再用服务端返回的 ID 替换草稿历史项。校验或受理失败时保留草稿。 |
| 选择会话或复制链接 | 从侧栏选择另一会话时新增浏览器历史项。复制当前会话的绝对链接；继续提问、停止、重试和选择某条运行详情均保留原会话地址。 |
| 直接打开、刷新、前进或后退 | FastAPI 对 `GET /chat/{session_id}` 返回同一前端入口文档，静态资源使用站点根路径。前端以 URL 为准，直接请求 `GET /api/sessions/{sid}`，显示快照后按游标订阅。此路径不派发运行，不依赖先读列表或本地上次选择。切换时解绑原订阅并丢弃迟到的结果。 |
| 快照返回 404 或订阅通知删除 | 保留原地址并显示“会话不存在或已删除”，提供“新对话”，收起输入区。主动确认删除的页面可返回草稿页。其他读取错误保留原地址并允许重读。未知 `/api/*` 路径保留 API 的 404 语义。 |

网页和外部 API 调用方共用 `POST /api/runs`。首次发送只传 `input`，追问传原 `session_id` 和本轮 `input`。网页详情同时显示 `session_id` 与 `run_id`，供用户取得会话 ID 后通过 API 继续。两个入口均通过 `GET /api/sessions` 查找会话，通过 `GET /api/sessions/{sid}` 读取同一份历史。API 发起的运行随所属会话出现在网页上，网页发起的运行也可通过 API 查询。

#### 对话分栏、单栏阅读与提问目录

页面采用展开侧栏和收起侧栏两种阅读布局。初版「按运行浏览」中的定位操作已并入右侧提问目录，运行详情从对应回答进入。

| 区域 | 布局与交互 |
| --- | --- |
| 展开的会话栏 | 顶部放置整行白色胶囊形的「开启新对话」，配对话加号图标。搜索入口按标题查找共享会话。中间的历史列表独立滚动，底部固定「当前应用」，从 `GET /api/app` 的公开配置展示模板信息。共享删除从会话列表发起并二次确认。 |
| 单栏阅读 | 收起侧栏后，左上角用一组紧凑图标提供展开会话栏、搜索、开启新对话，紧接会话标题。右上角保留复制会话链接。两种布局共用相同的消息列表、输入区和订阅，窄屏以抽屉打开侧栏。 |
| 右侧提问目录 | 从当前会话的运行记录按受理顺序取提问文本，每个条目用 `run_id` 定位对应轮次，同题重试也能分别定位。默认仅显示短线，按当前阅读位置高亮蓝色短线。鼠标移入时在短线处展开悬浮卡片，移出收起；触屏点按展开，选项或卡片外点按收起；键盘支持打开、选项定位和 Esc 收起。选择条目只滚动到对应问答，保留会话 URL、SSE 订阅及 `context_head_run_id`。 |
| 每轮运行详情 | 从该轮回答打开详情，桌面使用侧面板，窄屏使用抽屉。显示会话和运行 ID、状态、上下文起点、最近成功运行、重试来源及工具结果。提问目录的阅读位置与运行详情的选择分别维护。 |

#### 订阅与阅读状态

- 页面包含会话侧栏、欢迎页、消息列表、输入区与详情区。首载、重新获得焦点、本页提交或删除成功时刷新共享列表；可见期间每 10 秒刷新；列表请求最多一个在途，成功响应立即更新，期间积累的刷新信号合并为下一次请求。切换到会话前取消旧读取请求，按选中的 `session_id` 和订阅代次丢弃迟返数据。
- 先读取选中会话快照，再带游标订阅。一个按 `session_id / run_id / reply_id / tool_call_id` 更新的前端状态模块同时处理首屏、重连与实时回答。停止按钮只控制所选运行。提交中防双击，服务端 409 时刷新活动状态。网络失败且受理情况未知时先刷新历史，页面不会自动重新提交。
- 会话 A 执行时可去 B 发送，B 只受自己的活动运行约束。用户在底部时跟随文本；向上阅读时提供「返回最新回答」。Markdown 使用安全渲染，复制保留文本。截断和工具失败在所属运行内提示。移动端抽屉支持关闭、返回焦点和切换后收起。确认共享删除的提示写明影响范围。
- 详情模块接收运行快照与当前选中的调用；由注册的业务组件消费结构化结果。模板空工具配置隐藏工具示例与无用入口。可选示例只在专门启用的场景展示。只在浏览器保留草稿和最近选择等视图状态；会话、回答和运行状态均可由后端重建。

### 5. 接口取舍

评审比较了三种调用方式。直接让页面使用 SDK 队列项和回复 ID 可以少写一层适配，但网页和脚本都得自行拼接重连、停止与终态。把所有功能放进通用“命令”接口，便于扩展命令类型，但客户端需要了解额外的路由与错误规则。本设计采用创建、查询和订阅分开的模板接口：普通脚本只需 POST + GET；网页复用相同记录，增加一个会话 SSE 连接。与 SDK 的差异收敛到后端适配模块，代价是维护运行记录、游标和成功检查点。

## 测试设计

下表用于正式实现的验收。评审原型已用模拟记录走查桌面和手机尺寸的布局、会话直达、提问目录及逐轮详情。已有真实服务、PostgreSQL 和前后端联调结果见规格验收记录；复审补充范围及结果记录在对应工单。

| 对应规格 | 测试入口与通过标准 |
| --- | --- |
| 会话直达链接 | 在无本地历史的浏览器直接打开 API 创建的会话链接，再覆盖网页创建、复制链接、新标签页、刷新、前进和后退。核对访问只读快照和订阅，活动运行不重复执行；重试后 `run_id` 变化而 URL 不变。在另一窗口删除会话，旧链接显示缺失提示。 |
| 故事 1、5、9；页面框架 | 从 Playwright 打开桌面和手机页面，验证欢迎页、草稿、Markdown、复制、滚动、移动端抽屉和自定义详情。默认配置不出现时间工具；换一套展示配置仍能完整提问 |
| 会话导航 | 在有足够多历史记录时滚动侧栏，核对左下角「当前应用」可用。分别从分栏和单栏搜索、新建，检查单栏顶栏的三个导航操作、标题和复制链接。从旧轮打开运行详情，核对展示的是该轮的 ID 和状态。 |
| 提问目录 | 在含同题重试的长对话中，用 Playwright 分别验证短线默认态、鼠标悬停与移出、键盘选择与 Esc、手机点按与收起。按条目跳转后核对目标 `run_id`、高亮短线、URL、请求记录和上下文起点，确认导航未派发运行。 |
| 故事 2、3；网页创建，API 续问 | 在 Playwright 从网页发出首问，取详情中的 `session_id`，通过 HTTP 只带该 ID 和新输入追问。检查模型请求包含网页首轮的已完成上下文，对照网页详情与会话 GET 返回的两轮 `run_id`、顺序、回答和终态。 |
| 故事 2、3；API 创建，网页续问 | 通过 HTTP 仅提交新输入创建另一会话，网页从共享列表打开并追问。用原会话 ID 查询，核对网页新增运行和上下文。两个会话使用不同标记，验证续问时上下文相互隔离。 |
| 请求契约 | 校验 202、404、409、422 和拒绝旧请求无新增记录。 |
| 故事 4、6；并发、停止与共享删除 | 在 API 和页面同时往同一会话发送，只有一个活动运行；两个会话可并行。覆盖排队停止、认领时停止、晚到的旧运行停止。并发删除与发送，验证另一浏览器的列表、运行及订阅，保留其他会话 |
| 故事 4、8；快照与 SSE | 在快照返回和订阅建立之间制造文本、交错工具输出与终态。断线、重复游标、错误游标、切换后迟返各验一次；最终页面逐字段与 GET 快照一致，模型调用次数不变 |
| 故事 6；旧轮重试 | 令 A、B、C 成功，重做 B。检查 B′ 受理时来源为 B、起点为 A，模型实际收到 A 的上下文。分别让 B′ 成功、失败、停止和中断，验证下一问沿 A → B′ 或 A → B → C。另验首轮重试与同一问题再次重试，旧运行仍可查。 |
| 故事 6；崩溃窗口 | 针对“受理后入队前、片段已送达、SDK 已写而模板未确认、模板已确认”四个时点硬停止应用，用同一 PG 连续启动两次。对照上表核对两个入口读数、最新成功指针、终态事件的唯一性和模型及工具调用次数。 |
| 数据归属与去重 | 查迁移后的 `agent_app`，确认仅三张业务表（Alembic 版本表单独计）。用含多条 SDK 回复和交错同名工具调用的运行检查消息引用、结构化结果、来源；故障前后比较 SDK 消息与事件重叠以及仅有事件两种路径，单个结果在 GET 与 SSE 恢复后的页面各展示一次。 |
| 故事 7、8；工具与模型 | 从真实 Agent Service 路径捕获模型工具定义，验证默认空、可删除示例、多本地函数、仅 MCP、混合和同名冲突；交错调用及部分失败时结果按 ID 对应。沿用 Nacos 定义不匹配、动态撤权、发送前复核、模型拒绝和截断场景 |
| 部署与迁移 | 单 worker Compose 接获准的 PG 与模型环境，验证同源页面、健康字段、数据库迁移、工具与重启恢复，记录镜像增量。同步调整旧客户端示例、离线回归和发布说明，标明创建运行的破坏性契约变更 |

复用现有 `backend/tests/test_runs.py`、Nacos/MCP 测试、浏览器测试模型与 `frontend/tests/chat.spec.ts`。同步更新 `scripts/tests/image_probe.py` 中调用模板的请求。测试模型收到的 OpenAI Chat Completions `messages` 仍遵循模型端协议。替换首版“刷新清空”“POST 响应内流式输出”“默认时间工具”断言。后端在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，前端在 `frontend/` 运行 `npm run build` 和 `npm run test:e2e`。使用同一 PG 库重启应用进程的恢复验收与真实部署验收单列，记录实际环境和结果。

## 部署准备与验证

- 联调使用允许本项目写入测试数据的 PostgreSQL 库。按[首次部署准备](../../docs/first-deployment.md)创建角色和 schema，在根目录 `.env` 中配置运行连接，双账号部署同时配置迁移连接。服务启动时自动执行两组迁移。
- 实施验证需核对锁定版 SDK 的队列认领与 Task 绑定、回复与状态落库的顺序、默认零工具和模型客户端释放。若升级 SDK，这组验收继续作为适配契约。
- 联调先通过原生引擎核对目标库、角色、版本、编码、时区和 TLS，再核对 schema、两组迁移版本以及运行账号的读写权限。复跑迁移检查无待执行变更。使用独立测试会话验证并发受理、最近成功结果续问、应用重启恢复及共享删除，检查其他会话仍可访问。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-10 | 初稿，覆盖 Web、运行接口、Agent Service、PostgreSQL 和验收路径 | 按规格评审结论采用唯一的新输入契约、共享会话删除和单进程部署 |
| 2026-12-10 | 确认重试后的上下文，补充 PG 服务、两组迁移、表设计和测试连接准备 | 对齐数据库规范及外部服务连接约定 |
| 2026-12-11 | 模板表收敛为会话控制、运行尝试和恢复事件三张；补充官方 Web UI 调用、旧轮重试和四个重启窗口 | 复用 SDK 会话与消息，保留跨重启的运行语义和已展示数据 |
| 2026-12-11 | 明确网页和 API 均可独立创建会话，补充两个方向的续问示例及验收场景 | 同一会话共享历史与上下文，入口顺序由调用方决定 |
| 2026-12-11 | 采用 `/chat/{session_id}` 作为会话直达地址，明确导航、刷新、重试与删除后的页面行为 | 网页与 API 共用已有会话标识，可凭同一 ID 打开和续问 |
| 2026-12-11 | 将原型评审中的侧栏底部入口、紧凑工具栏、提问目录和逐轮详情纳入页面设计与验收 | 在同一段对话中连续阅读，按需定位问题与查看运行 |
| 2026-12-12 | 启动时自动迁移，支持双账号，补充慢列表、跨回复工具配对与分批删除 | 按复审结果补齐已有数据、权限边界和重启场景 |
| 2026-12-14 | 对照合入版本，修正模板表的 SQLAlchemy Core 访问方式，明确双账号 TLS 配置，更新镜像实测值和现行原型入口 | 运行连接由框架管理，原型与网页共用相同的导航和逐轮详情设计 |
