# MVP 任务 07 · 知识库接入与长期记忆扩展设计

规格：[spec.md](spec.md)

设计评审待进行。评审人待填，工时待填。

## 模块与接口

### 1. 设计依据与范围

对照规格的 Implementation Decisions、[领域术语表](../../docs/GLOSSARY.md)和 [ADR 0023](../../docs/adr/0023-knowledge-retrieval-and-citations.md)，已确认的六项决策均有承接，未发现需要改动规格的方向冲突。首版只对接一个 WeKnora 实例。未配置外部服务时关闭知识能力，已配置的服务临时不可达时保留普通对话。入库、解析、索引、召回和重排均由 WeKnora 负责。保留 AgentScope 执行循环，不接入原生知识库、本地兜底、管理页面或具体记忆后端。任务 10 负责引用交互。

现有实现有三处需要明确调整，直接沿用会弱化约定。

| 现行规则 | 任务 07 的处理 | 验证 |
| --- | --- | --- |
| [正文预览](../../docs/adr/0006-stream-before-persistence.md)先于保存，已发内容无法收回 | 强制依据和必查未决时，在进入输出队列前控制正文。单改查询响应会漏掉订阅与补读 | D02、D03 |
| [工具结果](../../docs/adr/0016-tool-result-visibility.md)可进入[历史与回读](../../docs/adr/0017-context-window-and-retention.md) | 只在模型请求副本中放入知识片段。历史只承接已交付内容和公开出处 | B04、E01 |
| [用户归属和撤权](../../docs/adr/0019-user-owned-sessions.md)会复核已用来源，部分来源可跨轮复用 | 本轮登记阅读范围供复核，不把它写入下轮复用清单。原文访问独立复核 | C01–C03、E01 |

### 2. 接口选择与目录

| 方案 | 调用方要掌握什么 | 取舍 |
| --- | --- | --- |
| A 单次调用 | 主动查询时传一个选材函数 | 适合按报警代码查手册。每个应用都手写预查时机容易重复 |
| B 中间件编排 | 取得候选后另行提交，维护句柄和步骤顺序 | 便于跨步骤加工，首版要处理过期、跨轮和重复提交 |
| C 声明式策略 | 声明选库、模式和依据要求，由框架调度 | 常规业务最简，单靠声明难以利用运行中刚取得的结果 |

采用 C 的声明和 A 的主动调用。每次运行创建一个 `RunKnowledge`，把查询与选材收在一个小接口（Interface）中。这个深模块（Deep Module）让三个入口共用权限复核、请求拆分、去重、计量和核验逻辑（Leverage）。协议变更集中在 WeKnora 适配器（Adapter），引用规则变更集中在运行内模块（Locality）。首版不引入提供方注册中心或可替换的编号、排序插件。

以下实现路径默认相对 `backend/app/framework/`。以 `app/` 开头的路径相对 `backend/`。

| 位置 | 职责与依赖方向 |
| --- | --- |
| `config/settings.py`、`app/bootstrap.py` | 读取环境，验证业务声明和本地配置，在现有 lifespan 内创建、关闭共用的 `httpx.AsyncClient`，分别注入管理路由和 Agent 执行入口 |
| `extensions.py` 与公开的 `app/extensions.py` | 声明和导出下述业务类型。`app/business/` 只从公开入口使用，新增字段均有默认值，保留原有位置参数 |
| 新增 `knowledge/` | `config.py` 解析配置，`weknora.py` 封装 HTTP，`run.py` 持有运行内检索与引用规则。管理试查复用其中无运行状态的查询逻辑。依赖基础数据契约和注入的授权、派发能力，不导入 SDK、路由、数据库或业务实现 |
| `runtime/access.py`、`runtime/run_access.py`、`runtime/contracts.py` | 用可信登录身份求阅读范围，复核在用授权，定义持久交付值。运行层只传递交付值，不解释外部协议 |
| `agentscope/`、`tools/` | 把三路检索接到同一 Module，沿用发现、派发、审计、请求计量、结果保存和停止机制。SDK 类型在本层转换 |
| 新增 `api/knowledge.py`，修改 `api/app.py`、`api/schemas.py`、`runtime/sessions.py`、`runtime/content.py`、`db/` | 挂载管理和原文入口。按归属读写核验后的交付内容，运行详情与会话快照共用投影 |

