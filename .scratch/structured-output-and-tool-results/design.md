# MVP 任务 04 · 结构化输出与工具结果处理设计

规格：[spec.md](spec.md)（已通过需求评审，`Status: done`）

设计状态：已确认并实施

## 模块与接口

### 1. 设计结论与依据

**AgentScope 负责生成并校验对象，模板负责确认哪次运行可以交付，业务应用负责定义结构和业务含义。** 同一次工具调用可以产生两份结果。模型可见结果进入 AgentScope，公开工具结果进入会话事件。两者都由业务应用显式决定。

对照规格「Implementation Decisions」、[术语表](../../docs/GLOSSARY.md)、[ADR 0015](../../docs/adr/0015-structured-run-results.md) 和 [ADR 0016](../../docs/adr/0016-tool-result-visibility.md)，已确认的行为没有遗漏、弱化或方向冲突。以下是实现现状与目标的差距，均在模板内补齐。

| 现状或风险 | 设计落点 | 验证 |
| --- | --- | --- |
| 现有运行只接受最终非空正文，SDK 流式重建的消息可能没有结构化对象 | `RunToolBinding` 注入类型，`AgentService` 核对本次原生校验结果及已保存状态，文本规则单独保留 | A02–A05 |
| SDK 的工具参数修复会把数字字符串转成数字，单靠严格模型仍会漏掉错误 | 内置输出工具使用收到的原始参数，Pydantic 严格校验，SDK 原循环纠正 | A05、A06 |
| 静态工具白名单看不到 SDK 动态加入的输出工具 | 运行内单独绑定可信实例，保留现有业务授权，内部调用不进公开记录 | A06 |
| 老回调只收正文，SDK 回复完成时业务可能尚未完成 | 结果先保存、回调只读、`Store.finish` 一次确认交付与追问起点 | A07–A09、B01–B04 |
| 直连只处理一份结果，普通工具和 MCP 有不同调用路径，终态查询会从 SDK 消息补工具内容 | 统一筛选规则及三个执行适配入口，静态和 Nacos 共用 MCP 入口。公开记录禁止从模型侧补值 | C01–C08 |
| 业务示例容易进入默认助手，或被用作测试依赖 | 按 [ADR 0004](../../docs/adr/0004-business-code-ownership.md) 保留默认助手，测试独立注入 | A10 |

#### 1.1 技术取舍

业务声明工具规则有三种可行的接口（Interface）。

1. **应用统一注册。** `BusinessApp.tool_results` 用函数引用或 MCP 服务与工具名定位规则。业务在一个位置检查四类工具的可见范围，函数可以在不同应用复用。代价是规则与函数定义分开。
2. **按运行创建策略。** 注册工厂，每次 `bind` 再选择规则。可以动态组合策略，但启动时难以判定直连函数是否已提供安全的模型结果，还要区分工厂失败、缺省和有意隐藏。
3. **就近声明。** 本地和直连函数加装饰器，MCP 另设声明。单函数接入简短，但同一函数跨应用复用及四类工具的统一校验需要两套入口。

选择第一种。选择函数可以读取当前 `Run`，无需另建策略工厂。接口的深度（Depth）来自一份声明覆盖执行、两侧转换、限长及历史保护。四类工具复用同一实现（Leverage），错误与长度策略集中在一个模块（Locality）。接缝（Seam）放在**已授权工具返回、SDK 收到内容之前**。只在 SSE 端处理会漏掉模型和持久化，只装一个原生工具中间件覆盖不了现有直连和 MCP 自定义分派。

#### 1.2 文件归属与依赖

以下路径相对 `backend/app/`，`F/` 代表 `framework/`。新增文件按行为聚合，其余文件在原职责内修改。

| 模块（Module） | 目标位置 | 职责与允许依赖 |
| --- | --- | --- |
| 业务扩展 | `extensions.py`、`F/extensions.py` | 前者仅重导出后者的公开类型。保留 `BusinessApp`、`Run`、`RunHooks` 入口。业务应用只从 `app.extensions` 接入 |
| 应用装配 | `bootstrap.py` | `create_app` 中先校验业务声明，构建应用独享的注册快照，注入 HTTP 和 AgentScope 两端。沿用 `open_agent_service`、`open_catalog`，不在进程全局注册 |
| 请求与查询 | `F/api/app.py`、`runs.py`、`schemas.py`、`events.py`、`errors.py`、`sessions.py` | 发现、受理、重试、查询和 SSE 白名单。只依赖运行与扩展接口，不导入 SDK 或数据库实现 |
| 运行协调 | `F/runtime/contracts.py`、`runs.py`、`output.py`、`content.py`、`errors.py` | 传递类型名，确认结果保存，控制公开投影。`sessions.py` 和 `events.py` 继续负责快照与补读。运行模块只依赖标准库和自身 |
| 结构化回复 | 新增 `F/agentscope/structured.py`，接入 `agent.py`、`tools.py`、`events.py`、`service.py`、`prompt.py`、`model.py` | 声明校验、SDK 版本适配、可信工具、结果核对和追问恢复。私有 SDK 类型及其版本假设集中在此模块 |
| 工具结果 | 新增 `F/agentscope/results.py`，接入 `tools.py`、`direct.py`、`events.py` | 将规则绑定到获准目标，独立处理两侧并构造安全的 SDK 返回值。`F/tools/runtime.py`、`audit.py`、`mcp_transport.py` 保留授权、执行、审计和预查摘要，不导入业务声明或 SDK |
| 保存与回读 | `F/db/schema.py`、`store.py`、`sqlite.py`、`alembic/versions/0004_run_results.py`（新增），`F/agentscope/storage.py` | `Store` 管理模板运行、公开事件和成功状态。SDK 消息仍由 `SessionStorage` 读取。两者通过 `runtime/contracts.py` 和启动装配协作，互不导入 |

遵循 `backend/tests/framework/test_imports.py`。`F/agentscope` 可使用 `extensions`、`tools`、`config` 和 `runtime.contracts/errors`。`F/db` 仅跨层使用 `config` 与运行契约、错误。`F/extensions.py` 沿用现有依赖，不能反向导入两个新模块。`bootstrap.py` 是装配入口，不能把运行或持久化逻辑移入其中。

