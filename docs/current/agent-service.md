# Agent 服务与运行

## 职责

Agent 后端支持同一用户在同一应用的网页端与 API 端无缝接续对话。模板负责身份核验、会话归属隔离、请求受理、状态查询、SSE 事件恢复和上下文选择；AgentScope Agent Service 负责排队执行、消息持久化与 Agent 状态管理。部署准备见[首次部署准备](../first-deployment.md)，调用示例见 [HTTP API](../../README.md#http-api)。

应用装配入口 [`backend/app/bootstrap.py`](../../backend/app/bootstrap.py) 加载业务包导出的 `application` 实例。业务团队通过 [`BusinessApp`](../business-agent.md#开发业务-agent) 接入业务登录与授权规则，并声明提示词、工具、系统集成资源、中间件、Agent 子类、保存后回调和业务 HTTP 路由。

### 服务入口与配置

后端以服务根目录为配置边界，[`environment.py`](../../backend/app/framework/config/environment.py) 依据命令参数或进程环境变量 `APP_ENV` 选择运行环境（原生启动默认 `local`，容器镜像默认 `production`，[调试 Compose](../../backend/compose.yaml) 默认 `local`）。同名进程环境变量始终优先于文件配置；生产环境仅在显式设置 `APP_ENV_FILE` 时读取单个私有文件，详见[三环境配置](../releases/README.md#三环境配置)。

- **数据库与首管配置**：首次使用 `prepare` 核准专库或执行 `db-inspect` 时，脚本会显示实际生效的连接入口，并在服务端监听地址不同时另行提示（见[新建应用库](../first-deployment.md#新建应用库)）。轻量应用初始化首位管理员时，终端不回显输入并在密码不合规时保留已填字段仅重问密码；使用一次性文件或 JSON 模式时不进入交互提示（见[轻量应用首管初始化](../../backend/app/business/light/README.md#首次迁移与首管初始化)）。
- **用量与停机预算校验**：`AGENT_RUN_TOKEN_LIMIT` 为单次运行用量上限（留空仅统计；设置时为 `1` 至 `9223372036854775807` 的十进制整数）。`AGENT_SHUTDOWN_TIMEOUT_SECONDS` 控制停机排空与优雅停机共享预算（默认 10 秒，范围 1–60 秒），`AGENT_INTEGRATION_*` 控制应用级默认集成策略（详见 [`.env.example`](../../backend/.env.example)）。以上参数在启动、`scripts/listener.py` 预检和 Linux `check production` 阶段按各项约束校验；非法值会在停止旧进程前被拒绝，不影响原实例运行。Windows（`service.json` 的 `shutdownSeconds` 与 Job 窗口）与 Linux（`.runtime/<项目名>.wait-seconds`）启停脚本均依据该预算计算外层等待时长。
- **路由前缀**　本文以 `/api` 为例。自定义模式可配置 `AGENT_API_PREFIX`（以 `/` 开头，无空段或尾斜杠）。健康检查、助手 API、`business.router` 和 SSE 随前缀变化。静态页与深链接由宿主托管，[代理与鉴权](../business-agent.md#代理与鉴权)按模式设置。
  - 桥接固定 `/api`，将 `/api/agent/` 重写为 `/api/` 并透传 `app_session_<id>_<env>`。仅非生产原生回环可用 HTTP，容器拒绝回环地址。
  - 轻量固定 `/api/agent`，另外在 `/api` 挂载轻量应用。代理原样转发 `/api/agent/` 和 `/api/`，各模式都禁止向浏览器开放 `/mcp`。
- **双端启停脚本**：Windows 的 `service.ps1` 与 Linux 的 `service.sh` 统一调用服务根目录 `.venv` 下的 `app.serve`，支持 `run`（前台）、`start`/`restart`/`stop`/`status`/`logs`（后台托管，日志路径见 [backend/AGENTS.md](../../backend/AGENTS.md#验证与启停)）。切换前台与后台前应先停止旧实例，修改配置后后台实例需用 `restart` 生效。Linux 业务源码目录与[正式源码包](../releases/README.md#部署正式源码包)共用同一套 `service.sh` 生产命令，可直接由 systemd 或平台托管 `run production`。

## 业务规则

- **会话与尝试模型**：一个 `session_id` 标识一位用户在当前应用中的独立会话，一个 `run_id` 标识其中的一次执行尝试。每次新提问、重试或重新生成都会创建新的运行记录并保留历史尝试。
- **追问与重试分支**：普通追问沿用该会话最近一次成功运行（`context_head_run_id`）的上下文。重试沿用原问题的 `base_run_id` 与业务对象，并以 `retry_of_run_id` 指向直接来源、`original_run_id` 指向首次尝试；重新输入相同文本会创建新的原始运行。例如 A、B、C 依次成功后重新生成 B，新尝试 B′ 仍以 A 为起点：若 B′ 成功，后续追问接在 B′ 之后；若 B′ 失败、停止或中断，追问仍接在 C 之后。
- **交付与完成条件**：用户看到流式正文时，运行可能尚未收尾。只有当 SDK 完成消息与状态持久化、且必要的保存后回调（`after_saved` 或 `after_result`）执行成功后，后端才会提交 `completed` 并推进 `context_head_run_id`。普通文本运行若最终正文为空，则跳过回调并判为失败；结构化运行必须产出校验通过的对象，其说明正文可为空字符串。
- **并发与停止语义**：同一会话同一时刻最多只允许一个活动运行。停止请求提交后，在线收尾优先判为 `stopped`；停止不会撤销已派发到下游的工具操作，后续重试可能再次触发工具调用。
- **先流式预览、后异步落盘**：只有运行中的[正文预览](../GLOSSARY.md)允许早于持久化向前端展示；请求受理、运行状态、工具记录与终态全部先提交数据库再对外发布。正常结束、停止或异常失败时，后端先保存已收到的正文再提交终态。服务重启后仅恢复已持久化数据，未确认终态的运行一律标记为 `interrupted`，不会自动重发提问、重做工具调用或重复归档（见 [ADR 0006](../adr/0006-stream-before-persistence.md)）。

### 身份与会话归属

业务应用既可以通过[自定义认证策略](../business-agent.md#接入已有登录和权限)接入既有登录体系，也可以按需启用随附的服务端桥接或同进程[轻量应用](../../backend/app/business/light/README.md)（两者互斥且默认关闭）。一次登录对应独立的登录引用，运行、订阅和工具调用均持续复核该次登录与实时权限，不能借同一人的另一次登录延续旧请求。

`test` 与 `production` 强制采用 `AGENT_AUTH_MODE=required`，禁止使用 `development`，业务应用必须在 `BusinessApp.access` 装配 `AccessPolicy`，否则拒绝启动。后端仅信任经认证解析出的稳定用户编号，模型输出或提问内容中的用户字段不可改变执行身份，应用级凭据也不能替代员工身份。`development` 模式仅允许在 `local` 环境单人调试使用，统一以固定开发身份 `local` 执行（若配置了策略，仍按该身份调用授权判定）；正式用户与同名开发身份的会话严格隔离。

| 接口范围 | 准入与归属规则 |
| --- | --- |
| `GET /api/health` | 无需登录。返回应用名、版本、模型配置状态及非敏感的 `resources`、`mcp_service` 就绪状态；必要外部资源未就绪、已开启的 `/mcp` 未就绪或服务进入停机排空时返回 HTTP 503（`status="unavailable"`）。 |
| 轻量应用 `/api/auth/*`、`/api/admin/*` 与轻量业务路由 | 由轻量应用独立认证和授权，`POST /api/auth/login` 允许匿名请求。 |
| `/mcp`（默认关闭） | 仅服务间调用，独立于助手前缀与浏览器 Cookie。工具调用校验委托，写入须带操作号，仅需确认的写入校验 `app/confirmation`。 |
| `/api/business/*` 业务路由 | 校验应用准入；业务处理器通过 `principal_for(request)` 获取当前身份，自行校验业务对象与字段权限。 |
| 助手信息、会话、运行与 SSE | 同时校验应用准入与 Agent 准入。会话列表仅返回当前应用内本人的记录；详情、订阅、补读、追问、停止、重试和删除均按应用与本人归属严格过滤。 |

[`access.py`](../../backend/app/framework/api/access.py) 在读取任何受保护资源前完成身份与准入核验：认证失败返回 401，准入被拒返回 403，鉴权依赖故障或超时返回 503；通过准入后访问他人会话或运行统一返回 404，防止探测他人记录（见 [ADR 0019](../adr/0019-user-owned-sessions.md)）。

### 撤权后的历史与追问

| 权限变化场景 | 已交付历史与后续操作规则 |
| --- | --- |
| 失去应用或 Agent 准入 | 禁止读取助手历史、打开旧链接或重连订阅；若仅失去 Agent 准入，已获准的业务页面仍可正常使用。 |
| 仍具备助手准入，但失去某项数据权限 | 本人仍可回看历史已交付的正文、结构化终稿、公开工具结果与知识引用，并可要求助手解释旧结论；但打开原文、查询实时数据或重试原问题须按当前权限重新核验。 |
| 运行或订阅期间权限失效／核验异常 | 立即终止受影响的运行与 SSE 订阅，丢弃迟到结果，不交付成功终稿且不推进追问起点；权限恢复后由用户主动重新发起。 |

已交付历史的展示与模型上下文复用分别控制。配置了 `AccessPolicy` 后，每次成功运行都会连同[来源清单](../../backend/app/framework/runtime/manifest.py)一起持久化。追问或重试时，框架从目标成功起点逐项核对原来源、发起方和权限范围（仅供用户展示的工具结果不会送入模型）：

- 当所有来源仍可用且原范围全部获准时，直接复用该快照中的模型可见结果与历史摘要。
- 若任一来源被拒、已下线或清单无法安全核验，则放弃混合快照，改为仅从该成功分支的原问题、已交付正文和终稿[重建上下文](../../backend/app/framework/runtime/runs.py)（不带入历史工具明细、旧摘要或其他分支），超出窗口时[优先保留最近的完整轮次](../../backend/app/framework/agentscope/context/history_access.py)。
- 若权限复核出错或超时，直接停止本次运行。已通过校验的来源会在本轮的后续推理、工具返回及历史压缩前继续复核。

### 模型参数与分层提示词

后端在启动时分别校验业务声明的生成参数默认值与部署环境变量：`MODEL_GENERATION_PARAMS` 按顶层字段覆盖默认值（设为 `null` 表示取消该字段），`MODEL_MAX_TOKENS_FIELD` 指定发送输出长度时使用的字段名。业务推理、工具选择及工具返回后的推理共用当前应用参数，历史自动摘要沿用模型默认值。模型端点返回 400 或 422 时，运行直接失败并提示检查参数或工具定义，不自动重发。

每次推理前依次组装 05 平台执行契约、10 助手通用基线（PROFILE → SOUL → AGENTS）、30 业务提示词（BUSINESS → WORKFLOW → OUTPUT）、90 任务上下文。随后追加本次业务要求、运行环境、知识检索与引用（启用时）、可用能力，形成唯一一条系统提示词。工具用途和参数随本步 `tools` 提供。

按 [ADR 0035](../adr/0035-four-layer-prompt-bundle.md)，`BusinessPrompts(bundle="manifest.yaml")` 显式声明清单。[bundle.py](../../backend/app/framework/prompts/bundle.py) 校验路径、版本、摘要和业务三文件完整性，[manager.py](../../backend/app/framework/prompts/manager.py) 渲染并检查预算，[task_context.py](../../backend/app/framework/prompts/task_context.py) 只提供 `current_date` 和 `timezone`。每次运行绑定不可变快照，候选失败保留上一有效版本。`prompt_sources` 记录 `contract`、`agent`、`business`、`task_context` 和动态段来源，版本与预算见[运行观测](../business-agent.md#按运行号排查耗时和用量)。

在自动能力发现模式下，后端仅在存在候选工具或 Skill 时向模型暴露内部发现入口：用户主动询问助手能力时按页浏览简介（每页最多 5 项），面对具体任务时按意图检索并在下一步提供最多 3 个匹配候选；Skill 先暴露名称与用途，被模型选中后再按需读取 `SKILL.md` 与引用资料。内部发现与文档阅读步骤不进入公开事件和后续历史，真正执行业务工具或 Skill 脚本仍须独立鉴权（见 [ADR 0020](../adr/0020-intent-based-capability-discovery.md)）。

业务代码在运行期可通过 [`Run.update_prompt`](../business-agent.md#提供本次要求和业务数据) 动态更新本次业务要求与获准数据（下一次推理生效）：业务数据被封装在独立的临时用户消息中，仅供当前分析而不写入长期历史。追问以当前授权的业务对象为准；重试则恢复原问题、原对象引用和原起点，按最新提示词、参数和权限重新执行。

[本地调试](../business-agent.md#生成参数与本地调试)默认关闭。仅在 `local` 且 `AGENT_AUTH_MODE=development` 时允许 `--show-model-requests`，只输出运行代号、调用序号、阶段和计数。

### 运行观测与用量预算

每次运行以 `run_id` 串联单行 JSON 日志与持久化观测记录，内部按 `model_call_id` 区分各次模型请求、按 `invocation_id` 区分各次工具调用。模型步骤分别记录首次有效响应耗时（`first_response_ms`）与请求总耗时（`elapsed_ms`）；历史压缩耗时已包含其内部的摘要模型请求，业务预查按实际执行计时（排查方法见[按运行号排查耗时和用量](../business-agent.md#按运行号排查耗时和用量)）。

每次实际发出的模型请求（包括历史压缩与结构化终稿纠错）均只计量一次，仅累计模型端点明确报告的非负整数输入与输出 Token（零值有效，缺报部分保持空值而不以估算值补齐）。默认仅统计不限流；当部署配置 `AGENT_RUN_TOKEN_LIMIT` 与业务钩子 `RunHooks.token_limit` 同时存在时取较小值。累计已知用量达到上限后，在途请求可自然完成：

- 若此时已获得完整正文或合规结构化终稿，则继续完成校验、持久化与必要回调后正常交付。
- 若仍需发起新一轮推理、格式纠错或执行模型新提出的业务操作，则终止后续调用、令本次运行失败，并将 `budget_exceeded` 记入 `t_run.internal_reason`。重试会创建新运行并从零计量。

普通日志或可选观测表写入失败不会阻断业务交付，只会在后续快照标记 `details_complete=false`。删除会话时会一并清理运行汇总与步骤明细，同时保留独立的[工具调用审计](#工具调用审计)。

### 模型窗口与历史回读

模板依据[模型窗口配置](../../README.md#模型窗口)（默认总窗口 `1,000,000` Token）先扣除输出预留，再在业务中间件选定本步工具后[估算完整输入并调度压缩](../../backend/app/framework/agentscope/context/window.py)。接近触发阈值时，系统依次缩减可选能力、对较早历史执行[结构化摘要](../../backend/app/framework/agentscope/context/history.py)（摘要请求同样预留输出空间），并按需卸载超长工具结果；若必要内容仍超出窗口，则本次运行失败并保持原追问起点不变。

业务方可在 `ToolResultRule` 或 `OutputType` 的 `retain` 中声明需精确保留的关键字段，框架会按会话级或业务对象级[自动补入获准原值](../../backend/app/framework/agentscope/context/retention.py)（如切换到对象 B09 时仅沿用会话级基准，A08 的专属字段只在切回 A08 且仍获准时生效）。模型可通过内部工具 [`read_context`](../../backend/app/framework/agentscope/context/readback.py) 按引用和分页范围受控回读已卸载内容；后端会核验会话归属、成功起点、来源和当前权限，回读内容计入本步预算，且绝不向模型开放仅限用户查看的工具明细。

### 外部知识检索与引用

外部知识检索默认关闭（`AGENT_KNOWLEDGE_CONFIG` 留空时不依赖知识服务）。启用后，每个应用在每个环境中绑定一个 WeKnora 实例并按逻辑名映射多个知识库：WeKnora 负责文档解析、索引、召回与重排，模板负责访问控制、检索调度与引用核验。配置非法或密钥缺失会阻断启动，但知识服务运行时故障不影响普通对话。

首次推理前的自动预查、模型按需调用的 `search_knowledge` 以及业务代码调用的 `run.search_knowledge` 共享同一份[本轮检索状态](../../backend/app/framework/knowledge/run.py)。检索仅覆盖已启用、本轮选用且当前用户可读的知识库（若用户仅具备文件级权限，则只发送获准文件 ID）。返回结果经来源校验后在本轮统一编号，实际送入模型的片段计入上下文窗口。

| 策略条件 | 正文展示与依据核验行为 |
| --- | --- |
| 指定必查库 | 所有必查库都必须成功完成查询（正常空命中视为已查）；权限拒绝、超时、服务故障或响应矛盾均不满足必查条件，此时保留进度与其他库结果但不交付结论。 |
| 辅助检索（且必查已满足） | 普通文本实时展示；疑似引用编号待本步核验后输出，成对反引号内的代码保持原样，无效编号将被剔除并提示。 |
| 强制依据模式 | 核验完成前只展示执行进度。普通回答缺少有效依据时仅说明原因或追问；结构化终稿按业务声明的 JSON Pointer 路径校验字段出处，无法满足要求时运行失败。 |

最终交付的正文 `[n]` 与 `citations[].number` 精确对应，结构化字段通过 `paths` 关联引用；系统只交付本轮实际采用且核验通过的出处。临时检索片段不进入后续历史摘要与回读，后续追问仅可解释已公开答案及出处，如需核实最新规定须重新授权并检索。

[长期记忆中间件](../business-agent.md#注册长期记忆中间件)与知识检索相互独立，默认关闭；启用后按应用、身份类型和用户隔离，由业务方提供底层存储，开启知识检索不会自动写入长期记忆。

### 本地 Skill

`AGENT_SKILLS_DIR` 留空时不启用本地 Skill。Skill 包和 `enabled.json` 清单在仓库外独立维护，且目录须与 `AGENT_WORKSPACE_DIR` 隔离（容器部署使用[只读挂载路径](../package-skill.md#首次挂载)）。

每次运行启动时，框架按 [`enabled.json` 固定启用包的快照副本](../../backend/app/framework/agentscope/skills/catalog.py)；在宿主机更新清单或新版本包后，新运行立即切换至新版本，进行中的运行仍使用原副本不受干扰。服务端依据任务意图按需向模型暴露匹配项，模型选用后先读 `SKILL.md` 再按需读参考资料；只有清单显式开启 `allow_scripts` 并通过运行授权与确认策略后，才允许在隔离后端 Python 子进程中执行受信脚本（制包与部署见[离线 Skill 指南](../package-skill.md)）。

### 工具接入与结果展示

远程 MCP 工具支持[静态固定地址](../../README.md#按固定地址接入-mcp)与 [Nacos 动态发现](../../README.md#为业务-agent-准备-nacos-mcp-配置)两种来源，两者可同时启用；若出现同名服务，双方冲突项都会自动停用而不影响其他服务。静态清单在启动时加载，修改后重启生效。当远程工具的输入 Schema 相对进程首次核验通过的版本发生变化时，框架会冻结该工具（恢复原定义可重新启用，接受新定义须重启重新核验）。

- **发起方范围限制**：`tools` 定义业务代码可调用的 MCP 工具范围，`modelTools` 定义允许模型自主选择的子集；省略 `modelTools` 时静态来源仅限业务调用、Nacos 来源继承 `tools`，显式设为 `[]` 时两者均仅允许业务代码调用。Windows 环境下 MCP 客户端不复用空闲 HTTP 连接，每次请求重新建连。
- **Nacos 授权复核**　每进程一个配置客户端，每个获准服务版本一个 AI 订阅客户端（SDK 约每 10 秒查询一次）。首次取得有效配置后，展示工具及远程调用前均复读 Data ID，调用前另核对目标版本登记。并发请求共享在途查询，健康空闲时无额外轮询。配置读取被明确拒绝时停用全部 Nacos 远程工具。
- **发现与恢复**　启动读取配置后默认最多等待 5 秒，慢端点转后台发现。已验证端点首次刷新中断或超时可短暂沿用仍获准的绑定，连续两次失败则下线。后台默认每 30 秒检查，按 1、2、4 个周期退避，第 1、5、10 次及之后每 5 次失败告警，不自动重放业务调用。按 `stage`（`nacos_resolve`、`tcp`、`tls`、`mcp_session`、`tools/list`）和 `elapsed_ms` 排查。
- **双层授权与委派**：正式模式下，每次工具调用须同时满足应用绑定与当前用户的数据权限。框架在发送请求前与使用返回值前都会按实际来源、发起方、对象与最终参数复核授权，受限直连与 MCP 调用须携带本次短期委托；首次访问新目标被拒仅使本次工具调用记为 `denied`，只有成功返回的空集合才代表无数据。
- **工具结果筛选**：业务代码通过 `run.call_local`、`run.call_direct`、`run.call_mcp` 取得完整结果，默认隐藏调用明细，仅在传入 `summarize` 时向用户公开摘要。开放给模型调用的直连函数须注册到 `local_tools` 并声明 `public_result` 或 `ToolResultRule`（否则拒绝启动）。启用 `ToolResultRule` 后，模型侧与公开侧分别独立筛选、限长与隔离异常；公开侧转换失败时记录 `conversion_failed` 且绝不泄露原值（声明方式见[分别设置模型和公开工具结果](../business-agent.md#分别设置模型和公开工具结果)）。在调用记录中，本地与直连工具来源均记为 `local`，两类 MCP 工具来源均记为 `mcp`，发起方单独记录。

### 系统集成与受控外部资源

模板在 [`app/framework/integrations/`](../../backend/app/framework/integrations/) 提供零 SDK、零 Web 框架、零 ORM 依赖的系统集成运行时底座，全部公开类型经 [`app.extensions`](../../backend/app/extensions.py) 导出且不增加数据库表（见 [ADR 0029](../adr/0029-system-integration-runtime.md) 与[接入指南](../business-agent.md#接入受控外部资源与系统集成)）：

- **资源生命周期**　`BusinessApp.resources` 通过 `ResourceRegistry` 注册资源。每个应用实例独占 `AppResources` 和 `ExecutionSupervisor`。已启用资源按注册顺序初始化，必要资源失败会回滚并阻断启动，可选资源失败记为 `error`。退出时逆序释放。工具 `current_resource(name)`、路由 `resource_for(request, name)` 与钩子 `run.resource(name)` 共用同一实例。
- **就绪判断**　`/api/health` 根据注册和生命周期状态报告 `resources`，必要资源未就绪或服务排空时返回 503。它不主动逐个探测上游，不能据此断定业务请求一定成功。
- **执行策略**　`ExecutionPolicy` 对超时、并发、行数与响应字节设置范围，队列容量和等待毫秒数只要求非负，无统一最大值。`CallRunner.budget()` 只能收紧时限。并发拒载记为 `CONCURRENCY_EXCEEDED` / `not_sent`。
- **阻塞隔离**　`run_blocking` 通过 `BlockingExecutor` 隔离同步 SDK。超时或取消后调用方立即返回，后台线程退出才释放并发名额。`finish_with` 可延迟至最后一个调用结束后关闭资源。
- **受控 `HttpClient` 与直连守卫协同**：`HttpClient` 强制固定 Origin、禁止重定向／自动重试／环境代理／跨调用 Cookie，并对未压缩、`gzip`（含 RFC 1952 多段流）及 `deflate` 响应实施流式增量解压字节上限拦截。`@direct_tool(resource="...")` 直接绑定受控 `HttpClient`，在拿到并发槽位后、发包前执行 `before_http` 守卫（复核权限与委托、校验读写标记、写工具单次 `permit.arm()`/`permit.claim()` 并按剩余预算重算传输超时），保证排队超时或撤权时零发包且不提前消费写确认；开启 `propagate_correlation=True` 且目标同源时透传 `X-Agent-Run-ID` 与 `X-Agent-Invocation-ID`。原有 `@direct_tool(http=...)` 保持兼容。
- **查询与结果**　`QueryLimits` 校验分页上限与游标，支持 `truncate` 和 `reject`。`build_result_meta` 要求活动工具调用，使公开 `request_id` 对应工具审计。直接构造 `ResultMeta` 或 `ListResult[T]` 不会自动检查调用上下文。
- **异常映射**　`DependencyError`、`BusinessError` 和 `CapabilityUnavailableError` 按 `PublicErrorCode` 映射审计 `reason` 与 `upstream_state`。`unknown` 会提示“执行结果未知，请勿自动重试”，并触发写回执核对与本轮写阻断。
- **共享停机排空**：收到停机信号后，`AgentServer` 立即将 `/api/health` 置为 503、停止受理新请求并通过 `ExecutionSupervisor` 拒载新集成调用、唤醒排队等待者；Uvicorn 优雅停机与 `lifespan` 排空共享 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算，超时后取消可取消异步任务并逆序关闭托管资源。

### 内置 MCP Service 暴露端

模板在 [`app/framework/mcp_service/`](../../backend/app/framework/mcp_service/) 提供默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`）、零 `agentscope` 与零 ORM 依赖的服务间 `/mcp` 暴露端，基于锁定版本 `mcp==2.3.0` 的公开低阶 API 实现（见 [ADR 0030](../adr/0030-embedded-mcp-service.md) 与[接入指南](../business-agent.md#按需对外共享工具内置-mcp)）：

- **请求入口**　精确路径 `/mcp` 绕开 `RequestAccess` 和浏览器 Cookie。`MCPSecurityMiddleware` 依次检查服务可用性（503）、Bearer（401，附 `WWW-Authenticate: Bearer`）和路径（404）。仅 `local` 回环监听允许省略 Bearer。
- **传输与日志**　MCP 传输层按 `TransportSecuritySettings` 校验 Host（421）与 Origin（403）。服务清洗 `X-Request-ID`，对 `mcp.*`、`httpx`、`httpcore` 日志与堆栈脱敏。
- **同源编译与严格契约校验**：通过 `BusinessApp.exposed_mcp_tools` 声明对外工具，编译期自动剥离 `@direct_tool(resource=...)` 的仅位置客户端首参并在调用期注入托管 `HttpClient`；启动校验拒绝暴露旧式 `@direct_tool(http=factory)`、未声明策略、重名、保留名 `get_operation_receipt` 或非严格返回模型（须设 `extra="forbid"`、禁裸 `dict`/`Any`、顶层必含 `ResultMeta`）。
- **全环境委托、授权桥接与写确认防重放**：所有环境（包括 `local`）在每次 `tools/call` 均强制校验 `params._meta["app/delegation"]` HS256 JWT（支持独立 `AGENT_MCP_DELEGATION_SECRET` 或回退 `MCP_DELEGATION_SECRET`、多 `AGENT_MCP_ALLOWED_ISSUERS`、精确 `aud == AGENT_MCP_SERVICE_NAME`、必填字符串数组 `"scope"` 及自定义 `mcp_delegation_verifier`）。核验 `required_scopes` 后，用户委托默认桥接 `BusinessApp.access.decide`（工具级 `authorize` 优先）；服务账号一律禁写，且仅在钩子显式批准 `result_scope["public_only"] is True` 时允许只读。
- **写入与回执**　暴露任何 `WriteOperation` 工具时必须在启动阶段提供 `BusinessApp.mcp_receipt_provider`，框架自动注册只读 `get_operation_receipt(operation_id)` 按 `(application_id, subject_kind, subject_id, operation_id)` 隔离查询；所有写调用强制校验 `app/operation_id`，需确认写操作按原始 JSON 参数核对 `args_digest` 并经 `t_mcp_confirmation_jti` 原子消费一次性 `app/confirmation`（跨实例防重放，失败或取消不退回）。
- **结果裁剪与 15 项错误信封**：支持同步 `OutputPolicy` 复核、紧凑 UTF-8 字节计量（`AGENT_MCP_MAX_OUTPUT_BYTES`）与可截断 `ListResult` 的二分最长前缀裁剪（记 `size_limit`、保留可信 `total`、非空 `page_info` 重置游标）以及 `summary_builder`。HTTP 前置拒绝不进入工具错误信封。工具执行失败以原生 `isError=true` 与 `_meta["app/tool_error"]` 返回 15 项 `PublicErrorCode`、`UpstreamExecutionState`、`request_id` 与 `business_code`，`unknown` 状态强制附带“执行结果未知，请勿自动重试。”提示。
- **契约版本解耦与同仓 Nacos 发布**：对外版本由独立的 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION` 控制，开发期可通过 [`scripts/mcp_contract_snapshot.py`](../../backend/scripts/mcp_contract_snapshot.py) 守卫契约变更（不打入运行时镜像）。
- **注册与下线**　开启 `AGENT_MCP_NACOS_ENABLED=true` 后复用 `NACOS_BASE_URL` 与共享 `tools/nacos_sdk.py` 发布 `mcp-streamable` 元数据，同版本复用时核对规范化 Schema 与端点且冲突绝不覆写；默认 `AGENT_MCP_NACOS_REQUIRED=false` 下故障或冲突仅在 `/api/health` 报告 `mcp_service.nacos_status="error"|"conflict"` 而不阻断主应用，设为 `true` 时阻断启动。停机时同步撤销就绪、拒绝新入站调用、下线 Nacos 注册并随 `ExecutionSupervisor` 在共享预算内排空在途调用。

### 工具操作确认与写入恢复

业务团队必须在工具定义或受信配置中显式声明读写属性与确认策略；未声明策略或不满足写契约的工具既不向模型开放，也不能被业务代码调用。应用层可通过策略收紧确认要求，但不能放宽工具自身的确认级别（声明方式见[声明本地和远程工具](../business-agent.md#声明本地和远程工具)）。

- **串行确认与超时语义**：等待用户决定期间，运行状态保持 `running`。同一运行同时最多存在一个待确认项，业务写入严格串行，独立只读查询可并行。单项确认默认限时 120 秒（`AGENT_CONFIRMATION_TIMEOUT_SECONDS`），受整轮剩余时限约束，等待时间不计入工具自身执行超时。
- **提交决定与执行前复核**：本人通过运行详情、会话快照的 `pending_confirmation` 或 SSE 获取公开摘要后提交 `approve` 或 `reject`；相同决定重交幂等返回 200。收到同意后，框架在真正派发前重新核验运行状态、权限、绑定关系及业务 `recheck` 条件，若条件变化则拒绝沿用旧同意。未执行的调用不会把模型错误提示写入公开工具结果。
- **阻断与跨重试恢复**：用户拒绝、确认超时或写入结果无法核实时，本轮后续业务写入立即被阻断（仍允许获准的只读查询），必要归档受阻时不交付成功结果。重试同一问题时沿用原业务写入的 `operation_id`，先核查源端回执而不复用旧确认决定或自动重发；停止、失败或断线都不能推断未写入，须以源端真实证据为准（见 [ADR 0025](../adr/0025-tool-operation-confirmation.md) 与 [ADR 0026](../adr/0026-write-operation-identity.md)）。

### 工具调用审计

模板为本地业务工具、HTTP／SDK 直连、静态与 Nacos MCP 出站调用、内置 `/mcp` 入站调用、运行内知识检索及 Skill 脚本执行逐次落盘 `log_tool_audit`，记录可信主体、发起方、授权依据、派发状态与执行结果。入站 `/mcp` 固定写入 `source='mcp_inbound'` 与 `initiator='mcp_caller'`（支持 `owner_kind='service'`），由本端生成唯一 `invocation_id` 并关联调用方 `app/run_id`、`app/invocation_id`、本端 `request_id` 与 `operation_id`，绝不写入 `t_write_operation` 或保存令牌原文。知识检索每次共享一个调用号且不落盘查询词或原文片段；未公开预查、被拒和参数非法调用同样记入审计（能力发现、阅读 Skill、历史回读与摘要压缩仅记运行观测）。

出站调用的必要审计预写失败时禁止派发。预写后、派发前再次复核运行状态、权限、绑定与委托。发出请求后若丢失回执或更新失败，按 `operation_id` 与调用号向源端核对，不自动重放。

入站 `/mcp` 在调用结束时写审计。需确认的写操作在执行前已事务性消费确认凭证。审计落盘失败会记录 `stage=mcp_inbound_audit result=failed`，保留已完成的调用结果。生产环境应监控该日志，见[核对工具调用和业务回执](../business-agent.md#核对工具调用和业务回执)。

出站 MCP 在 `tools/call` 的 `params._meta` 中透传 `app/run_id`、`app/invocation_id`，受保护调用附加 `app/delegation`，写操作附加 `app/operation_id`，需确认写操作附加绑定原始参数与主体的 `app/confirmation`。工具请求号 `request_id` 仅取自响应约定的结构化字段，不用 HTTP 请求头替代。本地与直连函数执行期间可通过 `current_tool_call()` 读取 `run_id` 和 `invocation_id` 用于对账，二者不授予权限，也不能充当幂等键。写工具另取 `operation_id` 供源端去重和回执核验。

### 结构化终稿与工具结果状态

业务应用通过 `BusinessApp.output_types` 注册结构化输出类型，`GET /api/app` 按声明顺序列出各类型的 `name` 与 `description`。`POST /api/runs` 可选传 `output_type`（省略即普通文本），未注册名称、空白、非字符串或调用方私传 Schema 等未知字段均返回 422 且不创建运行；重试沿用原类型名，原类型已下线时返回 409。

启动时，框架校验根模型、所有嵌套模型及嵌套 `TypedDict` 均启用严格校验（`strict=True`）与禁止额外字段（`extra="forbid"`），且使用 `default_factory` 的字段必须开启 `validate_default=True`。运行详情与会话历史始终返回 `output_type`、`answer` 与 `structured_output`：仅 `completed` 的结构化运行返回校验通过的对象（`{}` 亦有效），其余状态为 `null`；成功回答可同时含说明文字与结构化对象，纯对象回答时 `answer` 为空字符串；历史记录按保存原样返回，不按新 Schema 重验。

公开工具记录通过 `status` 表示调用成败，通过 `output_status` 表示公开 `output` 的展示状态：`available`（可展示，含空集合）、`hidden`（按规则隐藏，`output` 为 `null`）、`truncated`（文本已截断）、`too_large`（结构化结果超限，`output` 为 `null`）、`conversion_failed`（公开侧转换失败，`output` 为 `null`）；调用失败、被拒或超时时 `output` 与 `output_status` 均为 `null`，`status` 仍记录调用状态。

回调契约方面，`after_result` 必须是接收单个 `RunResult` 的 `async def` 协程函数，`after_saved` 保留纯文本兼容契约（接收正文并返回 awaitable）；两者不可同时绑定，且结构化运行禁止绑定 `after_saved`，冲突会在模型调用前失败（详见[统一结果回调与 RunResult](../business-agent.md#统一结果回调与-runresult)）。

### 存储选择与会话历史

后端按 [ADR 0032](../adr/0032-project-environment.md) 与 [`startup.json`](../../backend/startup.json) 解析存储配置，默认选用 PostgreSQL。

- **PostgreSQL（正式与协作默认）**：测试、生产、轻量应用、登录桥接以及声明自定义业务表时均必须使用 PostgreSQL，并完成[单账号专库与目标核准](../first-deployment.md#数据库与运行身份)。生产默认只读校验（`validate`），独立 `db-migrate` 与已绑定 `auto` 启动共用 [`upgrade.py`](../../backend/app/framework/db/upgrade.py)，框架目标 [`0011_native_thinking`](../../backend/app/framework/db/alembic/versions/0011_native_thinking.py) 增加思考段、正文批次与会话投影索引。升级遵守[变更审阅规则](../../backend/app/framework/db/protocol_v2/README.md)。开发与测试环境的健康接口附带项目、环境和服务头标识，生产环境不返回这些标识。
- **SQLite（仅限本机单进程调试）**：独立本机开发可显式设置 `DATABASE_TYPE=sqlite`，数据保存在工作区（默认 `backend/.agent-workspace/`，可通过 `AGENT_WORKSPACE_DIR` 覆盖）内的 `.storage/agent.sqlite3`。当前格式为 10，启动时只支持从格式 9 事务升级。[`sqlite.py`](../../backend/app/framework/db/sqlite.py) 在发现文件损坏或格式不兼容时保留原文件并拒绝启动，需停服备份并移开 `.storage` 目录后重建空库。
- **隔离与切换**：SQLite 与 PostgreSQL 的数据各自独立，切换时不搬迁历史。本地与测试环境未配置模型时仍可查询本人已保存会话，发起提问或重试在通过鉴权后返回 `503 model_not_configured`；生产环境在启动预检阶段强制要求模型配置齐全。

## 页面与接口行为

| 操作 | 调用方可观察结果 |
| --- | --- |
| 受理提问 | `POST /api/runs` 接收 `input`、可选 `session_id`、`context` 与 `output_type`，返回 202、`session_id` 和 `run_id`。空输入、未知字段或非法输出类型返回 422，会话不存在返回 404，同会话已有活动运行返回 409。 |
| 助手信息 | `GET /api/app` 返回 `viewer_key`、`model_configured`、展示配置、工具列表与 `output_types`。网页通过 `X-Chat-Viewer` 回传 `viewer_key`，身份变化时在写入前返回 409 `viewer_changed`。 |
| 页面对象引用 | 声明 [`ContextPolicy`](../business-agent.md#关联页面对象) 后允许传入 `context`。无法校验或原样恢复返回 422，单次对象无权访问返回 403 `object_denied`（不影响其他已获准会话），核验异常返回 503。 |
| 会话与运行查询 | `GET /api/sessions/{sid}` 返回运行列表、活动运行、追问起点和恢复游标；`GET /api/runs/{rid}` 轮询单次运行。运行记录包含 `output_type`、`answer`、`thinking`、`structured_output`、`citations`、`pending_confirmation`、`confirmations` 与带 `output_status` 的工具记录。 |
| 知识库管理与原文 | 连接检测、目录和试查要求 `knowledge_manage` 权限（目录与试查还需本人阅读权限），试查不建会话；`GET /api/runs/{rid}/citations/{number}/original` 校验本人交付记录并实时复核文档权限后返回 `url`（无入口 404、撤权 403、依赖异常 503）。 |
| SSE 持续订阅 | 以快照 `cursor` 请求 `GET /api/sessions/{sid}/events?after={cursor}`，默认仅推已提交事件，追加 `&live=1` 启用实时正文预览；重连优先读取请求头 `Last-Event-ID`。 |
| 工具操作确认 | `POST /api/runs/{rid}/confirmations/{cid}` 提交 `{"decision":"approve"\|"reject"}`。首次有效决定或同决定重交返回 200，相反决定或失效返回 409，归属或标识错误返回 404，非法输入返回 422。 |
| 停止与重试 | `POST /api/runs/{rid}/stop` 在 `stopping` 时返回 202，需等待终态，已终止则返回 200；`POST /api/runs/{rid}/retry`（空请求体或 `{}`，无查询参数）沿原问题、起点、对象和输出类型创建新运行，历史引用无法恢复或原类型下线返回 409。 |
| 删除会话 | `DELETE /api/sessions/{sid}` 删除本人已结束会话并返回 204；存在活动运行时返回 409。 |

当模型未配置、受理期数据库不可用或事务提交确认丢失时，接口可能返回 503。客户端在受理结果不明确时应先查询本人会话历史再决定是否重试，避免重复提交；服务恢复时会将已提交但未派发的运行标记为中断。

### 正文订阅与恢复

默认订阅与实时订阅共享会话级的连续递增游标（SSE ID 形如 `{sid}:{seq}`）。每个 `answer.delta` 携带已持久化的一批正文，客户端按 SSE ID 去重后追加一次即可。

在实时模式（`live=1`）下，每次运行另维护从 1 开始的正文段序号 `n`，客户端按以下顺序维护“已保存前缀 + 待确认末段”：

1. **初始补读与就绪对齐**：先按默认模式处理历史补读事件；追平后服务端发出 `stream.ready`（无 SSE ID），告知当前 `cursor`、`active_run_id` 以及该活动运行已持久化的末段序号 `through`。收到新运行的 `run.accepted`（含输入、`base_run_id`、`retry_of_run_id`、`original_run_id`）时，正文序号重新从 1 开始计数。
2. **临时展示预览**：仅接收当前活动运行的 `answer.preview`（无 SSE ID），按序号 `n` 去重并暂存于待确认末段展示；识别 `stream.ready` 与 `answer.preview` 时须以事件名为准，不推进恢复游标。
3. **批次确认与前缀抵消**：收到 `answer.delta` 时，将该批 `text` 追加到已保存前缀，并移除待确认末段中落在 `first` 至 `through`（含两端）范围内的预览，保留序号大于 `through` 的后续预览（例如已预览 1=“甲”、2=“乙”，当首批确认 `first=1, through=1` 带回“甲”时，将其归入已保存前缀并保留“乙”，界面仍连续显示“甲乙”）。

两种模式均在注册后先复核准入再补读历史。权限失效时服务端停止补读并尽力发送无 SSE ID 的控制帧 `access.closed`（携带 `access_denied`、`access_revoked` 或 `access_unavailable`），发送阻塞时该帧可能丢失，重连前仍须核权。客户端收到后须立即关闭连接并停止自动重连，按[身份变化与权限提示](web-chat.md#身份变化与权限提示)处理。工具事件按 `invocation_id`（缺省时按 `reply_id` + `tool_call_id`）配对；确认状态通过 `confirmation.requested`、`confirmation.resolved` 推送，但断线重连后以权威快照为准。普通断线、收到 `reset` 或发现序号缺口时，客户端应关闭旧连接、丢弃待确认末段，重新核验身份并拉取快照后订阅，绝不自动重发提问。收到 `run.ended` 后重读运行详情与会话快照以获取终稿、结构化对象与最新追问起点；收到 `session.deleted` 后停止展示。

### 思考与模型配置

[思考策略](../business-agent.md#原生思考流与工具进度)由后端按运行确定。应用信息不返回开关或偏好键，提问、重试与确认携带 `thinking_enabled` 返回 422。旧预览头不生效。

收到非空推理信号才发布 `thinking.started`，正常结束时发布 `thinking.finished`，可附 `duration_ms`。按 `run_id`、`reply_id` 和 `block_index` 区分多轮中的各段。步骤按 `start_seq` 排列，未结束段随终态标为 `interrupted`。兼容的 `kind=outline` 只表示处理思路，不回填原文或计入思考耗时。

每次调用独立核验实际输入、工具许可和用户可见结果。受限时只提供状态与可得耗时。获准的 `thinking.delta` 以连续批号 `n` 单独落库，首批立即提交，后续按 100 毫秒、64 片或 4 KiB 先到者合批。会话事件仅存引用。思考不推进回答序号，前序思考尚未提交时后续正文随提交交付，避免预览乱序。

快照与运行详情的 `thinking[].text` 为空，`status` 为 `active`、`finished` 或 `interrupted`。段的 `body_status` 为 `available`、`status_only` 或 `expired`。可读段返回 `through` 和 UTC 毫秒 `expires_at`。快照、运行详情、正文分页及 `thinking.started`、`thinking.delta` 对可读段同时返回服务端剩余毫秒数 `remaining_ms`。用 `GET /api/runs/{rid}/thinking/{reply_id}/{block_index}?after=0&through=N` 读取到快照批号 N。每页至多 64 批或 64 KiB，`parts` 按批号返回 `n`、`seq`、`text`。下一页用 `next_after`，保持 N 不变。接口禁止缓存。分页及 SSE 发帧前均复核归属、当前策略、授权和期限。

先补齐活动段至快照批号，再从会话游标续订。历史段展开时按页读取。`THINKING_RETENTION_DAYS` 默认 30 天，期限从首批入库算起，过期拒读并后台清理。旧游标引用已清理内容时触发 `reset`。先升级宿主并退出旧连接，再迁移存储和启用写入，回退保留鉴权读取与清理，见[已有环境升级](../first-deployment.md#已有环境升级)。

私有推理不进入回答、复制内容、SDK 持久化历史、摘要或通用窗口预算估算。模型报告的实际用量照常统计。官方直连带工具定义时按 [ADR 0034](../adr/0034-native-thinking-stream.md) 配对协议字段，跨轮仅复用同一授权分支上已成功交付的公开消息对应的短期缓存，禁止从展示库回填。

工具用 `tool.output` 的 `progress_text` 报告实际进度，与 `output` 互斥。按 `invocation_id` 归属，快照保留 `progress: [{seq, text}]`。完成后不追加，重连按原游标补读。进度不进入回答、模型历史或复制内容。

### 超时与排查

每个活动运行与每条 SSE 订阅均由 [`rechecks.py`](../../backend/app/framework/runtime/rechecks.py) 独立定期复核权限（默认间隔 `AGENT_ACCESS_RECHECK_SECONDS=15` 秒），即使无在线订阅或连接空闲也会持续巡检。单批核验共用 `AGENT_ACCESS_TIMEOUT_SECONDS`（默认 5 秒），超时即视为许可无效；直连与 MCP 发包前的权限复核单独计时并计入整轮时限。

每次模型请求分别限制建连、首次有效响应和流式空闲间隔（默认 10 / 60 / 60 秒）。只有非空正文、可识别推理文本或有效工具调用增量视为进展，心跳与空帧不重置等待；执行工具期间不计模型空闲，工具返回后重新计算首次响应超时。单次 MCP 调用（`MCP_CALL_TIMEOUT_SECONDS`）与直连调用（`@direct_tool(timeout=...)`）默认限 20 秒，系统集成层受控客户端与排空另受 `AGENT_INTEGRATION_*` 和 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 约束，内层 `budget()` 只能收紧而不能延长外层剩余时限。

整轮运行默认总时限 600 秒（`RUN_TIMEOUT_SECONDS`），覆盖能力发现、所有模型与工具调用、SDK 保存及必要归档，持续输出不重置总时限，先到的时限生效。整轮超时提示“本次请求超时。”并保留已保存正文，权限核验、等待确认和预算耗尽按各自阶段提示；运维可按 `run_id` 在日志中查看 `stage`（`model_connect`、`model_first_response`、`model_stream_idle`、`run` 等）和 `elapsed_ms` 快速定位阶段（配置项总表见[运行与模型超时](../../README.md#运行与模型超时)）。

## 关键数据流

1. **受理入库**：[`api/runs.py`](../../backend/app/framework/api/runs.py) 完成鉴权与参数校验后，由 [`db/store.py`](../../backend/app/framework/db/store.py) 在事务内写入会话与运行记录，提交后再由 [`runtime/runs.py`](../../backend/app/framework/runtime/runs.py) 交给 [`agentscope/service.py`](../../backend/app/framework/agentscope/service.py) 执行。
2. **分域持久化**：AgentScope SDK 持久化消息与状态，模板记录会话、运行、事件、观测、确认、写操作与独立审计。SQLite 将全部表放在同一文件内以短事务串行写入；PostgreSQL 下分别落在 `agentscope`、`agent_app` 与可选业务 schema 中，各域维护独立迁移历史。
3. **正文封批与背压**：[`runtime/output.py`](../../backend/app/framework/runtime/output.py) 按运行、回复与内容块聚合正文。普通文本到达即触发预览，必查库与强制依据模式先核验后交付；批次满 100 毫秒、4 KiB 或 64 段（或切换块、遇到工具事件、收尾）时立即封批落盘，待写队列达上限时自动施加背压，提交回执丢失时按批次来源核对防重。
4. **快照读取与事件分发**：[`runtime/events.py`](../../backend/app/framework/runtime/events.py) 先登记订阅并捕获待确认末段，再按已提交进度补读；快照与补读仅包含已提交数据（SQLite 用显式读事务，PostgreSQL 用可重复读只读事务，避免阻塞会话行锁）。预览与在线订阅驻留进程内存，因此后端须保持[单实例、单 worker 部署](../../README.md#流式输出部署与回退)。
5. **内容合并与恢复**：[`runtime/content.py`](../../backend/app/framework/runtime/content.py) 对含知识交付记录的成功运行直接返回核验后的正文与引用，其余成功运行优先取已持久化回复块并由事件补齐缺失；失败、停止或中断的受保护运行由 [`runtime/sessions.py`](../../backend/app/framework/runtime/sessions.py) 仅读取已提交公开事件，避免带入 SDK 迟到数据，中断且缺终态的工具调用标记为结果未知。
6. **跨端接续**：[网页端](web-chat.md)与 API 端共用同一会话快照，后端自动从 `context_head_run_id` 恢复上下文，调用方无需回传历史消息。[ADR 0008](../adr/0008-answer-replay-window.md) 约定的增量回放窗口清理留待存储治理阶段实施。