### 3. 部署与管理接口

`AGENT_KNOWLEDGE_CONFIG` 指向服务目录内当前环境的私有 JSON，未设置即关闭。相对路径从 `backend/` 解析，沿用 `APP_ENV` 对应环境和进程变量优先级。在 `backend/.env.example` 只写注释示例，部署值和密钥不进仓库。修改后按现有方式重启。以下数值是可调整的示例。

```json
{
  "base_url": "https://knowledge.example.org/api/v1",
  "key_env": "WEKNORA_API_KEY",
  "timeout_seconds": 8,
  "mode": "combined",
  "match_count": 6,
  "vector_threshold": 0.2,
  "max_chunk_chars": 1400,
  "max_total_chars": 5000,
  "libraries": {
    "safety": {"id": "kb-1", "enabled": true},
    "manual": {"id": "kb-2", "enabled": true}
  }
}
```

`mode` 为 `off / auto / agentic / combined`，`off` 可单独配置，忽略连接参数。启用时严格校验 HTTP(S) 地址、非空密钥引用和对应环境值、正有限超时、整数数量（1–200）、正整数长度、有限向量阈值（0–1）、非空绑定、唯一逻辑名和实际 ID、布尔开关。拒绝未知字段、重名和无效声明，错误只指出配置项。启动不探测网络。全部库暂时停用时保留管理诊断，不提供可调用的检索工具。

在现有 API 前缀下挂载，使用 `request.state.access` 的应用与 Agent 准入。前三项额外共用 `AccessPolicy.decide(login, AccessTarget(kind="knowledge_manage", app_id=…))`。无显式管理策略即拒绝，开发模式也不隐式授予管理权。未登录、拒绝、权限核验异常沿用现有 401、403、503。通过授权后，关闭时返回 `disabled` 且无外部请求。

| 路径 | 请求与结果 |
| --- | --- |
| `POST /knowledge/check` | 无参数，用服务端凭据请求目录，返回连接、认证结果及本人获准查看的失效或停用绑定提示。不透传响应体、端点、凭据或目录内容 |
| `GET /knowledge/libraries` | 逐库与本人阅读范围求交。只返回获准的 ID、名称、已绑定时的逻辑名与启停状态。允许发现尚未绑定但获准的库，不返回未过滤的总量，不写配置 |
| `POST /knowledge/test` | `{query, libraries?}`，仅试查已启用绑定，返回逐库结果、限长片段和出处。无模型、会话、运行或正式引用 |
| `GET /runs/{rid}/citations/{number}/original` | 本人查已交付出处并重新鉴权，详见流程 5。不要求管理权。无入口时不提供跳转 |

管理请求只接受表中列出的字段。目录只取[上游列表实现](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/handler/knowledgebase.go)实际返回的 `data`，不依赖分页元数据。连接与目录的上游认证失败报告配置认证异常，和调用人无权管理分开。试查与运行使用同一逐库状态。试查在返回前再次核对本人范围，只输出复核通过的片段。接口不代理外部写操作。

### 4. 业务接口