**默认模板隔离。** 不改默认 `business/` 的应用声明、提示词和注册内容。不添加示例分支、示例依赖、演示脚本、业务表、种子数据、示例回调或部署开关。测试在 `backend/tests/framework/` 通过 `create_app(business=...)` 注入临时业务定义，共用测试辅助代码放 `backend/tests/support/`。生产代码及测试均不导入 `examples`。业务扩展接口文档随实施说明迁移方法，不要求用户先安装或删除任何示例。

### 2. 业务开发接口

以下按 Python 类型记法列出接口签名，省略已有字段和导入。原有构造参数顺序及调用语义保留。现有类型新增的关键字字段均有兼容默认值，集合按实例初始化。

```text
OutputType(*, name: str, description: str, schema: type[BaseModel])
BusinessApp.output_types: tuple[OutputType, ...] = ()
Run.output_type: str | None = None
RunHooks.after_result: Callable[[RunResult], Awaitable[None]] | None = None

RunResult.output_type: str | None
RunResult.answer: str
RunResult.structured_output: dict[str, JsonValue] | None

type ToolValue = str | dict[str, JsonValue] | list[JsonValue]
type Select[T] = Callable[[Run, T], ToolValue]
type ToolKey = Callable | tuple[str, str]
ToolResultRule[T](*, model: Select[T], public: Select[T] | Literal["same"] | None = None,
                  model_max_chars: int | None = None, public_max_chars: int | None = None)
BusinessApp.tool_results: Mapping[ToolKey, ToolResultRule] = field(default_factory=dict)
```

- 从 `app.extensions` 新增导出 `OutputType`、`RunResult`、`ToolResultRule`。`JsonValue` 采用 Pydantic 现有类型。`Run` 的新字段追加为仅关键字字段，避免破坏现有带内部函数参数的构造。`RunResult` 冻结，结构化数据来自独立 JSON 快照，属性读取返回新的原生字典副本，嵌套修改不会作用于保存值或成功状态。回调返回值不参与交付。
- `BusinessApp.output_types` 按声明顺序生成只读的名称索引与公开描述列表。名称和说明须为非空字符串，拒绝首尾空白的名称及重名，按原值精确匹配。没有内置业务类型名。类型名与合法字段沿用项目对可保存文本的校验。
- `ToolKey` 本地和直连均为 `local_tools` 中的函数对象，按身份检查。MCP 使用 `(binding.name, target.definition.name)`，两个元素均为非空字符串。绑定只针对已获准的本次 `Target`，不按裸工具名猜服务。动态来源暂不可用时保留声明，不能据此注册、恢复或授权工具。沿用同名冲突、契约变化、发送前撤权及版本核验。业务应用负责核准升级后的返回结构。
- 两侧选择函数为短时、同步、无副作用的纯转换，读取 `Run` 上的本次信息和经授权的原始值，不做网络请求或业务写入。`model` 必填，`public=None` 隐藏结果，`"same"` 只转换一次后独立限长。独立规则各调用一次，输出立即复制为可保存的 JSON 值。输入按只读契约使用，不依赖另一侧先执行。声明禁止异步函数、签名不匹配、仅提供公开侧及非正整数限制（含布尔值）。运行中返回非法类型按该侧转换失败处理。
- 启动时按 `validate_business`、编译类型与工具规则、`validate_local_tools` 的顺序校验。错误指向字段和条目，不执行工具和选择函数。`build_app` 只接收公开描述列表和可选名称集合，`open_agent_service` 接收完整只读索引。`public_tools` 由装配入口传入同一应用的保留名称约束，不能在发现时执行规则。`RunHooks` 由每次 `bind(run)` 生成，回调冲突在本次绑定后、模型和业务预查中间件运行前检查。

### 3. HTTP 与运行契约

沿用规格「输出类型与运行接口」「历史、追问与重试」的字段表和现有受理、停止、删除协议。以下明确校验位置和传递方式。

| 入口 | 新行为和错误 |
| --- | --- |
| `GET /api/app` | 附加按注册顺序生成的 `output_types`，每项仅含 `name`、`description`。未注册为 `[]`。`tools` 不增加内部输出工具 |
| `POST /api/runs` | `RunRequest` 新增可省略的严格字符串 `output_type`，沿用 `session_id` 的“可省略、显式空值非法”规则。`null`、空白、错误类型、未知名及传入 Schema 等未知字段均为 422，不创建运行。省略时存 SQL NULL。合法输入仍按现有上下文策略授权，受理响应仍是 202 和两个 ID |
| `POST /api/runs/{run_id}/retry` | 仍无请求体和查询参数。读取历史上下文和类型名，沿用现有对象恢复、授权与错误顺序，类型下线返回 409 并说明不可用，不新增运行。普通文本重试仍为文本。重试不会把原 Schema 或对象交给调用方重选 |
| `GET /api/runs/{run_id}`、`GET /api/sessions/{session_id}` | 共用 `public_run` 白名单，增加 `output_type`、`structured_output` 和 `tools[].output_status`。正文始终为字符串。运行未成功或为文本时结构化结果均为 `null`，成功的空对象 `{}` 与 `null` 不等价。旧记录没有展示状态时返回 `null` |
| 会话 SSE | 保留 `answer.delta`、正文预览、`tool.started`、`tool.finished`、`run.ended` 和恢复游标。启用筛选的结果只在 `tool.finished` 出现一次。结束通知不带终稿，客户端按现行流程查询。`reply.saved` 仅是内部保存信号 |

