# MVP 任务 04 · 结构化输出与工具结果处理

Status: done

2026-12-19 关闭。四张工单均已完成，22 项规格验收与 5 项设计检查全部通过，[正式评审](review.md#评审摘要)无未解决的阻塞项。按用户要求先关闭规格，合入 `main` 后的验证结果另记在 PR。

## Problem Statement

同一个业务 Agent 应用既要回答用户的日常问题，也要向其他系统交付约定结构的结果。当前服务要求最后一次工具调用后有非空正文。即使 Agent 生成了合法对象，只有对象的回复也无法正常交付。调用方从正文里提取 JSON，或取最后一次工具查询结果，都无法确认那是本次运行的最终结论。

工具返回的数据也有不同用途。模型可能需要统计值，用户需要核对获准展示的明细，内部参数则应留在业务系统。现有直连函数的模型输入和公开展示共用一份结果，其他工具也缺少统一的分别筛选机制。

## Solution

任务 04 交付两项可以独立使用的 P0 后端能力。

| 能力 | 调用方能得到什么 |
| --- | --- |
| M13-02 结构化业务结果交付 | 提问时可选择业务应用注册的输出类型。运行成功后，直接从运行详情或会话历史取到符合约定的结构化终稿。省略选择时继续普通对话。 |
| M06-10 工具结果筛选和摘要 | 同一次工具调用可以向模型提供统计值，向用户展示获准的明细。用户能区分查询无数据、结果被隐藏、内容不完整和处理失败。 |

**场景说明，仅用于理解需求。** 设备助手可以让业务工具统计全部获准的报警记录，把总数和分布交给模型，只向用户展示最近二十条明细。业务系统在运行成功后读取风险等级和依据。明细的展示上限不决定统计范围。任务 04 无需实现这个设备助手。

## User Stories

### 选择和读取终稿

1. 作为对话用户，我希望省略输出类型时仍能实时阅读文字，以便沿用现有的提问方式。
2. 作为业务开发人员，我希望给同一个 Agent 注册多种输出结构，以便复用已有应用。
3. 作为接口调用方，我希望查询可选类型的名称和说明，以便按业务需要选择。
4. 作为接口调用方，我希望每次提问只传一个已注册的类型名，以便在同一会话切换回答形式。
5. 作为应用维护者，我希望服务拒绝未知类型和外部提交的 Schema，以便由后端维护交付契约。
6. 作为业务开发人员，我希望在运行开始时读到输出类型，以便选择预查、提示词、业务数据和后处理。
7. 作为业务系统开发人员，我希望仅有合法对象的回答也能成功，以便直接消费对象，无需拼接或解析正文。
8. 作为业务开发人员，我希望声明必填项、字段类型、可选项和默认值，以便模型能纠正不合格的输出。
9. 作为对话用户，我希望边看文字说明边等待正式结果，以便了解进度，同时知道结论何时可以使用。
10. 作为接口调用方，我希望运行详情和会话历史返回一致的正文及对象，以便刷新或服务重启后仍能核对结果。

### 业务处理和连续对话

11. 作为业务开发人员，我希望保存后能一次取得输出类型、正文和对象，以便归档与交付内容一致的结果。
12. 作为已有应用的维护者，我希望文本回调继续工作，并在回调不兼容时提前得到提示，以便避免空记录或重复归档。
13. 作为业务系统负责人，我希望必要写入失败时服务不交付终稿，以便避免下游误用未完成的结果。
14. 作为对话用户，我希望直接追问上一份纯对象回答中的条目，以便省去复制和重发结果的步骤。
15. 作为对话用户，我希望失败、停止或中断后仍从最近一次成功运行继续，以便避开未确认的结论。
16. 作为应用维护者，我希望历史保留原交付内容，重试采用当前有效的同名结构，以便升级应用后仍能追溯原记录。

### 使用和展示工具结果

17. 作为业务开发人员，我希望四种工具接入方式共用筛选规则，以便按相同原则控制字段和长度。
18. 作为业务开发人员，我希望分别为模型生成统计摘要、为用户提供获准明细，以便一次调用满足两种用途。
19. 作为业务开发人员，我希望仅配置模型结果时默认隐藏公开内容，以便自行决定是否共用结果。
20. 作为已有应用的维护者，我希望原有直连筛选和业务预查摘要继续生效，以便按工具逐步采用新规则。
21. 作为 MCP 接入人员，我希望能读取结构化数据并按需提取补充文本，以便避免数据重复和未经筛选的文本外泄。
22. 作为对话用户，我希望工具执行时能看到状态，收齐并筛选后再看到结果，以便实时查看进度且只接收获准内容。
23. 作为接口调用方，我希望能识别截断文本和超限对象，以便避免把不完整的数据当成全量结果。
24. 作为业务开发人员，我希望一侧转换失败时保留另一侧的有效结果，以便独立决定业务流程能否继续。
25. 作为对话用户，我希望区分零条记录、无权查询、调用失败和结果无法展示，以便判断现有证据是否足够。
26. 作为应用维护者，我希望后续追问和历史回放各自使用调用当时获准的内容，以便避免重新查询、泄露原值或改写历史。

## Implementation Decisions

### AgentScope、服务模板和业务应用的边界

以项目锁定的 AgentScope Python 2.0.12 为基线。模板沿用现有 Agent Service、业务扩展入口和运行接口。业务应用无需另建执行服务。

| 环节 | AgentScope 原生能力 | Agent 服务模板负责 | 业务 Agent 应用负责 |
| --- | --- | --- | --- |
| 选择输出 | 单次回复接受 `structured_schema` | 注册和发现输出类型，把本次 `output_type` 映射到已注册的模型类 | 声明名称、说明、Pydantic 模型和字段含义 |
| 生成与校验 | 在原有推理循环内使用 `GenerateStructuredOutput`，调用 Pydantic 校验，反馈错误并允许纠正 | 保证严格校验在原生校验时生效，仅允许本次所需的可信内置工具 | 定义约束、默认值及信息不足的表达方式，判断业务结论是否成立 |
| 工具执行 | 提供工具调用、结果消息、流式分段及 `ToolMiddlewareBase` 等扩展点 | 沿用授权与调度，统一接入四类工具，隔离模型可见结果和公开工具结果 | 确定查询范围、统计口径、字段筛选、脱敏和摘要规则 |
| 长度控制 | `tool_result_limit` 保护模型上下文，可截断过长结果 | 分别执行两侧长度规则，保证对象完整并说明展示状态 | 按用途选择摘要、明细范围及长度限制 |
| 保存与交付 | Agent Service 排队执行，保存消息和 Agent 状态，支持恢复 | 关联本次回复与运行，保存终稿及公开结果，判定终态，提供查询、事件补读、追问与重试 | 选择必要业务步骤，负责正式归档、幂等与补偿 |

**框架完成一次回复，模板仍需确认一次运行能否交付。** 如果 AgentScope 已生成有效对象，业务应用要求的必要归档随后失败，则运行失败，公开的 `structured_output` 为 `null`，下一次提问仍接续此前成功的运行。

### 通用模板与示例隔离

- 模板提供输出类型注册、工具结果处理和保存后回调的通用接口。具体 Schema、工具、提示词、筛选规则及业务写入逻辑由业务应用显式提供。通用代码不得依赖示例模块，也不得按示例类型名、字段或业务场景编写特殊分支。
- 默认助手保持最小可用。任务 04 不向默认应用、启动配置或数据库迁移中加入示例注册、示例数据、业务表或归档逻辑。未绑定业务回调时，模板只保存正常的 Agent 运行数据，不触发业务写入。
- 测试所需的类型、工具、数据和模拟回调由隔离的测试应用通过公开扩展接口注入。默认助手和通用能力的构建、启动、运行及验收均不依赖示例工程。

### 输出类型与运行接口

| 入口 | 约定 |
| --- | --- |
| `GET /api/app` | 从后端注册信息生成 `output_types` 列表，每项提供 `name` 和 `description`。未注册结构化类型时列表为空。 |
| `POST /api/runs` | 保留 `input`、可选的 `session_id` 和原有业务上下文约定。新增可选的 `output_type`，取值为当前应用注册的类型名。省略时使用普通文本。受理仍返回会话和运行标识。 |
| `Run.output_type` | 业务代码在本次执行中读取已选类型，按需安排业务预查、本次业务要求、上下文数据和保存后处理。选择类型不扩大任何工具或数据访问权限。 |
| `GET /api/runs/{run_id}`、`GET /api/sessions/{session_id}` | 同一次运行均返回 `output_type`、`answer`、`structured_output` 和原有状态。保留本次选择，即使运行最终失败也能识别原请求类型。 |

每次新提问独立选择类型。未注册的类型和调用方传入的 Schema 在受理前拒绝，不调用模型。无需额外的 `purpose` 参数。普通文本没有注册类型名，本规格约定查询时 `output_type` 为 `null`。

| 运行结果 | `answer` | `structured_output` |
| --- | --- | --- |
| 普通文本成功 | 有效正文 | `null` |
| 纯结构化成功 | 空字符串 | 校验通过的对象 |
| 正文与对象同时成功 | 实际说明文字 | 校验通过的对象 |
| 尚未完成、失败、停止或中断 | 当前可读的正文或空字符串 | `null` |

### 原生生成、纠正与结果提取

1. 普通文本沿用最终正文非空规则。只有工具调用前的引导语或空白内容时失败。结构化运行必须取得本次回复校验通过的对象，正文可选。正文中的 JSON、业务工具结果和上一次回复的对象均不能充当本次终稿。
2. 仅在指定结构的运行内允许与该结构对应的 SDK 内置输出工具。不能仅凭同名放行，也不能借此添加、替换或扩大业务工具授权。普通文本、后续提问和其他会话不继承这项放行。
3. 注册结构须在 Pydantic 首次校验时拒绝未声明字段、缺少必填项及类型不符，嵌套对象同样遵守各自声明。保留明确声明的可选字段和默认值。防止默认转换类型或丢弃未知字段后再误判为合格。
4. 校验错误由 AgentScope 在当前推理轮次和运行时限内反馈给模型。最终仍无合法对象、模型流截断或超时均不得报成功。模板不为纠正格式重启运行、重做预查或另行发起模型请求。
5. 原生最终消息的 `Msg.structured_output` 表示 SDK 校验所得对象。当前 Agent Service 基于流式事件重建消息，重建的消息可能没有该字段。模板须从可核对归属的原生最终消息或状态取得本次结果，按运行独立保存。不得把会话最新状态直接用于所有历史运行，也不得把 SDK 占位文字写入正文。

### 保存后回调与交付时点

模板在调用模型前检查本次运行绑定的回调。每次运行最多执行一次保存后回调。

| 绑定方式 | 普通文本 | 结构化运行 |
| --- | --- | --- |
| 无回调 | 允许 | 允许 |
| 仅旧版 `after_saved` | 传入正文 | 提示配置不兼容 |
| 仅统一结果回调 | 允许 | 允许 |
| 同时绑定两种回调 | 提示配置冲突 | 提示配置冲突 |

1. 运行中继续实时提供正文预览。结构化对象不分片交付。内部输出工具的调用、参数、结果、校验错误和纠正过程均不进入公开工具列表、事件、详情或历史。
2. 模板先验证回复有效，并确认回复、Agent 状态及本次结果已保存，再执行已绑定的回调。统一结果回调只读访问输出类型、正文和校验通过的对象，文本运行的对象为 `null`。回调可写入业务系统，不能改写保存、查询或追问所用的结果。
3. 待必要业务步骤成功、运行结果及成功状态确认保存后，模板才交付对象并推进 `context_head_run_id`。必要步骤失败则运行失败。可选步骤的失败由业务代码处理。停止、重试都不会撤销已完成的业务操作。
4. SSE 沿用 `run.ended` 通知运行结束。调用方收到通知后查询运行，以 `completed` 且有 `structured_output` 作为消费结构化终稿的条件。已展示的说明文字可能随失败记录保留，不代表运行成功。

### 历史、追问与重试

| 操作 | 可观察的行为 |
| --- | --- |
| 历史查询 | 按运行原样返回交付时的正文和对象。重启、修改或下线输出类型后仍可读取。查询不按当前 Schema 重验或补字段。 |
| 普通追问 | 接续最近一次成功运行的对话上下文。即使上次只有对象，也能直接追问其中内容，无需重新提交对象。本次省略类型时按文本回答。 |
| 失败、停止、中断 | 不交付对象，不推进追问起点。沿用已有正文恢复规则，重启只恢复已保存内容，不自动重发问题、调用工具或归档。 |
| `POST /api/runs/{run_id}/retry` | 新建运行，沿用原问题、业务对象引用、对话起点和原输出类型名，不接受替换参数。按当前授权、配置、筛选规则和同名 Schema 重新执行。类型已下线时拒绝重试并说明原因，保留原记录。 |

运行关联沿用 `base_run_id`、`retry_of_run_id` 和 `original_run_id`。SQLite 与 PostgreSQL 的交付、保存和恢复语义一致，沿用各自现有的存储与迁移约定。业务报告和原始业务数据由业务系统管理。

### 工具结果的可见范围

普通本地 Python 函数、HTTP／SDK 直连、静态 MCP 和 Nacos MCP 共用以下规则。原生工具中间件可以加工经过它的返回值。现有直连、MCP 调度和业务预查有各自的执行路径，模板须分别确保规则生效，并保留原有发起方、来源、授权、超时和调用记录。业务团队按工具提供筛选、转换、摘要或截取逻辑，文本运行和结构化运行都可使用。

| 模型自主调用的工具配置 | 模型可见结果 | 公开工具结果 |
| --- | --- | --- |
| 未启用新规则 | 沿用现有行为 | 沿用现有行为，包括流式展示方式 |
| 只指定模型侧 | 筛选后的结果 | 仅显示工具名称和执行状态，结果隐藏 |
| 分别指定两侧 | 按模型侧规则处理的结果 | 按公开侧规则处理的结果 |
| 明确声明共用 | 同一份筛选结果 | 同一份筛选结果 |

- 启用新规则时必须明确模型可见内容。仅声明公开侧不足以允许模型调用。新规则生效后不再从旧结果或原值补全任一侧。未启用时，已有直连函数仍通过 `public_result` 向模型与用户提供同一份结果。
- 业务代码主动预查时仍可取得获准的完整结果，按需选取数据交给模型。默认隐藏该次调用，仅在显式提供 `summarize` 时展示选定的摘要。保留原有业务调用和模型调用的授权差异。
- **交给模型的每个字段都必须允许向当前用户复述。** 隐藏工具详情无法阻止模型在正文或终稿中引用输入。业务代码负责说明数据范围、统计口径和证据缺口，模板不会自动将样本解释为全量数据。
- 对启用筛选的 MCP 工具，业务筛选函数可读取 `content` 和 `structuredContent`。优先使用有效的结构化数据，按需选择补充文本。模板不自动拼接两份内容，也不直接转发未经筛选的文本。

### 结果流转、长度和失败处理

1. **先收齐再筛选。** 启用新规则后，调用状态仍实时更新。原始分段和未筛选的元数据不得进入模型上下文、公开事件、持久化记录或 SDK 暂存的超长结果文件。结果收齐并处理后，一次性展示允许公开的内容。未启用的工具保留原有行为。
2. **两侧分别限制。** 先按业务规则处理，再按各自长度限制检查。文本仍超限时截取并明确告知接收方内容不完整。JSON 仍超限时只提示结果过大，不向任一侧发送残缺对象。不得单靠 SDK 的上下文截断来执行字段筛选或限制公开内容。
3. **一侧失败不覆盖另一侧。** 模型侧转换失败时向模型返回安全的工具错误。公开侧失败时保留调用状态，说明无法展示。两侧都失败也不暴露原值或原始异常。模板不因转换失败自动重调工具，必要步骤能否继续由业务规则决定。
4. **保存两侧各自的内容。** 模型可见结果随对话上下文用于追问。实时事件、SSE 补读、运行详情和会话历史只使用当时的公开工具结果。不得通过 SDK 消息、元数据或历史合并把隐藏字段重新带回公开内容。模板不额外保存筛选前的完整结果。规则变化只影响新调用，不会撤回已经公开的字段。

工具记录沿用 `status` 表达调用是否成功，新增 `output_status` 表达公开工具结果的展示状态。调用成功时仍可能没有可展示内容。启用新规则的工具在公开结果确定后，事件和历史中的状态及 `output` 含义一致。

| `output_status` | 公开的 `output` | 调用方如何理解 |
| --- | --- | --- |
| `available` | 筛选后的结果，可以是空数组或含空数组的对象 | 按业务工具说明判断范围，查询成功且数据为空可以明确表示零条 |
| `hidden` | `null` | 业务规则隐藏结果，仅保留调用信息 |
| `truncated` | 已截取的文本 | 内容不完整 |
| `too_large` | `null` | 结构化结果超限，无法完整展示 |
| `conversion_failed` | `null` | 公开侧转换失败，无法展示 |

无权访问、调用失败或超时由调用状态和安全错误区分，不能伪装成成功的空集合。展示状态也不能证明源数据是否完整。

## Testing Decisions

### 验收入口和判据

以现有 HTTP API 和 SSE 为统一验收入口。沿用运行、工具授权、归档、事件补读和重启恢复测试的做法，复用 `with_model`、`wait_run`、`replay` 等测试辅助能力。加载测试业务应用，保留真实 AgentScope 推理循环、工具分派、Agent Service 流式处理、保存和查询。在模型、下游 HTTP、第三方 SDK、MCP、Nacos 等边界模拟响应。异常场景可在归档和存储边界注入故障。

对照模拟模型实际收到的工具定义、消息、下游调用及次数、业务回调收到的内容、实时事件、补读事件、运行和会话查询结果。验证授权与筛选时，为原始数据、模型摘要和公开明细放入不同的可识别标记。检查输出和后续行为，不绑定内部类、私有字段、SQL 布局或中间件调用顺序。无需新增调试 API。

SQLite 和 PostgreSQL 均须实际验证保存与重启恢复。真实模型联调作为补充，未联调不影响本规格验收，也不能代替可重复的异常场景验证。

### 验收清单

以下各项已按工单 04 的验收记录逐项核对；逐项证据见文末「验证记录」。仅勾选有实际测试或命令证据的项。

#### 输出类型、生成与交付

- [x] **A01 类型发现与受理。** 分别加载未注册类型和注册两种类型的应用，核对 `output_types`。对同一问题切换类型，核对业务预查、模型请求和返回字段。未知类型和外部 Schema 被拒绝，模型与下游均未调用。
- [x] **A02 普通文本兼容。** 不传类型，核对原有流式正文、工具调用、文本回调和成功终态。只有空白或工具前引导语时不能成功或归档。查询中的 `output_type` 和 `structured_output` 均为 `null`。
- [x] **A03 纯对象及混合回答。** 通过正常流式服务分别生成纯对象、文字加对象，核对正文为空字符串或真实说明文字，运行和会话查询均返回同一合法对象，无 SDK 占位文字。
- [x] **A04 终稿归属。** 在已有成功对象的会话中依次提供正文 JSON、业务工具 JSON 和缺少本次对象的回复。缺少原生有效结果的结构化运行均不能成功，不复用上一次的对象。
- [x] **A05 严格校验与纠正。** 模拟缺必填项、嵌套额外字段、数字字符串冒充整数，再返回合法结果。核对模型收到校验反馈、默认值生效、同一次运行成功，预查和归档无重复。持续不合格直到限额耗尽时不交付。
- [x] **A06 工具授权与内部过程。** 对照结构化、文本及跨会话请求，确认只允许本次可信内置工具。同名替换或未授权工具不能执行。公开工具列表、实时事件、补读和历史均看不到内置工具调用及纠错内容。
- [x] **A07 回调兼容。** 按回调表覆盖两种运行的四种绑定方式。不兼容或冲突时模型调用为零。有效回调只执行一次，读取的值与查询一致，尝试改写对象不能改变归档前已保存的结果和追问内容。
- [x] **A08 交付时点。** 暂停必要归档，确认文字可见而对象未公开。分别让归档成功和失败，核对 `run.ended` 后的查询结果及追问起点，仅成功时交付并推进。可选步骤失败且业务已处理时允许完成。
- [x] **A09 不完整运行。** 分别模拟模型流截断、超时、回复或状态保存失败、终稿保存失败、停止及进程中断。核对无误报成功、无对象泄露、追问起点不变。无有效结果或前置保存未成功时不执行保存后回调。
- [x] **A10 默认模板与示例隔离。** 沿用项目导入边界检查，核对通用代码和默认助手不依赖示例。使用默认助手启动，确认 `GET /api/app` 的 `output_types` 为空、无示例工具，普通对话及历史可用，未创建示例业务表或写入示例数据。仅在测试应用注册自定义类型、工具和回调，验证其生效且不影响默认助手。

#### 历史与恢复

- [x] **B01 连续追问。** 先返回包含两个条目的纯对象，再省略类型追问第二项。核对模型请求包含正确的历史内容，当前按文本回答。插入一次失败运行后追问仍从最近成功处继续。
- [x] **B02 变更与重试。** 修改同名类型的字段和业务规则后查询、重试旧运行。旧对象原样保留，新运行使用原对话起点、原类型名和当前结构，重新授权与预查。下线该类型后仍可查历史，重试被拒且不调用模型。
- [x] **B03 SQLite 恢复。** 使用同一工作区与应用身份，保存不同的文本、结构化结果和两侧工具结果后重启。逐次核对详情、会话、事件补读和追问输入。未确认结束的运行标记中断，无自动重放业务操作。
- [x] **B04 PostgreSQL 恢复。** 使用已获准的 PostgreSQL 测试库独立执行 B03 的保存、重启、历史、追问和中断场景，核对与 SQLite 一致。仅运行 SQLite 用例不能勾选本项。

#### 工具结果筛选与展示

- [x] **C01 四类工具。** 让模型分别调用普通本地函数、HTTP／SDK 直连、静态 MCP 和 Nacos MCP 工具。对照模型请求、公开工具结果和追问，验证只提供模型结果、分开提供、显式共用三种配置。仅配置公开侧时不能把原值交给模型。
- [x] **C02 兼容与预查。** 未启用新规则时，验证原有工具流式行为与直连 `public_result`。业务预查能取得获准的完整结果，默认隐藏调用，显式配置 `summarize` 后仅展示公开摘要。
- [x] **C03 分段和回放。** 在第一段及元数据放入私有标记，暂停最后一段。状态实时可见，结果收齐并筛选后才展示一次。核对模型输入、实时事件、补读、运行详情和历史各自的可见范围。检查可恢复的运行数据及超长结果文件中没有私有标记。变更规则后重查旧记录，内容不变且下游无新增调用。
- [x] **C04 MCP 双重返回。** 让 `content` 和 `structuredContent` 同时包含重复字段、补充文字及私有标记。核对筛选逻辑能读取两者，两侧只收到选定内容，无自动重复拼接或原文透传。
- [x] **C05 长度与完整性。** 设置不同的两侧限制，分别验证摘要后合规、文本仍超限和 JSON 仍超限。核对接收方能识别不完整文本或过大对象，模型请求和公开记录均无残缺 JSON。
- [x] **C06 转换失败。** 依次令模型侧、公开侧、两侧转换抛错。核对成功侧可用，失败侧只获安全提示，调用状态可追溯，无原值、原始异常或自动重复调用。
- [x] **C07 空结果与不可用。** 用空数组、含空数组的对象、拒绝访问、调用失败、超时及隐藏结果对照查询。核对 `status` 与 `output_status` 分别表达执行与展示，结合 C05、C06 覆盖全部五种展示状态，只有明确查到零条时可据此报告无记录。
- [x] **C08 两项能力联用。** 在隔离的测试应用中，让工具返回已知总数的测试记录。模型侧取全量统计值，公开侧仅取部分明细。核对模型请求中的统计值覆盖全部记录，工具详情只显示选定明细，调用方取得的结构化终稿与两侧工具结果分别可辨。

### 验证记录

验收日期：2026-12-19（工单 04，impl-04；分支 `ticket/04-integrated-results-and-recovery`，基线 `d2a32b5`）。环境：Windows；Python 3.13.9；uv 0.9.26；`uv.lock` 锁定 AgentScope 2.0.12、Pydantic 2.14.4；SQLite 文件存储格式 2；PostgreSQL 15.0.17 专用测试库（连接串与凭据不记录）。

实际命令与结果（在 `backend/`）：

- `uv run --locked python -m unittest discover -s tests` → `Ran 413 tests in 314.299s`，`OK (skipped=6)`（未设置 `STORE_TEST_POSTGRESQL_URL`，仅既有 PostgreSQL 条件用例跳过）。
- `uv run --locked python -m unittest discover -s tests -p test_integrated_results.py` → `Ran 2 tests`，`OK`（C08：本地 + Nacos MCP、直连 + 静态 MCP）。
- `uv run --locked python tests/check_restart.py`（不设置 `STORE_TEST_POSTGRESQL_URL`）→ 8 窗口均输出 `sqlite` 并 `PASS`：原 5 窗口 `accepted`、`partial`、`preview`、`sdk-saved`、`committed`，新增 `delivered`、`candidate`、`filtered`。
- B04（设置 `STORE_TEST_POSTGRESQL_URL` 为专用测试库地址，不记录凭据）：`uv run --locked python -m app.migrate` → 退出 0；随后查询 `agent_app.alembic_version = 0004_run_results`、`agentscope.alembic_version = 0005_voice_profiles`、`server_version_num=150017`，`agent_app.t_run` 的 `output_type text` 与 `structured_output jsonb` 均可空。`test_store_postgres.py` → 4 tests OK（69.640s）；`test_storage_startup.py` → 8 tests OK（76.009s）；`test_business_database.py` → 6 tests OK（17.672s，含临时 PostgreSQL 业务 schema 迁移）；`python tests/check_restart.py`（同一 `STORE_TEST_POSTGRESQL_URL`）→ 8 窗口均输出 `postgresql` 并 `PASS`。
- 补充验证使用真实模型 `deepseek-flash` 和独立 SQLite。基于 `82ee9cd` 加[限定复验](review.md#r03r04-修复与限定复验)的工作区，在临时业务应用通过 `POST /api/runs` 发起两次 `report` 和一次普通文本请求，用运行详情及会话历史核对。三次均为 `completed`。两份报告均返回总数 12、高风险 4，普通文本运行的 `structured_output` 为 `null`。三次 `records` 工具调用均成功，公开记录仅包含 ID 11、12。临时服务与测试数据已清理。
- 评审修复合并 `7f55dec` 后复验（lead，2026-12-19）：合并树与修复提交 `f20aba2` 一致；全量 `uv run --locked python -m unittest discover -s tests` → `Ran 417 tests in 299.576s`，`OK (skipped=6)`；设置 `STORE_TEST_POSTGRESQL_URL` 后 `test_store_postgres.py` → 4 tests OK（101.779s），`tests/check_restart.py` 8 窗口逐一输出 `postgresql` 并 PASS（并发负载下 partial/committed 首次超时，降低并发后重跑通过，未改测试）；既有迁移与版本核查结果保持有效。
- 前置工单专项证据见 [01](issues/01-output-types-and-history.md)、[02](issues/02-structured-run-results.md)、[03](issues/03-tool-result-visibility.md)、[04](issues/04-integrated-results-and-recovery.md)。

逐项证据（测试路径相对 `backend/tests/framework/`，另有注明除外）：

| 验收项 | 证据与结果 |
| --- | --- |
| A01 | `test_output_types.OutputTypeHttpTests`、`OutputTypeDiscoveryTests`（列表/说明/隔离/启动校验/未知类型与外部 Schema 拒绝且模型零调用）；`test_structured_results.RequestSelectionTests.test_switching_types_in_one_session_changes_schema_prompt_precheck_and_result`。通过。 |
| A02 | `test_output_types.OutputTypeHttpTests.test_plain_text_follow_up_keeps_null_type_fields`；`test_archive` 的空白/引导语规则与 `test_runs`、`test_live_stream` 回归。通过。 |
| A03 | `test_structured_results.StructuredResultTests.test_pure_object_reply_completes_without_public_text`、`AnswerShapeTests.test_text_and_object_share_one_validated_result`、`...test_empty_object_is_a_successful_structured_result`。通过。 |
| A04 | `test_structured_results.AnswerShapeTests.test_text_json_tool_json_and_old_object_cannot_replace_a_receipt`、`AttributionTests.test_two_different_successful_candidates_in_one_reply_are_ambiguous`。通过。 |
| A05 | `test_structured_results.StrictValidationTests` 4 项（数字字符串绕过 SDK 参数修复、嵌套额外字段、截断 JSON、限额耗尽）。通过。 |
| A06 | `test_structured_results.TrustedToolTests` 7 项与 `RequestSelectionTests` 的保留名/同名 MCP 用例；`test_integrated_results` 与 `check_restart` 的 `delivered` 验证公开工具、事件、详情、历史均无 `GenerateStructuredOutput`。通过。 |
| A07 | `test_structured_results.CallbackTests` 5 项（双绑定冲突、结构化 + after_saved 不兼容、只执行一次、冻结快照、文本继续 after_saved）。通过。 |
| A08 | `test_structured_results.DeliveryTests` 3 项；`check_restart candidate` 验证候选已保存、回调未完成时进程中断后不交付且追问起点不前进。通过。 |
| A09 | `test_structured_results.IncompleteRunTests` 5 项、`AttributionTests.test_reply_save_failure_skips_the_callback_and_delivery`、`CandidateTransactionTests` 8 项；`check_restart candidate` / `filtered` 真实进程中断。通过。 |
| A10 | `test_imports.py` 4 项；`test_output_types.OutputTypeDiscoveryTests.test_default_application_and_independent_registries_do_not_leak`；默认助手回归在全量测试通过，未改 `app/business`、示例或依赖。通过。 |
| B01 | `test_structured_results.FollowUpTests` 2 项；`check_restart delivered` 重启后追问模型输入含一份“上一轮结构化结果”且不含内部工具，`candidate` / `filtered` 回到此前成功的文本。通过。 |
| B02 | `test_structured_results.RetryTests.test_retry_uses_the_current_same_named_schema_and_keeps_the_old_object`；`test_output_types.OutputTypeHttpTests.test_retry_rejects_a_retired_output_type_without_creating_a_run`；`check_restart` 各窗口重试沿用原类型名。通过。 |
| B03 | `tests/check_restart.py`（SQLite，8 窗口）逐次通过详情、会话、事件回读、追问与调用次数的重启核对；`test_sqlite_storage.py` 7 项（格式 2 创建、同格式重启、旧格式保护）。通过。 |
| B04 | 专用 PostgreSQL：`app.migrate` 退出 0，版本/列校验通过；`test_store_postgres` 4 OK、`test_storage_startup` 8 OK、`test_business_database` 6 OK；`tests/check_restart.py` 8 窗口 `postgresql` PASS。通过。 |
| C01 | `test_tool_results` 的 `RuleValidationTests`、`LocalToolResultTests`、`DirectToolResultTests`、`McpToolResultTests`（四类适配、三模式、启动校验、应用隔离）；`test_integrated_results` 在结构化运行中再次覆盖本地、直连、静态 MCP、Nacos MCP。通过。 |
| C02 | `test_tool_results.DirectToolResultTests.test_direct_without_rule_keeps_existing_public_result_behavior`、`...test_business_precheck_returns_full_value_hides_by_default_and_summarizes` 及既有流式回归。通过。 |
| C03 | `test_tool_results.VisibilityAndReplayTests`（`test_markers_are_confined...`、`...test_blocked_generator...`、`...test_rule_change...`、`...test_concurrent...`、`...test_begin_only...`）与 `test_live_stream.test_only_public_fields_cross_sse_boundary`。通过。 |
| C04 | `test_tool_results.McpToolResultTests.test_nacos_mcp_structured_and_content_are_available_without_auto_concatenation`、`...test_static_mcp_reads_content_when_structured_is_absent_and_same_mode`、定义变化/同名冲突/撤权用例。通过。 |
| C05 | `test_tool_results.LengthAndFailureTests`（双向字符限长、JSON 超限整份不发、SDK 令牌预算与安全提示、无泄漏）。通过。 |
| C06 | `test_tool_results.LengthAndFailureTests.test_conversion_failures_are_isolated_and_keep_call_success`、`CancellationAndValueTests.test_shared_conversion_failure_marks_both_sides_failed`、`...test_invalid_selector_return_types_are_conversion_failures`。通过。 |
| C07 | `test_tool_results.LengthAndFailureTests.test_empty_results_are_available_and_failures_have_null_display_fields`、`DirectToolResultTests.test_direct_rule_failure_statuses_are_safe`、`McpToolResultTests.test_model_then_revocation_blocks_filtered_mcp_call`、`VisibilityAndReplayTests.test_local_preflight_invalid_arguments_is_safe_for_filtered_tools`；五种 `output_status` 均有查询证据。通过。 |
| C08 | `test_integrated_results.StructuredToolIntegrationTests` 2 项：同一次结构化运行组合本地 + Nacos MCP（另组：直连 + 静态 MCP）；已知 12 条记录，模型请求含全量统计 `total:12`/`high:4`/`checksum:78`，公开工具结果仅含 id 11/12（或 12），回调/运行详情/会话终稿一致，内部输出工具不公开；`check_restart delivered` 验证重启后终稿可读且工具公开结果保持。通过。 |

验收无遗留项。B04 已在获准的专用 PostgreSQL 测试库验证，真实模型联调已作为补充项完成。

## Out of Scope

- 本次不交付示例应用、演示脚本、预置业务数据或具体业务系统的写入实现。
- 不另建推理循环、生成提示词协议、正文 JSON 解析器、Schema 校验引擎、纠错重试服务、工具执行引擎或会话记忆系统。
- 不提供调用方自定义 Schema、独立 Schema 版本库、输出类型管理页面、历史批量重筛或业务报告与文件管理。
- 用户身份、数据权限及历史访问授权由任务 05 承接，上下文容量和自动压缩优化归任务 06，完整审计与运行观测归任务 08，通用前端展示归任务 10。保留现有授权和正文预览行为。
- DataAgent 自主编写分析方法、动态脚本沙箱执行、业务统计算法、风险阈值和业务结论正确性由独立任务或业务应用负责。

## Further Notes

本规格覆盖 M13-02 和 M06-10。代码与业务数据归属沿用 [ADR 0004](../../docs/adr/0004-business-code-ownership.md)。沿用 ADR 0005、0006、0009、0010、0011、0012、0013 的运行、存储、授权与业务扩展约定。输出类型和终稿交付见 [ADR 0015](../../docs/adr/0015-structured-run-results.md)，工具结果规则见 [ADR 0016](../../docs/adr/0016-tool-result-visibility.md)。不兼容的结构变更建议由业务团队注册新名称。

技术设计阶段再确定注册与回调的具体签名、原生结果提取方式以及数据存储布局。