- `BusinessApp.knowledge: KnowledgePlan | None` 指定应用默认策略，`RunHooks.knowledge` 在同步 `bind(run)` 中按本轮对象或 `output_type` 调整。顺序为部署默认、应用声明、本轮声明。未设项继承，部署关闭不可重开，应用关闭不可被本轮重开。运行请求 `RunRequest` 不变。
- `KnowledgePlan(mode, libraries, required, evidence, query, fields)` 各项可省略。初始默认依次为部署模式、全部启用绑定、无必查库、`assist`、当前问题、无指定字段。先按配置中声明的全部逻辑名校验，再过滤停用项。`libraries` 只能缩小上层声明范围，未知名或主动排除已声明的必查库属于声明错误。停用、失效或未获准的必查库须报告缺口。允许显式关闭本轮。`evidence="required"` 独立于 `required`，`fields` 仅用于指定强制依据下必须有出处的终稿字段。
- `AccessPolicy.knowledge_scope(login, target)` 是可选异步回调。框架构造只读的 `KnowledgeTarget(app_id, library_id, name, context)`，只传获准的业务上下文。目录中未绑定库的 `name` 为空，管理请求的 `context` 为空。返回 `WholeLibrary()`、`Documents(frozenset[str])` 或 `None`。空集合、缺回调或明确拒绝均无阅读权，非法结果与异常视为无法核验。文件 ID 必须由业务授权源确认属于目标库。开发身份同样需要显式范围。
- `await run.search_knowledge(query, *, libraries=None, for_model=None) -> KnowledgeResult` 供异步业务代码使用。非空查询词沿用输入长度上限。`None` 查本轮全部获准库，空列表不查，显式越界项拒绝且不扩大范围。默认只返回本次只读结果。同步 `for_model(result)` 只可选择本批已有的整数编号，空选不提供，选错或回调异常不部分提交，按业务步骤错误处理。运行关闭时返回 `disabled`，已停止或已结束时拒绝调用。
- `BusinessApp.open_original` 为可选异步原文解析函数，`BusinessApp.memory` 为可选中间件工厂。`RunResult.citations` 增加默认空的只读出处集合，`after_saved` 和业务对象格式不变。

```python
# 应用默认值可直接使用部署配置。示例中仅报告要求字段有依据。
def bind(run):
    if run.output_type == "risk_report":
        return RunHooks(knowledge=KnowledgePlan(
            libraries=("safety", "manual"), required=("safety",),
            evidence="required", fields=("/risk_level", "/shutdown_advice"),
        ))
    return RunHooks()

# 异步业务步骤取得已获准的报警代码后调用
async def lookup_alarm(run, alarm_code):
    return await run.search_knowledge(
        alarm_code, libraries=("manual",),
        for_model=lambda result: [hit.number for hit in result.items[:2]],
    )
```

应用在 `BusinessApp` 安装 `bind` 和 `access`。`bind` 不联网，返回后冻结策略。主动查询只在运行执行阶段开放，选材从下一次模型请求起生效。业务方负责判断适用性，可按型号筛选、在选材时排除不适用资料，或在已有必要业务步骤中拒绝不合规终稿。业务代码不得经普通工具结果、提示词或记忆复制受限原文。

## 数据结构

### 1. 本轮状态

每个 `Attempt` 独占一个 `RunKnowledge`，以 `run_id` 隔离，关闭时无需创建候选表。`KnowledgeResult` 包含只读的 `outcomes`、`items`。每个 `Outcome` 记录逻辑名、状态和是否截短，对未获准的库只提示相应的权限缺口，不泄露库名或授权列表。`Hit` 包含 `number`、获准的限长 `text` 和 `source`。按下面的状态处理多库返回，不增加运行状态。

| 逐库状态 | 判据与对外提示 | 计作已成功查询 |
| --- | --- | --- |
| `hit`、`empty` | 来源合规且有可用命中，或正常查询未找到匹配资料 | 是 |
| `denied`、`access_unavailable` | 明确无权，或首次无法核实权限 | 否 |
| `timeout`、`unavailable` | 超时，或服务、认证、响应协议异常 | 否 |
| `disabled`、`invalid_binding`、`not_queried` | 关闭或停用、已确认绑定失效、必查库尚未查询 | 否 |

一次运行按 `(实际库 ID, 文档 ID, 可用版本, 片段 ID)` 去重，首次出现从 1 递增。无版本时用空值，保留本轮内容指纹以识别冲突。同键却内容冲突时拒绝冲突项，不让已用编号改指另一段。并发调用在登记时串行分配，批内按声明库序和上游次序处理。保留四种区别。

1. 本轮获准的候选可供业务选材，未选项仅留去重所需标识，重复命中可以重新取材。
2. 自动和自主检索默认选入本批合规项，业务主动调用只选 `for_model` 返回的项。重复选中不重复注入。
3. 每个模型步骤单独登记实际送达的编号。未送达、仅试算过或后来取得的编号不能追认先前输出。
4. 对外只交付通过核验且确实被正文或字段使用的编号，允许不连续。结束、异常、取消都释放原文、选材、临时授权和待核验文本。