`runtime/contracts.py` 增加 `RetryInput(context: dict | None, output_type: str | None)` 和 `AcceptedRun.output_type: str | None = None`。将 `RunStore.retry_context`、`Runs.retry_context` 及调用点一起调整为 `retry_input(rid) -> RetryInput`，一次查询取得两项。`Runs.accept/retry`、`RunStore.accept/retry` 以关键字参数 `output_type=None` 传递已核对名称。`Store._admit` 重试时锁住原运行，再比对类型和上下文，创建时只复制源行的名称。类型下线或不一致由 `runtime.errors.OutputTypeUnavailable` 和 `api/errors.py` 映射为 409，与业务对象无法恢复的 `ContextChanged` 区分。保留可见性校验、单活动运行、`original_run_id`、`retry_of_run_id` 和 `base_run_id`。

`Store.execution` 返回已保存的类型名。`Runs.execute` 将它随 `AcceptedRun` 交给 `AgentService.execute`。`Executor.execute` 仍返回可恢复的 SDK 状态字典。运行模块不接触 Pydantic 类或 SDK 消息。`RunStore` 新增 `stage_output(rid, reply_id, value: dict) -> None`，只由内部保存信号触发，见第 5 节。

## 数据结构

### 4. 持久化与历史兼容

保持 [ADR 0005](../../docs/adr/0005-business-agent-execution.md)、[ADR 0006](../../docs/adr/0006-stream-before-persistence.md)、[ADR 0008](../../docs/adr/0008-answer-replay-window.md)、[ADR 0009](../../docs/adr/0009-agent-storage-selection.md) 的数据归属。修改 `agent_app.t_run`，不改 AgentScope 表，不建业务表。

| 新列 | 类型及旧行值 | 写入与读取 |
| --- | --- | --- |
| `output_type` | 可空 `Text`，旧行 NULL | `Store._create` 固定本次选择。普通文本为 NULL，类型删除不影响读取 |
| `structured_output` | 可空 `json_type`，PostgreSQL JSONB / SQLite JSON，旧行 NULL | 仅按本次回复保存已验证对象。处于活动状态时只供内部确认。只有 `completed` 且声明了输出类型才可公开，失败、停止、中断清为 SQL NULL |

两列均不作为检索条件，无需新增索引。正文沿用 SDK 消息和已提交的正文事件。`success_state` 仍为成功时的 SDK 状态，禁止直接序列化给调用方。工具公开范围用现有日志记录，不增设按工具查询的表或列。

#### 4.1 工具记录

`agent_app.log_session_event` 沿用既有表和来源去重键。按 `invocation_id` 关联一次调用，`(reply_id, tool_call_id)` 仅用于连接 SDK 事件与本次调用。重用模型调用 ID 时保留 `completed_chunks` 和 `Attempt.sdk_call_id` 的规范化行为。

| 记录 | 内容和可见性 |
| --- | --- |
| `run.accepted` | `Store._create` 与运行行同事务写入内部标记 `require_tool_start=true`。历史运行的受理事件没有此标记。仅用于兼容判断，不修改旧事件 |
| `tool.started` | 沿用工具名、发起方、来源和调用标识。对模型发起的新调用增加内部标记 `result_source`，`public_event` 表示只读公开事件，`sdk` 表示未启用筛选且可沿用已有 SDK 合并。业务预查不依赖 SDK 工具块 |
| `tool.output` | 只保留未启用新规则的原有分段，受筛选调用的模型增量一律丢弃于公开投影之前 |
| `tool.finished` | 新规则写入真实执行 `status`、`output_status`、`output`。成功侧的数据只来自完成筛选的公开结果。执行失败时保留安全分类，禁止写入原始异常。旧规则和预查摘要保留原有数据形态 |
| 运行中的私有数据 | `Attempt` 按本次调用保存结果处理方式、真实执行状态和待发布的公开结果。原始值仅在转换期间存活，不加入调用记录。模型可见结果由 SDK 状态保存。没有完整原值的持久化副本 |

`runtime/content.project` 收到本次运行的完整事件序列。先处理公开事件，再合并 SDK 块。仅当存在旧版受理事件且无标记时沿用旧算法。没有受理事件、标记未知或新运行时，默认禁止补值。只有同一回复、同一调用 ID、唯一匹配且明确标为 `sdk` 的模型调用才允许合并 SDK 工具块。`public_event`、未知来源、调用歧义或找不到开始记录时均不得合并，也不得通过 `setdefault` 新增 SDK 工具。正文仍按原逻辑合并。`Sessions.run/session` 共用此投影，保留读取后复核会话可见性和游标的流程。

`api/events.py` 只在 `TOOL_FIELDS` 白名单新增 `output_status`。`require_tool_start` 和 `result_source` 不加入 HTTP 或 SSE 白名单。`runtime/content.py` 将 `tool.finished` 的 `output_status` 与 `output` 一起投影，显式保留 `null`、空数组和空对象。不把当前规则用于旧记录。恢复游标只影响 SSE 补读范围，不影响历史查询对完整事件的判定。

#### 4.2 升级顺序与回退

1. 同步 `db/schema.py` 与新应用修订 `0004_run_results`，其 `down_revision` 为 `0003_run_context`。只添加上述可空列，保留历史数据、约束、权限与索引。旧修订、SDK 及业务修订不变。更新 `test_store_migrations` 中引用应用 head 的替身与断言，保留针对旧修订的专项检查。
2. PostgreSQL 复用已有迁移锁和启动校验。先备份，停止旧进程写入，使用原迁移入口升级，确认原会话可读后切换应用。禁止新旧进程交替处理新格式记录，旧读端可能把 SDK 结果覆盖到公开内容。回退需停写并恢复匹配版本的备份。降级脚本按既有约定逆序删除新增列，执行前须明确新增结果会丢失，不能把删列当作安全的线上回退。
3. SQLite 仍走 `db/sqlite.py` 的元数据建表与严格核验，新文件格式号取 2。已有格式 1 不具备新列，按 ADR 0009 原样保留并明确提示备份和重新初始化，禁止静默覆盖、删库或自动跨版本转存。更新 `test_sqlite_storage` 的格式号及旧文件保护测试。相同新格式下重启、更换业务类型声明和筛选规则都不影响历史。
4. 接通受理、内部保存、公开回读和恢复后，再接入原生结构化输出及工具规则。最后验证两种存储和默认助手。现有应用不启用新声明即可继续文本运行。启用结构化运行的应用若已有 `after_saved`，需在对应运行改绑 `after_result`。

## 关键流程

### 5. 一次结构化运行如何交付

```mermaid
sequenceDiagram
    participant C as 调用方
    participant R as 模板运行模块
    participant D as Store
    participant S as AgentScope 与模板适配器
    participant B as 业务回调
    C->>R: 提问并选择已注册的输出类型
    R->>D: 按运行保存类型名和对话起点
    R-->>C: 202 与运行标识
    R->>S: AcceptedRun 与成功上下文
    S->>S: 绑定 Schema，原生推理、校验、纠正
    S-->>R: 真实正文增量和公开工具事件
    S->>S: SDK 保存消息与状态，核对回复和对象
    S->>R: 内部 reply.saved
    R->>D: 等待正文提交，保存本次候选对象
    D-->>S: 经运行模块确认已保存
    opt 应用绑定保存后回调
        S->>B: 只读结果
        B-->>S: 必要步骤结果
    end
    alt 所有条件满足且未停止
        S-->>R: 可恢复的 SDK 状态
        R->>D: 同一事务确认成功、推进追问起点并写结束事件
    else 失败、停止或中断
        R->>D: 清除候选对象，保留上一次成功起点
    end
    R-->>C: run.ended
    C->>R: 查询本次运行
```

#### 5.1 类型、回调和可信工具

1. `AgentService.execute` 解析本次名称并构造 `Run.output_type`。`AgentService.middlewares` 按已有流程调用一次 `bind(run)`，核对 `RunHooks`，按规格回调矩阵拒绝双绑定、结构化运行仅绑定旧回调、非异步或无法接收一个结果的回调。此时请求已受理，配置错误使本次运行 `failed`。为冲突和不兼容分别提供固定公开提示。绑定异常须保存在本次 `Attempt`，队列失败通知不能将其覆盖成通用 SDK 失败。模型调用和归档均为零。
2. 在 `RunToolBinding.on_reply` 作为最后一道模板中间件，把本次 Pydantic 类传给 `next_handler(structured_schema=...)`。普通文本显式使用 `None`。拒绝业务中间件替换已选结构。保留原有 `reply_stream` 包装、停止信号、超时和 SDK 事件流，避免向 Agent Service 的事件消费者混入最终 `Msg`。
3. `structured.py` 封装 2.0.12 的 `_GenerateStructuredOutput`。SDK 在每次回复开始时先 `remove_tool` 再 `add_tool`。由 `RunToolkit` 在这两个入口同步清除和绑定本次回复的内置实例。只接受当前回复要求的 SDK 精确类型、原生调用实现、无附加工具中间件且 `schema is expected_schema` 的实例，绑定后不允许替换。普通工具仍只来自原 `_approved`，禁止从可变工具组批量重新取回。
4. `_get_available_tools`、`check_tool_available`、`model_input` 和 `call_tool` 必须使用同一可信实例。发送前比对内置工具的完整函数定义，阻止同名替换、改参或重复注册。内部工具不走 `RunTools.model_available` 的业务名称查找，不改变业务工具授权和 `tool_choice` 收窄规则。保留 SDK 强制选中该工具的原生轮次，不自行强制提前生成。对声明结构化类型的应用，保留该内部名称，冲突的本地注册在启动时报错，同名 MCP 从模型可选目录排除，业务预查仍按原授权。未启用输出类型的应用维持现有工具规则。
5. `Attempt` 在 `TOOL_CALL_START` 以本次受信名称和回复建立内部调用 ID 集合，后续结果增量可能不带名称，必须按回复与调用 ID 识别。在 `RunTools.model_event` 和公开事件构造之前截住整组内部事件，包括预检拒绝和纠错。SDK 仍收到这些执行结果。`GET /api/app` 和模型提示词中的业务能力清单不把它当业务工具。模型请求的原生工具定义及提示由 SDK 保留。`EnvironmentModel.count_tokens` 与实际请求使用一致的业务能力清单。

#### 5.2 严格校验及 SDK 版本适配

**已核对的版本行为。** 2.0.12 的 `Agent._execute_tool_call` 和 `Toolkit.call_tool` 均可能调用 `_json_loads_with_repair`。本地离线试验中，仅把整数写成数字字符串时，SDK 可先转成整数并一次通过。带额外字段的错误样本会走不同路径。对同样的数字字符串直接调用 SDK 内置输出工具并使用严格模型，结果为校验错误。两种样本须分开验收。

- **注册时。** 只接受能生成对象 Schema 的 Pydantic 模型类。参考现有 `ContextPolicy` 和生成参数的声明校验，检查根模型及嵌套模型（含容器、联合、递归引用及 Python 命名类型别名展开后的模型，按类去重）明确开启 `strict=True`、`extra="forbid"`。拒绝显式放宽字段类型、无法形成对象契约或与 SDK 注入参数冲突的声明。对明确声明的字典字段保留其键值约束。业务默认值应符合声明，所有 `default_factory`（包括无参工厂）只有模型或字段开启 `validate_default=True` 才接受，字段设置优先，每次生成的值都由 Pydantic 校验；业务自定义验证与序列化必须遵守相同契约。启动失败指出类型和字段，不修改业务模型类。
- **调用时。** 保留 Agent 原生预检与权限流程。预检拒绝时继续走 SDK 的工具错误反馈。通过预检后，仅在可信内置工具分支从 `tool_call.input` 读取原始参数，不把经过修复的参数交给模型类。用标准 JSON 解码，拒绝无效 JSON、非对象、非有限数和覆盖 `_agent_state` 或方法绑定参数的键。这里读取的是内部工具实参，不解析回答正文。
- **校验与纠正。** 直接调用已绑定的 SDK 内置实例，传入真实 `_agent_state` 和原始关键字参数。由原生工具调用已注册类的 `model_validate`、填充声明的默认值和执行 `model_dump(mode="json")`。避免在这一分支再次调用会修复参数的通用 `Toolkit.call_tool`。解码错误通过安全的 `ToolChunk(ERROR)` 返回。原生返回的成功或校验失败块沿用 `ToolResponse.append_chunk` 协议，让 SDK 执行原有纠正循环，受 `max_iters`、`structured_output_grace_iters` 和整次运行剩余时限约束。普通业务工具的参数处理路径不变。
- **归属与并发。** 成功时记录 `(reply_id, tool_call_id, 已验证对象的独立快照)`。仅接受本次可信工具的成功回执，不能只检查对象是否存在。同一回复有多个不同的成功候选时停止交付并报结果不明确，避免并发调用按完成顺序覆盖。未得到成功回执或内容与已保存状态不符时按 `IncompleteModelReply` 处理。
- **兼容检查。** SDK 私有工具的类型、注册、原始参数、状态注入和返回协议集中做一组版本契约测试。升级 AgentScope 时先复测。不能通过松开工具白名单、从文本提取对象、替换 SDK 纠错循环或增加第二次生成请求绕过适配失败。