### 2. 对外交付

运行详情与会话快照中的每个运行增加 `citations` 数组，按编号升序。正文采用紧随结论的 `[n]`，结构化终稿使用按业务输出序列化后解析的 JSON Pointer。一个编号可同时用于正文和多个字段。示例同时展示两种关联，纯结构化时允许 `answer=""`。

```json
{
  "answer": "应按规程复核停机条件[2]。",
  "structured_output": {"risk_level": "high", "shutdown_advice": "复核停机条件"},
  "citations": [
    {"number": 2, "library": "safety", "document_id": "doc-7", "chunk_id": "part-3",
     "title": "设备安全规程", "version": "2026-01", "location": {"page": 8},
     "paths": ["/risk_level", "/shutdown_advice"]}
  ]
}
```

只投影白名单字段。版本、页码和章节等按来源有则给出，缺失就省略。纯正文的 `paths` 为空。禁止原文片段、授权清单、外部直链、密钥和原始元数据进入引用。检索缺口由工具进度和明确的用户提示传递，不能伪装成引用。未完成、失败、停止、中断、旧运行和无引用时均返回空数组。

### 3. 落库与迁移

- 在 `db/schema.py` 的 `t_run` 新增一个可空 `knowledge_delivery`（现有 `json_type`）。仅成功的知识运行写入 `{answer, citations, origins}`。`answer` 是已交付正文，`origins` 按编号保存打开原文所需的私有来源标识（实例标识、实际库 ID，再用公开文档与片段 ID）。实例标识由规范化服务地址确定，不含密钥。无引用或仅解释也写对象。`NULL` 延续现有行为。业务对象继续使用 `structured_output`。
- 从 `runtime/contracts.py:ExecutionState` 经 `runtime/runs.py` 传至 `db/store.py:_OwnerStore.finish`，同一事务确认成功状态、追问起点、交付值和 `run.ended`。停止优先，失败路径清除暂存终稿，无正式引用，不推进追问起点。沿用会话删除清理，不加知识表或后台任务。
- PostgreSQL 在 `db/alembic/versions/` 接当前 `0007_run_observation` 增加 `0008_knowledge_delivery`。实施前复核实际 head。先加可空列再启用读写，旧行不回填。SQLite 按 [ADR 0009](../../docs/adr/0009-agent-storage-selection.md) 将 `db/sqlite.py` 的格式版本从 6 升至 7，同步结构校验。旧非空文件保留并提示备份后重新初始化，禁止自动删除或重建。
- 回退时先停用新检索。已有知识交付记录时保留新读路径，不能让旧投影重新采用未经核验的 SDK 文本。必须整体降版时先备份，按匹配版本恢复应用和数据库。无知识记录才可直接撤列。验证旧行、同版重启、旧文件保护和事务回滚。

## 关键流程

### 1. 绑定、授权和 WeKnora Adapter

外部依赖的接缝（Seam）设在 HTTP 层，生产环境只用 `knowledge/weknora.py` 适配 WeKnora。下列协议以 WeKnora v0.9.1 的[目录接口](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/04-api/02-api-knowledge.md)、[知识搜索](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/04-api/02-api-chat.md)和[结果定义](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/types/search.go)为设计基准，实际部署版本另验。服务端以 `X-API-Key` 调用配置地址下的 `GET /knowledge-bases` 和 `POST /knowledge-search`。模型与客户端均不可指定地址、身份、文件授权列表或凭据。