#### 5.3 保存、回调与终态

1. `AgentService.execute` 等待 SDK 工作任务确认写入，保留 `attempt.failure`、模型流终止原因、每条回复存在且 `finished_reason=completed` 等检查。`answer` 仅拼接已保存的真实文本块。文本模式继续要求最后一条回复的最后一个工具结果之后有非空正文。结构化模式允许空正文，不能采用 SDK 最终占位文字。
2. 从已保存的 `record.state.reply_context` 取对象。核对会话、本次最后一个 `reply_id`、可信成功回执及对象内容一致。按 JSON 值和类型比较，忽略字典键顺序。拒绝缺失、不可保存的对象或跨回复残留。2.0.12 的 Agent Service 使用 `AssistantMsg.append_event` 重建消息，直接读重建消息的 `structured_output` 可能为空。已保存状态只在这里用于确认本次结果，历史查询不依赖最新 SDK 会话。
3. 结构化运行即使没有回调，也须发送内部 `emit("reply.saved", {reply_id, value})`。沿用 `RunOutput.emit` 的锁、封批和等待正文提交逻辑，随后调用 `stage_output` 并立即返回，不能交给 `Store.append` 或 SSE。文本有回调时继续用空载荷的保存信号。没有通过前置检查、正文或对象未确认保存时不启动回调。
4. `Store.stage_output` 使用 `_write` 和 `_locked_run`，检查运行仍可写、类型非空、回复是最后一个已绑定 ID。已停止则按停止收尾。候选列为空时写入，已保存的同一对象视作幂等成功，冲突则报错。提交确认丢失时只对可确认的同一写入沿用 `commit_with_retry`，受运行期限控制。提交前后对公开查询均返回 `null`，不推进会话游标。
5. 延续原回调的 `attempt.task`、停止检查、取消与超时路径。事务提交后才调用一次 `after_result(RunResult)` 或文本 `after_saved(answer)`。不跨业务调用持有数据库事务。发生业务异常时沿用 `BusinessFailure` 的安全错误说明。外部写入与模板提交不共享事务，业务使用 `original_run_id` 等标识实现幂等，模板不重放回调。
6. `Store.finish` 仍是唯一终态提交点。先处理已终态的重复请求和已经提交的停止，再检查成功条件。文本成功必须没有候选对象，结构化成功必须有对象及成功状态。只有成功时保留对象、写 `success_state` 并推进 `context_head_run_id`。其他终态清空候选列且保留原追问起点。运行更新、会话更新、`run.ended` 在同一次事务提交。提交结果不确定时查询或重试原幂等提交，不重新执行模型或归档。进程重启沿用 `recover` 将未确认结束的运行收为 `interrupted`。
7. `Store._run_view` 对非成功或文本记录屏蔽对象，`public_run` 再按白名单构造响应。`snapshot` 和 `run_snapshot` 均排除完整 `success_state`，不根据当前 Schema 重算。未确认正文沿用 `UnconfirmedOutput` 的原恢复路径，不把已预览文字视为成功凭证。

#### 5.4 追问与重试

- `Store.execution` 仍从 `base_run_id` 加载所选成功快照。恢复时在内存副本上处理上一条成功的结构化回复。SDK 的 `reply_context` 在下一次回复开始时重置，历史工具参数还可能缺少默认值或包含纠正前的尝试，不能只依赖它们支持追问。
- 在 `AgentState.model_validate(base_state)` 之后、写入本次 SDK 会话之前，按上一条 `reply_context.reply_id` 定位对应助手消息。仅当该回复有已验证对象时，移除其内部输出工具调用与结果配对、该工具的专用提示，保留真实正文、业务工具调用和模型可见结果。识别提示时使用 SDK 的 `HintBlock.source` 标记，不按正文关键词删内容。通过 SDK 的 `append_context` 给该回复追加一份标明“上一轮结构化结果”的助手文本块（`TextBlock`），内容取完整序列化的已验证对象。它仅供模型追问，不伪造用户输入或指令。保留普通历史压缩规则。
- 不更新旧运行、SDK 已存消息、公开正文和工具事件。追问使用新提问的类型。重试从原问题之前的成功快照恢复，沿用原类型名和当前注册结构，重新授权、预查并执行，不把被重试运行的终稿塞进它自己的输入。

### 6. 一次工具调用如何生成两份结果

#### 6.1 绑定与执行适配

`agentscope/results.py` 内部提供两个操作。`resolve(target) -> ToolResultRule | None` 只根据本次获准目标查规则，缺省走原路径。`await project(rule, run, raw, budget) -> Projection` 负责转换、冻结、长度和两侧错误隔离。`Projection` 包含用于 SDK 的模型文本及其状态，以及 `PublicResult(output_status, output)`。它不调用工具、不访问数据库、不发送事件。执行状态另由实际执行方提供。