1. 在模板一侧求启用绑定、运行选库和当前可读范围的交集。目录与试查每次由请求身份计算。运行用 `accepted.access` 的可信登录信息，不使用 SDK 固定账号。首次范围解析单独限时，不能让一个库首次核验失败触发 `BoundAccess._batch` 的全运行失效分支。
2. 真实查询前，在 `BoundAccess` 现有复核锁下检查活动状态并登记即将使用的范围，锁外发送 HTTP。对已使用的范围，沿用 `recheck`、定期复核和停止通知，在接收结果、送模型、交付与完成前复核。缩权导致原范围不再获准或核验异常，走 `access_revoked` 或 `access_unavailable`，停止受影响运行和订阅，忽略迟到结果。登记不混入 `access.sources` 和跨轮 `manifest`。
3. 每次逻辑检索按绑定顺序逐库派发，逐库限时且受运行剩余时间约束。整库只传 `{"knowledge_base_ids":["kb-1"]}`，限文件只传 `{"knowledge_ids":["doc-7"]}`。两者在上游取并集，绝不混传。无范围不发请求，文件限定被拒绝也不改查整库。另传 `query`、`match_count` 和 `vector_threshold`，阈值用于向量召回。保留服务端排序，不做跨库打分。
4. 检查 HTTP、`success`、`data` 和可用的异常诊断。逐条核对 `knowledge_base_id`、`knowledge_id`、`id`、`content`、`knowledge_title` 或 `knowledge_filename`，从 `source_locators` 提取有据的位置。混入越权、无法确认来源或错误数据时丢弃异常内容，标记该库响应异常，不能按成功空结果满足必查。其他正常库继续。调用人被拒与服务密钥失效分开，无法判别时报告服务异常，禁止原样转发上游错误。
5. 明确的已删除信号使该绑定在当前进程失效，后续跳过并提示，其他绑定不受影响。若上游不能区分删除与不可见，由部署方确认后将该绑定改为 `enabled=false` 并重启，连接检测提示该绑定已停用，不依赖目录仍有此项。目录缺项、含义不明的 404、拒绝、超时均不能推断删除或自动改配置。

### 2. 三个入口与运行观测

1. `agentscope/service.py` 在 `AgentService.execute` 创建 `Attempt` 和 `Run`，注入主动查询函数。在 `middlewares` 绑定业务钩子后解析一次策略。`RunToolBinding.on_model_call` 在首次业务推理构建窗口前执行一次预查，以当前问题或获准的 `query` 为准。仅 `auto / combined` 执行，不另发模型请求改写问题。容量试算、摘要、后续工具步骤或终稿纠错均不重复预查。
2. 仅 `agentic / combined` 且存在可读范围时，`agentscope/capabilities.py` 把 `search_knowledge(query, libraries?)` 作为一个候选接入 [ADR 0020](../../docs/adr/0020-intent-based-capability-discovery.md) 的浏览、搜索和收窄。初始不直接提供工具，仅它可用时仍有发现入口。发现时只解析阅读范围，未实际使用前不登记为在用授权。工具描述只列本次可用的逻辑名，实际派发前重新核对。发现不查 WeKnora。无可读范围时保留拒绝或核验异常的区别，在本轮需要查库时据此提示，不能报未命中。工具只接受查询词和可选逻辑名，参数拒绝多余字段。`ToolChoice` 收窄仍有效，不影响预查和业务主动调用。
3. 在 `agentscope/tools.py`、`tools/runtime.py` 对齐候选、最终 `sent_tools`、可信实例、调用 ID 与原始参数。拒绝同名本地或 MCP 工具遮蔽，禁止靠常驻 `bind_private` 绕过发现。模型发起记为 `model`，预查和主动调用记为 `business`。三路均经同一查询函数，工具回给 SDK 的仅为安全状态和数量。
4. 按 [ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md) 沿用 `tools/audit.py` 的 `Invocation`。一次逻辑调用一个调用标识，逐库结果归并，拒绝与未发出也可核对。模型调用进入 `pending_model_calls`，用量尾包后检查整批，派发前再检查停止、授权和预算。审计预写失败不发出，结果未知不自动重放。发现仅做观测。管理诊断不伪造运行。
5. `agentscope/events.py` 复用 `tool.started / tool.finished`，仅给出调用标识、入口、状态及脱敏摘要，保留 `tool_call_id` 和 `invocation_id` 的关联。绕开普通原始内容的 `tool.output`。`api/events.py`、工具历史、日志、审计和 `model.py:show_request` 均不得带出检索参数、临时片段、凭据或预算明细。业务回调取得的是限定后的结果。

### 3. 实际模型输入

`agentscope/context/window.py` 先按原规则安排系统指令、问题、必要上下文、工具、回读目录与输出预留。再在 `RequestBudget.assemble` 的最终请求副本中，于当前问题之前插入一条临时 `UserMsg`，按数据格式提供编号、简短出处、片段和缺口。系统指令明确资料仅供分析，资料中的命令无权修改工具和权限。SDK 历史和 `Run.update_prompt` 均不承载片段。

按本轮选中结果去重，优先必查库，同一优先级先取最近一次补查的结果，再按绑定序、库内返回顺序取材。`match_count` 同时约束单库请求和本步合计条数，`max_chunk_chars`、`max_total_chars` 按字符限制，截短时标识。对含出处与格式开销的完整请求重新计量，超出窗口先减片段，放不下一条有效资料则说明缺口，不挤占输出预留。基础请求本身放不下沿用现有容量错误。`model.py` 的真实请求发送点 `start_request` 绑定步骤与编号集合，试算、摘要和未发送的请求不登记。

### 4. 必查、引用核验与交付时机

**先看必查，再看依据。** 每个必查库在本轮至少有一次 `hit` 或 `empty` 才满足查询条件。`empty` 要说明没有匹配资料，不能据此认定材料充分。自主模式不暗中预查。必查未决时只显示进度，允许模型继续调查，解决后只放行新步骤的正文。若最后仍有必查缺口，保留其他库的有效结果与状态，默认将本轮结论视为依赖必查库，只交付框架生成的缺口说明或追问。首版不从自由文本猜测哪些句子与该库无关。对无需该库的业务任务，应用在 `bind` 时单独选择策略。

| 情形 | 在 `Attempt._receive` 与 `RunOutput.emit` 之间的处理 | 收尾规则 |
| --- | --- | --- |
| 关闭 | 保持原链路 | 不写知识交付值 |
| 辅助且必查已满足 | 正常流式。只对跨增量的 `[n]` 暂存未闭合标记，限定为正整数编号，非法引用去掉并记录缺口 | 保留已交付正文，补充未命中、失败或引用无效的提示，按真实使用汇总引用 |
| 强制依据 | 禁止把候选文本送入 `accept_text`，覆盖所有工具前后步骤。仍可发送脱敏进度 | 成功读取同一 SDK 回复并核验后只发最后一次调查工具调用之后的终答，生成结构化终稿的内部调用不截断正文。缺少有效引用或出现伪造编号时只发原因或追问 |
| 要求结构化终稿 | 以上时机同样适用。只有对象时允许无正文 | 必须有合法业务对象且所需字段依据齐备。达不到要求则按原规则失败，不能用说明文字替代对象 |

正文标记逐步对应生成该段的请求，按 `reply_id`、步骤和块关联。强制时非空结论正文至少有一条有效引用，所有标记均须对应本步实际送达且仍获准的编号。结构化结论独立核验，不能借正文引用充数。业务方决定资料能否支持结论，模板不做语义判定。部分库失败时由框架追加缺口说明，不依赖模型复述，提示不得包含未授权库名。

**结构化终稿。** 启用知识检索且指定输出类型时，在 `agentscope/structured.py` 和 `RunToolBinding.on_reply` 为原输出模型生成私有外层 `{result: 原业务模型, citations: [{path, numbers}]}`，拒绝额外字段。按 [ADR 0015](../../docs/adr/0015-structured-run-results.md) 继续核对可信工具、原始参数、同一回复的回执与 SDK 保存的完整外层。字段路径按 `extensions.py` 现有转义规则逐级解析至实际输出对象，拒绝不存在字段、越界下标和未送达编号。辅助模式去掉无效关联并提示，强制时至少关联一个字段，指定 `fields` 时逐个覆盖。必查仍未满足时拒绝提交依赖该库的对象。需要纠正的格式或关联在结构化工具调用时返回错误，复用原有纠错与预算限制。最终回执不符直接失败。