`RunToolBinding` 在 `RunTools` 快照确定后构建本次规则索引。`RunToolkit` 和 `Attempt` 共用索引，用同一工具身份判定该次调用是否受筛选。`RunTools.model_event` 创建的 `Invocation` 是本次调用的关联依据。在业务 `on_acting` 之前保存当前回复 ID、调用 ID 和名称，将调用副本传给中间件。执行前核对三者，以原始身份取得 `active_model_call(reply_id, tool_call_id)`，身份变化时拒绝分派，缺失关联时不得执行受筛选的外部调用或退回原路径。并行调用使用各自的 `invocation_id`，不能用“最近一次工具”槽位。

| 执行适配器（Adapter） | 原始值交接位置 | 必须保留的行为 |
| --- | --- | --- |
| 普通本地函数 | 在 `FunctionTool` 把字典或列表转为文本前接收原函数返回值。对启用规则的函数使用保留原签名、说明和参数 Schema 的调用包装，仍由 SDK 负责工具调度与权限检查 | 同步值、可等待结果、同步和异步生成器。普通返回值保持原类型，生成器收齐为有序元组，原生 `ToolChunk` 作为分段传给选择函数。异常、中止或错误终块时丢弃已收片段，关闭生成器，不能把部分结果当成成功 |
| HTTP／SDK 直连 | `direct.execute` 在获得原值后、旧 `public_result` 前分流。新规则取得原值，旧路径照常调用 `public_result`。新旧同时声明时只执行新规则 | `validate_local_tools` 和运行时的 `execute` 同步接受“有效新规则或原有 `public_result`”，仍校验函数身份、原始参数、客户端来源、执行时限和发送状态。不能因启用新规则让未注册函数向模型开放 |
| 静态 MCP、Nacos MCP | `ModelTool.invoke` 在 `RunTools.call_model` 返回后、拼接 SDK 文本块前交出整个 `CallToolResult`。业务读取 Python 字段 `structured_content`（协议 `structuredContent`）和 `content`，优先取有效结构，按需提取补充文本 | 沿用 `Target`、`authorized`、`before_send`、输入契约检查和错误处理。模型只收到选择函数的返回值，禁止把 MCP 原文或未经筛选的 `metadata` 另行附加 |

本地包装在 `RunToolkit.call_tool` 的调用作用域绑定对应 `Invocation`，若用 `ContextVar` 传递则必须在 `finally` 恢复令牌。使用 SDK 原有 `FunctionTool` 执行路径消费包装后的单个安全结果。工具内部异常不能交给 SDK 通用异常分支拼出原文。启用新规则时任何调用适配异常均先转为安全错误，停止和任务取消按原路径向上传播。

`run.call_direct` 和 `run.call_mcp` 是业务主动预查入口，仍返回获准的完整值，默认隐藏调用，只有显式 `summarize` 才发布摘要。保留现有 `publish_summary`、`public_copy` 对旧接口的处理。允许空数组等新行为限定在新转换路径内，不全局放宽原接口。

#### 6.2 转换和限长

1. 工具成功后执行一次模型选择函数。公开侧配置独立函数时，即使模型侧失败也执行公开侧选择。`"same"` 复用第一次转换并冻结的值，随后分别限长，不能将模型截断后的值转给公开侧。共享转换本身失败时两侧分别报告失败。只指定模型侧时不生成公开内容。
2. 输出只接受非空文本或 JSON 对象、数组，允许 `[]` 和 `{}`。只允许字符串键、有效 Unicode、有限数值和 JSON 值，禁止 NUL、孤立代理字符及不可序列化对象。使用一致的紧凑 JSON 表达（UTF-8、保留非 ASCII 字符、不允许 NaN）核验和复制。禁止用 `str(raw)` 补救。模型侧对象编码为单个完整文本块，公开事件仍保留原生 JSON 类型。
3. 两侧 `max_chars` 均按 Unicode 码点计，文本按正文、JSON 按紧凑序列化文本计。`None` 不增加应用级限制。文本超限保留前缀并明确提示已截断，公开侧以 `truncated` 标明。模型侧提示随文本传递，提示不占业务数据字符数，但纳入 SDK 令牌上限。JSON 超限不截取，模型收到固定的结果过大提示，公开侧为 `too_large` 和 `null`。
4. 模型侧在产出首个 SDK 块前额外检查实际令牌预算。由 `RunToolBinding.on_reply` 提供绑定本次 Agent 的计数函数和 `context_config.tool_result_limit`。与 2.0.12 的 `_split_tool_result_for_compression` 使用同一消息形态，对含最终 `TextBlock` 的 `AssistantMsg` 调 `model.count_tokens(..., None)`。文本超限则缩短前缀并带提示复核，可按比例缩减直至满足。JSON 整体超限改为安全提示。计数失败或安全提示仍放不下时，禁止发送原值，无法生成安全的工具反馈时终止该次运行。保留原生上下文保护，不调整全局压缩配置。
5. 等待收齐的代价是每次筛选前需在内存保留这次返回值，首段展示会延后。调用状态仍实时发布。业务应用应在查询端限定规模或计算摘要，展示长度不改变授权范围及统计口径。沿用整次运行时限和活动检查，取消后释放引用，不新增原始数据落盘缓存。

#### 6.3 执行状态、公开展示与事件时序

- `TOOL_RESULT_START` 时按本次索引记录开始事件。受筛选调用屏蔽 `TOOL_RESULT_TEXT_DELTA`、数据增量和旧版 `metadata.structured_content` 公开路径。调用执行完成时，先将真实执行状态及公开结果存入 `Attempt` 的本次调用记录，再向 SDK 提交仅含模型侧内容的 `ToolChunk` 和相应 `ToolResponse`，元数据从空集构建。原始输入值、未筛选分段、公开专用明细均不能混入模型消息、SDK 暂存或调试请求。
- `TOOL_RESULT_END` 时用原调用 ID 取出公开结果，只提交一次 `tool.finished`。保持 `_entry_id`、`boot_id` 和 `source_entry_id` 的原去重语义，成功提交后释放待发值。不要按 SDK 最终 `state` 反推下游执行成败。普通本地工具也应在转换前记录实际调用结论，避免转换失败改变已有审计状态。
- 原生预检拒绝可能根本不进入 `call_tool`。拒绝、无效参数、下游失败或超时采用安全的执行分类，不能根据“没有待发结果”猜测成功。`TemplateAgent._handle_error_tool_call` 对受筛选工具沿用安全提示，不公开原始异常。直连沿用 `DirectCallError.kind`，MCP 在 `RunTools._call` 已知原因处提供可区分的错误类别，禁止解析异常文本。工具执行超时只表示未确认结果，不自动重调。
- `Attempt` 关闭、归档失败、停止或重启时不重新执行筛选。已提交的工具事件保留。只有开始事件时，沿用终态下 `status=unknown`，结果和展示状态为空。即使 SDK 恰好存有另一份内容，也不补回。