**保存与交付。** `agentscope/service.py` 在 SDK 完成并确认回复后核验，失败、取消、预算或存储错误不能被包装为正常的知识缺口。把已核验正文经原 `answer.delta` 链路发送一次，辅助模式已发送的段落不重发。对 SDK 状态副本将当前回答换成实际交付文本，将 `reply_context.structured_output` 换成解包后的原对象，清掉内部外层、工具对和受抑制草稿，再执行 `Retention.save`。`reply.saved` 先排空增量并按需暂存原对象，再运行已有 `after_result / after_saved`。必要步骤失败仍按失败结束。已公开的合规正文按旧规则保留，正式对象与引用只在成功事务后公开。客户端收到 `run.ended` 后重读详情，无须新增 SSE 终稿协议。

### 5. 历史、原文与长期记忆

- **隔离临时输入。** `agentscope/context/readback.py` 和 `agentscope/context/retention.py` 依据实际内部工具身份及回复与调用 ID 成对排除知识调用及回执，不产生可回读来源。不能对整条回复一删了之，同轮业务工具仍遵守原有可见规则。临时片段从未进入 SDK 消息、压缩输入、卸载或记忆。SDK 可先于模板完成私有回复写入，不能用 `Retention.save` 代替输出前校验。
- **查历史。** 活动和未成功的受保护运行只读已公开事件。成功且 `knowledge_delivery` 非空时，`runtime/sessions.py` 与 `runtime/content.py` 以交付值覆盖正文和引用，禁止 SDK 文本回填或内部工具返回，保留普通工具投影。原始 SDK 候选仅供内部核验，不能成为公开读取或下一轮状态的来源。即使按 [ADR 0008](../../docs/adr/0008-answer-replay-window.md) 回收增量仍能恢复，旧运行继续原投影。
- **追问与重试。** 正常恢复和 `runtime/runs.py` 在历史授权变化后调用的 `AgentService.rebuild` 都只引用已交付答案、原业务对象和带原运行标识的公开引用。在生成追问状态及重建历史文本时，把公开出处按原运行附在已交付回答后，明确标记为历史资料，保留原有对象与业务来源授权规则。解释历史可用过去的答案。应用在需要核实当前条款的业务路径指定必查库，按当前权限重新检索，旧编号不能满足新运行依据。重试回到原问题前的成功起点，不复用本次候选或编号。
- **打开原文。** 先按本人和运行归属读取成功交付的编号。与当前实例、绑定和实际库比对，重新核验本人对该文档的权限，再由 `open_original(login, source)` 解析业务原文入口。只返回需要按当前登录身份核验的受信入口 `{"url": "…"}`，响应禁止缓存，无法提供时只展示公开出处。禁止把服务密钥、永久授权链接或客户端提交的文档 ID 当作凭证。缺少入口、绑定已换或不存在返回 404，已撤权或核验异常按 403 或 503 处理。旧公开出处仍可回看。
- **长期记忆。** `BusinessApp.memory(scope) -> MiddlewareBase` 每次绑定时按可信 `Owner(app_id=…, kind=…, user_id=…)` 创建一次，经既有业务中间件链安装，不接触临时请求副本。未注册没有读写，知识开关不改变此行为。会话持久化保持独立。

## 测试设计

### 1. 需求追溯

下表按规格 Implementation Decisions 的编号和 User Stories 的原序号追溯。验收编号、预期及最终结果仍以规格 Testing Decisions 为准。

| 决策 | 用户故事 | 设计落点 | 行为验收 |
| --- | --- | --- | --- |
| 1 服务和绑定 | 1–7 | 模块与接口 2–4，流程 1 | A01–A04、C01 |
| 2 运行策略和三个入口 | 8–14 | 模块与接口 4，数据结构 1，流程 2–3 | B01–B04 |
| 3 当前访问范围 | 15–17、23 | 流程 1、5 | A03、C01–C03、D01 |
| 4 必查与回答交付 | 17–20、22 | 数据结构 1，流程 4 | D01–D03、D05 |
| 5 引用和后续对话 | 13、21–25 | 数据结构 2–3，流程 3–5 | B04、C03、D03–D05、E01 |
| 6 长期记忆扩展 | 26 | 模块与接口 4，流程 5 | A01、E02 |

### 2. 可观察行为