| 情况 | 模型收到 | 公开执行 `status` | 公开 `output_status` 与 `output` |
| --- | --- | --- | --- |
| 查询成功、无记录 | 选择函数提供的空集合或结构 | `success` | `available`，保留空集合或含空集合的对象 |
| 只配置模型侧 | 允许的模型结果 | `success` | `hidden`，`null` |
| 公开侧超限 | 模型侧独立处理 | `success` | 文本 `truncated` 和前缀，JSON `too_large` 和 `null` |
| 模型侧转换或长度检查失败 | 安全工具错误，SDK 工具状态为错误 | `success` | 公开侧按其自身结果确定 |
| 公开侧转换失败 | 模型侧仍可用 | `success` | `conversion_failed`，`null` |
| 调用未成功 | 与原因对应的安全提示 | `denied`、`invalid_arguments`、`timeout`、`error`、`interrupted` 或 `unknown` | 无可展示结果，两字段均为 `null` |

执行失败不占用五种展示状态。以上分类适用于新规则，未配置工具保留原有行为。`status` 只说明工具是否成功，运行能否完成仍需检查业务必需步骤。业务选择函数只能把允许向当前用户复述的内容交给模型。公开侧隐藏结果无法撤回模型在正文里引用的数据。

## 测试设计

### 7. 验收接缝与覆盖关系

以规格「Testing Decisions」为准。绝大多数用例走 `GET /api/app`、运行和会话 HTTP 接口及 SSE。复用 `backend/tests/support/runs.py` 的 `with_model`、`model_stream`、`wait_run`、`replay`，保留真实 AgentScope 队列、推理、工具分派和持久化。模型端点、MCP、Nacos、HTTP 和第三方 SDK 用可控的测试适配器。SQLite 和 PostgreSQL 都要验证，真实模型联调只作补充。

#### 7.1 用户故事、决策和可观察结果

编号对应规格中的用户故事及验收清单。表中测试模块相对 `backend/tests/framework/`，名称省略 `.py`。可以新增 `test_structured_results`、`test_tool_results` 承载跨模块用例，保留既有兼容行为测试。

| 用户故事 | 设计章节 | 验收项 | 测试落点与关键判据 |
| --- | --- | --- | --- |
| 1、2、3、4、5、6 | 2、3、5.1 | A01、A02、A10 | `test_runs`、`test_runtime`、`test_business_context`、`test_structured_results`。默认助手与两个不同注册集合分别启动。核对公开列表、同会话切换、预查与提示词、显式空值和非法请求。拒绝时无新运行、无下游调用。同步更新重试输入的测试替身 |
| 7、8 | 5.1、5.2、5.3 | A03、A04、A05、A06 | `test_agent_service`、`test_tool_boundary`、`test_structured_results`。纯对象、真实说明、合法空对象、缺失对象、正文及业务工具伪装 JSON。检查每轮模型所见和最终查询 |
| 9、10 | 3、4、5.3 | A03、A08、B03、B04 | `test_live_stream`、`test_committed_stream`。归档暂停时查询两处，已见正文但无对象。结束后和重启后按运行核对，不出现内部工具及纠错事件 |
| 11、12、13 | 2、5.1、5.3 | A07、A08、A09 | `test_archive`、`test_timeouts`。两种运行逐项交叉四种回调绑定。配置冲突、无效结果和前置保存失败均不归档。尝试嵌套修改，核对只执行一次、回读不变、必要失败不交付 |
| 14、15、16 | 3、4、5.3、5.4 | A09、B01、B02、B03、B04 | `test_runs`、`test_store`、`test_sqlite_storage`、`test_store_postgres`。追问看到带默认值的已验证结果，失败或停止不推进起点，重试旧问题使用原起点与现规则。改字段、下线类型后查历史 |
| 17、18、19 | 2、6.1、6.2 | C01、C08 | `test_tool_results`、`test_local_tools`、`test_direct`、`test_mcp_acceptance`。四种接入方式分别覆盖只给模型、独立转换和显式共用，核对同一调用只执行一次，统计范围不受公开明细条数影响 |
| 20、21 | 6.1 | C02、C04 | `test_direct`、`test_mcp_acceptance`、`test_nacos`。原直连与预查、双字段 MCP、同名冲突、撤权及未启用规则的流式行为。私有标记不能从补充文本透出 |
| 22、26 | 4.1、6.3 | C03、B03、B04 | `test_stream_calls`、`test_committed_stream`、`test_store`。多段返回、并发、同 ID、断线补读、终态合并和规则变更。检查公开侧与模型侧各自的标记，重启不重调 |
| 23、24、25 | 6.2、6.3 | C05、C06、C07 | `test_tool_results`、`test_timeouts`。分别命中字符限制和 SDK 令牌限制，单侧与双侧失败、空数组、拒绝和超时。核对五种展示状态、真实执行状态和安全反馈 |

#### 7.2 内部约束与回归

以下检查验证架构约束，补充上表的外部行为判据。不要断言私有调用先后次数或 SQL 字符串。

- [x] **I01 原生适配。** 在锁定的 SDK 下，分别只发数字字符串、只发未知字段、嵌套错误、缺必填项及截断参数，再纠正。确认错误发生在同一次回复、校验通过前没有回调。测试同名假工具、替换 Schema、中间件收窄、SDK 强制调用输出工具和下一轮文本。用真实流式事件及保存状态核对归属，不能只替换 `Agent.reply` 返回值。
- [x] **I02 候选与事务。** 对 `stage_output` 和 `finish` 模拟提交前失败、确认丢失、相同内容重复确认、冲突写入、停止先提交和服务关闭。核对不存在“看到对象但运行未成功”的快照。收为失败的运行无候选列残留，所有情形最多一次终态，只有成功才更新追问起点。删除后按既有清理流程不可再读。
- [x] **I03 隔离与缺失事件。** 在首段、元数据、原始异常、模型侧和公开侧分别放置独立标记。比对模型请求、SDK 已存消息和状态、工作区超长内容、公开事件与历史。注入仅 SDK 有工具块、开始后无结束、无受理事件和旧版受理事件四种情况。确认新行默认拒绝补值，旧行仍按原约定合并。`test_store` 中的历史合并用例要构造不含新标记的旧版受理事件，另测新事件缺少开始记录时拒绝合并。检查 SSE 不公开内部来源标记。
- [x] **I04 迁移。** 扩展 `test_store_migrations`、`test_run_context_migration`、`test_sqlite_storage`。验证 PostgreSQL 修订从旧 head 升级，旧文本、工具回放、重试链及游标可读，SDK 修订不动。迁移脚本兼容仓库用 SQLite 模拟应用修订的测试。SQLite 新格式创建、同格式重启、旧格式文件原样保留均须覆盖。
- [x] **I05 模板独立性。** 运行 `test_imports` 并检查变更范围。默认应用在无示例目录、无 MCP 和无业务表配置时可启动、对话和查询。不同测试应用间的类型与工具规则互不影响。检查生产代码没有示例导入、专用字段、业务写入实现或默认注册。

**验证记录（2026-12-19，工单 04）。** 版本、环境与完整命令见 [spec.md 验证记录](spec.md#验证记录)：Windows、Python 3.13.9、uv 0.9.26，`uv.lock` 锁定 AgentScope 2.0.12。`backend/` 下 `uv run --locked python -m unittest discover -s tests` → `Ran 413 tests in 314.299s`，`OK (skipped=6)`；`uv run --locked python tests/check_restart.py` 在 SQLite 与获准的 PostgreSQL 15.0.17 测试库上各以 8 窗口全部 PASS（分别输出 `sqlite` / `postgresql`，后者经 `uv run --locked python -m app.migrate` 退出 0 确认 `agent_app=0004_run_results`、`agentscope=0005_voice_profiles`）。

- I01 通过：`test_structured_results.StrictValidationTests`、`TrustedToolTests`，并核对锁定版本 2.0.12 的真实流式事件与保存状态。
- I02 通过：`test_structured_results.CandidateTransactionTests`、`DeliveryTests`、`IncompleteRunTests`，加 SQLite/PostgreSQL `check_restart candidate` 的真实进程硬停。
- I03 通过：`test_tool_results.VisibilityAndReplayTests`、`test_store` 的旧版/新版/缺失受理事件合并门禁、`test_live_stream` SSE 白名单，加 SQLite/PostgreSQL `check_restart filtered` 的私有标记与回读核对。
- I04 通过：`test_store_migrations`（`0004_run_results` 仅新增两条可空列、父修订 `0003_run_context`、SDK head 不变）、`test_run_context_migration.RunResultsMigrationTests`（SQLite 模拟 0003→0004，旧文本/工具/重试链/游标可读）、`test_sqlite_storage`；实际 PostgreSQL 测试库 `app.migrate` 退出 0 并查询确认版本及新增列。
- I05 通过：`test_imports.py` 4 项、`test_output_types.OutputTypeDiscoveryTests` 的默认应用与互不影响用例；改动未触达 `app/business`、示例目录、依赖或默认注册。

补充验证已完成，见[真实模型联调记录](spec.md#验证记录)。
#### 7.3 实施时的验证顺序

1. 在 `backend/` 使用 `uv run --locked python -m unittest discover -s tests`，覆盖后端离线行为和导入边界。按实际存储和命令结果记录跳过项。
2. 扩展 `backend/tests/check_restart.py` 原有进程重启流程，注入隔离的业务定义和可控模型。除原中断窗口外，覆盖已成功交付、候选已保存且回调未完成、工具开始后结果未公开。每次重启核对历史、补读、追问、执行次数和归档次数。
3. 在 `backend/` 不设置 `STORE_TEST_POSTGRESQL_URL` 运行 `uv run --locked python tests/check_restart.py` 验证 B03。使用明确获准、已迁移的专用 PostgreSQL 测试库设置该变量，重跑存储测试和重启命令验证 B04。记录实际所选后端，不记录连接凭据。没有测试库时 B04 保持未勾选，不能用 SQLite 结果替代。
4. 在规格清单按 A01–C08 和本设计 I01–I05 分别记录版本、命令、验证结果及未执行原因。以上验收已按 2026-12-19 的工单 04 实施结果回填（见 [spec.md 验证记录](spec.md#验证记录) 及本节各项证据）。真实模型联调结果已补入规格。

## 待确认问题

当前没有阻塞实施方向的需求分歧。以下为评审重点，已有推荐方案。

- **SDK 适配。** 第 5 节绑定 2.0.12 的原生输出工具及已保存状态。升级框架时需重新执行 I01。私有类型变更的影响集中在适配模块。
- **兼容与存储。** 第 4 节通过新运行的开始记录约束保护历史。SQLite 旧文件需保留并按项目既有流程重新初始化。PostgreSQL 升级和回退需兼顾旧读端的可见性。
- **资源代价。** 第 6 节启用规则的工具需要先收齐结果，取消和异常必须释放缓冲。业务查询规模由业务应用控制。无新增运行时依赖、独立执行进程或部署服务。

以上为实施前确认的评审重点；设计已随规格确认并拆单实施，正式评审记录见 [review.md](review.md)。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-19 | 首版技术设计，覆盖 26 条用户故事、22 项规格验收和 5 项内部检查 | 明确原生生成和服务交付分工，解决工具结果分离、恢复与默认模板隔离 |