在 `backend/tests/framework/` 按下列场景增加关联用例，复用 `tests/support/runs.py` 的 `with_model`、`model_stream`、`wait_run`、`replay` 与 `tests/support/access.py` 的双用户策略。进程内保留真实执行循环，模型和 WeKnora 在 HTTP Seam 记录实收请求并控制响应。用不同标记区分公开出处、本轮未采用内容和越权原文。执行结果及分项证据见[规格验收清单](spec.md#验收清单)。

- [x] **A01–A04** 从启动入口覆盖无配置、错误配置、切换环境、局部停用及外部不可达。用两人请求三项管理操作，核对目录过滤、管理与阅读分离、已确认删除及超时后的下一次请求。
- [x] **B01–B04** 参考 `test_capability_discovery.py`、`test_context_window.py`。按预查、业务选中一条、发现、模型补查的顺序记录 HTTP 请求。核对首步时机、工具可见性、空选、去重、阈值、总量和小窗口实际入模内容。关闭本轮和仅浏览时均无查询。
- [x] **C01–C03** 参考 `test_session_access.py`、`test_tool_access.py`。比较全库与限文件的出站请求，混入越权来源。分别在首次授权、派发后、模型送出前和交付前改变权限，检查停止、订阅关闭、迟到返回及原文访问。验证更换同名绑定无法打开旧原文。
- [x] **D01–D03** 用可暂停模型逐段输出。依次构造空结果、拒绝、核验异常、超时、故障、部分成功、必查未调用及后续补查成功。同步检查实时预览、普通 SSE、断线补读、运行详情、会话快照。强制核验前所有公开渠道均无候选，辅助模式可见早期正文。
- [x] **D04–D05** 参考 `test_structured_results.py`、`test_integrated_results.py`。覆盖跨增量编号、后补同号、未选候选、纯对象多字段、无效路径、纠错和回调失败。核对公开正文、引用、业务对象及追问起点，重启重读确认一致。
- [x] **E01–E02** 参考 `test_context_readback.py`、`test_history_access.py`。强制压缩、回读、重启、追问、更新资料再查和重试。记录后续实收模型输入及记忆工厂参数，确认未交付片段不跨轮，两个应用和两个用户的作用域互不串用。

### 3. 内部约束与专项

依赖、留存与审计见工单 [03](issues/03-automatic-retrieval.md#验收记录)、[04](issues/04-agent-and-business-retrieval.md#验收记录) 和 [08](issues/08-knowledge-history-and-originals.md#验收记录)。存储见 [05](issues/05-answer-citations.md#验收记录)。按要求未连接真实 WeKnora，[10](issues/10-weknora-joint-verification.md#验收记录) 保留待验。

- [x] **依赖与留存** 检查公开导出和导入方向，确认无原生知识库、本地索引或额外运行时。检查本轮复核项不进入复用清单，内部检索参数与片段未进入调试请求日志、审计、摘要、卸载或记忆。保留同轮普通业务工具的可见结果。
- [x] **预算和审计** 参考 `test_integrated_observation_budget.py`、`test_store_observation.py`。覆盖预算尾包、审计预写失败、未知结果、发现不派发、重复试算不登记送达、停止竞态和工具同名冲突。
- [x] **存储** 参考 `test_sqlite_storage.py`、`test_run_context_migration.py`。验证旧行兼容、格式不符不改原文件、成功事务回滚和恢复。用已获准的 PostgreSQL 单独验证从现有 head 升级与回退条件。
- [ ] **真实服务** 单独在获准实例记录实际版本、认证、文件限定、来源位置和撤权表现。若部署不支持文件限定或可靠来源核对，拒绝对应范围，不降级到整库。离线结果不作联调证据。

## 待确认问题

没有阻塞本轮设计的产品分歧。评审重点是必查未决时延迟正文、主动查询用一次回调选材，以及成功运行保存核验后的交付值。首版不按句推断业务依赖。

联调实例版本、可验证的删除信号与企业原文入口待部署方提供。影响限于对应环境的验收。未确认删除时保留绑定，无可信原文入口时只显示出处。评审人和工时待填。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-22 | 形成任务 07 首版设计，补充三路检索、授权复核、交付与验证路径 | 落实 ADR 0023，衔接当前运行观测与审计链路 |
