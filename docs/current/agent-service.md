# Agent 服务与运行

## 职责

后端让同一用户在同一应用的网页和 API 间接续对话。模板核验身份、限定会话归属，负责受理、状态查询、事件恢复和上下文选择。AgentScope Agent Service 负责排队执行、保存消息和 Agent 状态。首次部署见[登录与历史升级](../first-deployment.md#登录与历史升级)，调用示例见 [HTTP API](../../README.md#http-api)。

[装配入口](../../backend/app/bootstrap.py)读取业务包导出的 `application`。业务团队通过 [BusinessApp](../business-agent.md#开发业务-agent) 接入既有登录和权限规则，声明提示词、工具、中间件、Agent 子类、保存后处理和业务路由。

### 服务入口与配置

后端以服务根目录为配置边界。[环境加载器](../../backend/app/framework/config/environment.py)按命令或进程 `APP_ENV` 选择环境，进程同名值优先。生产只在指定 `APP_ENV_FILE` 时读取私有文件。原生启动默认选 `local`，镜像默认选 `production`，[调试 Compose](../../backend/compose.yaml) 默认选 `local`。各环境身份要求见[三环境配置](../releases/README.md#三环境配置)。

首次用 `prepare` 核准专库或执行 `db-inspect` 时，可核对[连接入口与 PostgreSQL 服务端](../first-deployment.md#新建应用库)。轻量应用[开通首位管理员](../../backend/app/business/light/README.md#首次迁移与首管初始化)时，终端先提示密码要求，输入不回显。密码无效时保留已填字段，只重问密码。使用一次性文件或 JSON 命令时不会转入密码交互。

每次运行的用量上限由 `AGENT_RUN_TOKEN_LIMIT` 设置，未设或留空时只统计。非空时填写 1 至 9223372036854775807 之间的十进制整数，单位为 Token。修改后重启即可生效，无需重新打包。Windows 和 Linux 在停旧进程前拒绝非法值，`status` 仍可检查原实例。Linux 生产预检与应用启动共用同一校验规则。

共享停机排空预算由 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 控制（默认 10 秒，范围 1 至 60 秒），应用级默认系统集成策略由 `AGENT_INTEGRATION_*` 环境变量配置（详见 [`.env.example`](../../backend/.env.example)），均在应用启动、`scripts/listener.py` 预检和 Linux `check production` 阶段按硬上限统一校验。Windows（`service.json` 的 `shutdownSeconds` 与 Job 停止窗口）和 Linux（`.runtime/<项目名>.wait-seconds` 动态等待记录）的启停脚本据此计算外层停机等待窗口，覆盖最长 60 秒排空预算。

本文用默认前缀 `/api` 举例。`AGENT_API_PREFIX` 必须以 `/` 开头，每个路径段仅允许英文字母、数字、下划线和连字符，不能有空段或尾斜杠。改成 `/api/agent` 后，探针改为 `/api/agent/health`，助手与业务接口、订阅和访问控制同步切换，原路径返回 404。网页、会话深链接和静态资源由宿主提供，见[代理与鉴权](../business-agent.md#代理与鉴权)。

Windows 的 `service.ps1` 和 Linux 的 `service.sh` 都从服务根目录的 `.venv` 运行 `app.serve`。[本机开发](../../README.md#启动开发服务)默认使用 `local`，也可指定 `test`。Linux 还支持 `production`。前台和后台共用监听地址和鉴权配置。

- `run` 在当前终端持续输出日志，按 Ctrl+C 停服。前台进程由当前终端管理，`status` 只查询后台记录。
- `start` 显示本次启动日志，健康检查通过后显示实际监听进程的 PID、环境和健康地址，交还终端。`status` 按启动记录核对进程归属和健康状态。同一环境和监听配置下重复 `start` 会复用健康进程。
- `logs` 先显示后台服务最近 100 行日志，再持续输出新内容。按 Ctrl+C 只退出查看，后台服务仍在运行。日志位置见[验证与启停](../../backend/AGENTS.md#验证与启停)。

切换运行方式前先结束原实例。修改配置后，前台按 Ctrl+C 再执行 `run`，后台用 `restart`，带上目标环境。变更绑定地址、端口或 API 前缀后，重复 `start` 会提示重启。

Linux 的[源码部署](../releases/README.md#部署正式源码包)在业务仓和正式源码包中使用相同命令。`install production` 只安装运行依赖。`check production` 可单独预检，`run production`、`start production` 和 `restart production` 启动前自动预检。systemd 或已有平台可直接托管 `run production`。

## 业务规则

- 一个 `session_id` 标识一位用户在当前应用中的一段会话，一个 `run_id` 标识一次尝试。每次提问、重试或重新生成都会新增运行，历史保留原有尝试。
- 普通追问沿用最近成功的状态。重试沿用原问题的 `base_run_id` 和业务对象，`retry_of_run_id` 指向直接来源，`original_run_id` 指向首次尝试。重新提交相同文字会创建新的原始运行。
- 看到流式正文时，运行可能仍在执行。SDK 保存最终回复和状态，必要的保存后回调（普通文本兼容的 `after_saved` 或统一结果回调 `after_result`）成功后，才提交 `completed` 并推进 `context_head_run_id`。普通文本最终正文为空时跳过回调并判为失败；结构化运行必须有校验通过的对象，正文可为空。
- 例如 A、B、C 依次成功，重新生成 B 时仍从 A 开始。若新回答 B′ 成功，下一次追问接在 B′ 后。若 B′ 失败、停止或中断，追问仍从 C 继续。
- 同一会话最多有一个活动运行。停止请求一旦提交，在线收尾时优先判为 `stopped`。停止不会撤销已完成的工具操作，重试可能再次调用工具。
- 只有运行中的[正文预览](../GLOSSARY.md)可先于保存显示。受理、状态、工具记录和终态都先提交再发布。正常完成、停止、超时或其他失败时，先保存已接收的正文，再发布终态。数据库暂时不可用时，终态确认可能晚于执行上限。
- 服务重启只恢复已保存内容，未确认结束的运行标为 `interrupted`。用户可能失去已看到但未保存的末段。服务不会自动重发输入、重做工具调用或归档。见 [ADR 0006](../adr/0006-stream-before-persistence.md)。

### 身份与会话归属

随附的[应用接入](../business-agent.md#接入已有登录和权限)可通过服务端桥接复用应用登录，或在本进程提供[轻量应用](../../backend/app/business/light/README.md)。开关互斥，默认均关闭。登录引用标识某一次登录，运行、订阅与工具使用时复核该次登录和当前权限，不能用同一人的另一次登录延续旧请求。

测试和生产环境默认使用 `AGENT_AUTH_MODE=required`，禁止使用 `development`，业务应用须装配 [AccessPolicy](../business-agent.md#接入已有登录和权限)。缺少策略时启动失败。后端从已验证的登录或用户委托取得稳定用户编号，提问正文或模型提供的用户编号无法改变执行身份。应用凭据不能单独代表员工。双用户模拟身份只在测试中提供。

本机开发示例预设 `development`，仅限 `local` 使用，所有请求使用固定开发身份 `local`。如果装配了策略，仍以该身份执行授权判断。登录失败不会切换模式。正式用户与同名开发身份的历史互不可见。

| 入口 | 准入和归属要求 |
| --- | --- |
| `GET /api/health` | 无须登录。返回基础信息及非敏感 `resources` 与 `mcp_service` 就绪状态；必要外部资源未就绪、已开启的内置 `/mcp` 未就绪或服务进入停机排空时返回 HTTP 503（`status="unavailable"`）。 |
| `/mcp`（可选，默认关闭） | 仅服务间调用，物理隔离于 `AGENT_API_PREFIX` 之外，不经过 `RequestAccess` 且不解析浏览器 Cookie；由 `MCPSecurityMiddleware` 执行 Bearer、Host/Origin 防护，并全环境强制核验 `app/delegation` 与 `app/confirmation`。反向代理严禁向终端用户暴露。 |
| `/api/business` 下的业务路由 | 核对应用准入。业务代码通过 `principal_for(request)` 取得身份，自行校验对象和字段权限。 |
| 助手信息、会话、运行与 SSE | 同时核对应用准入和 Agent 准入。列表和搜索仅含本人会话。详情、订阅、补读、追问、停止、重试及删除均按当前应用与用户限定范围。 |

[请求入口](../../backend/app/framework/api/access.py)在读取受保护资源前核验身份。登录无效返回 401，准入被拒返回 403，无法核验返回 503。通过准入后，访问他人的会话或运行与访问不存在的记录一样返回 404。链接、运行号和游标只用于定位。见 [ADR 0019](../adr/0019-user-owned-sessions.md)。

### 撤权后的历史与追问

| 变化 | 历史与后续操作 |
| --- | --- |
| 失去应用或 Agent 准入 | 不能再读取助手历史或发起执行，旧链接和重连也受限制。仅失去 Agent 准入时，已获准的业务页面仍能使用。 |
| 仍能使用助手，失去某项数据权限 | 本人可回看当时交付的正文、结构化终稿、公开工具结果和知识引用。可以解释旧结论，打开原文、查询当前值或重试原问题须按当前权限检查。 |
| 正在使用的权限失效或核验异常 | 终止受影响的运行和订阅，丢弃迟到结果，不发布成功终稿或推进追问起点。恢复权限后由用户主动发起。 |

查看已交付历史与复用模型上下文分别处理。配置授权策略后，成功快照连同[来源清单](../../backend/app/framework/runtime/manifest.py)一起提交。每次追问或重试从指定的成功起点逐项核对来源、发起方和原范围。仅供用户查看的工具明细不能自动送给模型。

- 所有来源仍可用且原范围全部获准时，可复用快照中的模型可见结果与摘要。
- 某个来源被拒、下线或清单无法安全使用时，丢弃混合快照，从该成功分支的原问题、已交付正文和终稿[重建上下文](../../backend/app/framework/runtime/runs.py)。不带入工具明细、旧摘要或其他分支。超出窗口时[优先保留最近的完整轮次](../../backend/app/framework/agentscope/context/history_access.py)。
- 核验依赖出错或超时则停止。已采用的来源在本轮继续复核，覆盖普通推理、工具返回后的推理和历史压缩。

### 模型参数与分层提示词

启动时分别校验业务默认值和部署配置。`MODEL_GENERATION_PARAMS` 按顶层字段覆盖默认值，`null` 取消该字段。`MODEL_MAX_TOKENS_FIELD` 决定输出长度使用哪个请求字段。回答、工具选择及工具返回后的推理共用应用参数，自动摘要沿用模型默认值。模型端点返回 400 或 422 时，运行失败并提示检查参数和工具定义，服务不会自动重发。

每次推理前，后端按 05 平台执行契约 → 10 助手通用基线（PROFILE → SOUL → AGENTS）→ 30 业务提示词（BUSINESS → WORKFLOW → OUTPUT）→ 90 任务上下文（日期、时区）组装基础正文，再依次追加本次业务要求、运行环境、知识检索与引用（启用时）和可用能力，形成唯一一条系统提示词。空的可选段会省略；工具用途和参数随本步 `tools` 提供，不在系统提示词重复列举。

基础正文来自 `backend/app/business/prompts/manifest.yaml` 显式声明的文件，清单记录优先级、贡献器、精确版本、内容摘要、必需性和启用状态，按 `BusinessPrompts(bundle=...)` 引入。一次运行在开始时绑定一份通过校验的不可变快照；运行中改文件或清单不会影响本次请求，下一次运行读取新的候选，候选无效时保留上一有效版本。业务三文件作为一组校验。任务上下文只渲染平台登记的可信变量（`current_date`、`timezone`），可用清单的启用位关闭该段。模型步骤的 `prompt_sources` 记录 `contract` / `agent` / `business` / `task_context` 与动态段版本，`prompt_bundle`、`prompt_segments`、`prompt_tokens`、`prompt_budget` 记录快照、逐段来源与预算。

自动模式下，后端只在有候选时提供内部发现入口。用户主动询问能力时按页浏览简介，每页最多 5 项。具体任务按需查找，下一次推理提供最多 3 个匹配候选。Skill 先给名称和用途，选择后才读说明。发现和内部阅读不进入公开事件或后续对话，执行脚本与业务工具仍须独立授权。用户问候或普通写作无需先查目录。详见 [ADR 0020](../adr/0020-intent-based-capability-discovery.md)。

业务代码通过 [`Run.update_prompt`](../business-agent.md#提供本次要求和业务数据) 分别更新要求和获准数据，下一次推理生效。数据放在单独的临时用户消息中，仅供分析。临时要求和数据不写入历史。追问以当前授权的业务对象为准，历史材料按[复用规则](#撤权后的历史与追问)处理。重试恢复原问题、对象引用和对话起点，重新授权、获取工具并预查，使用当前指令与参数。

[本地请求调试](../business-agent.md#生成参数与本地调试)默认关闭。仅在 `local` 且 `AGENT_AUTH_MODE=development` 时可追加 `--show-model-requests`，按运行代号和序号查看阶段与计数。

### 运行观测与用量预算

用受理时返回的 `run_id` 关联控制台 JSON 日志和持久化记录。同一运行内按 `model_call_id` 区分模型请求，按 `invocation_id` 区分工具调用。每次模型请求分别记录首次有效响应耗时和请求总耗时。历史压缩的耗时已包含其中的模型请求，业务预查按实际执行计时。参见[按运行号排查耗时和用量](../business-agent.md#按运行号排查耗时和用量)。

每次实际发出的模型请求只计一次，包括历史压缩和结构化终稿纠错。流式输出的多个片段、回复汇总和历史补读都不会重复计量。只累计模型服务明确报告的非负整数，输入和输出分开统计，零值有效。缺报时保留已知部分，不用窗口估算值补齐，也不因缺报阻止运行。

默认只统计。部署配置 `AGENT_RUN_TOKEN_LIMIT` 和[业务设置](../business-agent.md#设置单次运行的用量预算) `RunHooks.token_limit` 同时生效时取较小值。已知输入与输出之和达到上限时，允许在途请求结束，因此实际用量可能超限。

- 已有完整回答或合法终稿时，继续校验、保存和必要的交付回调。全部成功后才能完成运行。
- 仍需模型推理、格式纠错或执行模型新提出的业务工具或脚本时，停止新调用，运行失败。仅当预算导致运行失败时才将 `budget_exceeded` 写入 `t_run.internal_reason`。重试创建新运行，重新计量。

普通日志或可选观测写入失败时，运行仍可交付。观测写入失败会在后续可保存的快照中标记明细缺失，已知用量仍参与预算判断。重启后只读取已保存的事实。删除会话会清理运行汇总、步骤与资源记录，保留独立的[工具调用审计](#工具调用审计)。

### 模型窗口与历史回读

按[模型窗口配置](../../README.md#模型窗口)从总窗口扣除输出预留，默认总窗口为 1,000,000 token。模板在业务中间件选定本步工具后[估算输入并调度压缩](../../backend/app/framework/agentscope/context/window.py)。接近上限时先减少可选能力，再整理较早的历史，按需卸载长结果。[摘要生成](../../backend/app/framework/agentscope/context/history.py)复用 AgentScope 的结构化生成和摘要配置。摘要请求也要预留输出空间。必要内容仍放不下时，本次运行失败，保留上次成功的追问起点。

业务方可在 `ToolResultRule` 或 `OutputType` 的 `retain` 中声明需要精确保留的字段。模板按会话或业务对象[补入获准的原值](../../backend/app/framework/agentscope/context/retention.py)。例如切换到 B09 后，可以沿用会话级判定标准，A08 专属测量值仅在切回 A08 且授权仍有效时使用。

模型可用 [`read_context`](../../backend/app/framework/agentscope/context/readback.py) 按引用和范围回读已卸载内容。后端核对会话、成功起点、来源及当前权限，回读结果仍计入本步预算。仅供用户查看的工具明细不会因此开放给模型。接入见[复核历史来源和回读权限](../business-agent.md#复核历史来源和回读权限)。

### 外部知识检索与引用

知识检索默认关闭。`AGENT_KNOWLEDGE_CONFIG` 留空时，普通对话无需知识服务。启用后，每个应用在一个环境中连接一个 WeKnora 实例，可按逻辑名绑定多个库。WeKnora 负责文档、索引、召回和重排，模板负责授权、检索与引用交付。配置无效或缺少密钥会阻止启动，外部服务故障时普通对话仍可用。首次启用前按[联调清单](../../.scratch/knowledge-retrieval/issues/10-weknora-joint-verification.md)核对目标部署。

首次推理前的自动预查、Agent 发现并调用的 `search_knowledge` 和业务代码调用的 `run.search_knowledge` 共用[本轮检索状态](../../backend/app/framework/knowledge/run.py)。只查询已启用、本次选用且本人可读的库。仅有文件权限时只发送获准的文件 ID。返回后逐条核对来源，同一片段在本轮沿用同一编号，实际交给模型的内容计入当前窗口。

| 条件 | 正文和依据如何交付 |
| --- | --- |
| 指定必查库 | 每个必查库都要成功查询。正常空结果算查过并提示未命中。拒绝、超时、服务故障或矛盾响应不满足必查。必查未完成时保留进度和其他库的有效结果，暂不交付结论。 |
| 辅助检索且必查已满足 | 普通文字实时显示。可能是引用的编号等本步核验后再交付，成对反引号内的代码保持原样。无效引用会被省略并提示。 |
| 强制依据 | 核验前只展示进度。正文缺少有效依据时只说明原因或追问。结构化终稿按业务声明核对字段出处，无法交付合规对象时运行失败。 |

正文中的 `[n]` 对应 `citations[].number`，结构化字段通过 `paths` 关联。仅交付本次回答实际采用且通过核验的来源。追问可以解释原回答及其公开出处，临时片段不进入后续摘要和历史回读。需要确认当前规定时重新授权并检索。

[长期记忆中间件](../business-agent.md#注册长期记忆中间件)单独启用，默认关闭。每次运行按应用、身份类型和用户绑定。业务方提供记忆后端，开启检索不会自动写入长期记忆。

### 本地 Skill

`AGENT_SKILLS_DIR` 留空时不启用本地 Skill。包和 `enabled.json` 在仓库外管理，目录须与 `AGENT_WORKSPACE_DIR` 分开。原生开发建议填写绝对路径，相对路径从后端服务根解析。容器部署填写[容器内挂载路径](../package-skill.md#首次挂载)。

每次运行开始时按 [`enabled.json` 固定启用包的副本](../../backend/app/framework/agentscope/skills/catalog.py)。在同一挂载目录内更新清单或包后，新运行读取新版本，进行中的运行继续使用原副本。

服务端保留索引，按[当前任务](#模型参数与分层提示词)提供匹配项。模型选用后先读取 `SKILL.md`，再按需读取引用文件。只有显式启用 `allow_scripts` 并满足运行权限与确认要求后，才能运行包内 Python 脚本。脚本使用后端 Python 环境，仅部署可信代码。挂载、随包依赖与回退见[制作和部署 Skill 离线包](../package-skill.md)。

### 工具接入与结果展示

通过 [静态 MCP 清单](../../README.md#按固定地址接入-mcp) 或 Nacos 接入服务。两种来源可同时启用。发现同名服务后，双方的冲突项都会停用，其他服务继续工作。静态清单在启动时读取，修改后需重启。工具输入定义发生变化时，暂停调用受影响的工具，恢复原定义后可重新启用。接受新定义需重启并重新核验。

`tools` 限定业务可用的 MCP 工具，`modelTools` 限定模型能选择的子集。省略 `modelTools` 时，静态服务仅允许业务调用，Nacos 沿用 `tools`。两者显式设为 `[]` 时都只允许业务调用。Windows 上 MCP 客户端不保留空闲 HTTP 连接，后续请求重新建连。

正式模式下，一次调用要同时满足应用对发起方的授权和当前用户的数据权限。业务预查在取数前用 `run.authorize_data` 核对范围。框架按实际来源、发起方、对象和最终参数判定，并在发送前和使用返回值前复核。MCP 在途及结果使用期间保留原目标和契约。Nacos 断连时保留的绑定只说明应用可用范围，每次调用仍要核验用户。

受限直连及 MCP 调用须取得本次短期委托，公共调用也要显式放行。首次访问新目标被拒时，只影响本次调用，工具状态为 `denied`。只有成功返回的空集合才表示没有记录。业务应用与数据源负责限制实际行列范围，见[接入工具](../business-agent.md#接入工具)。

业务代码可用 `run.call_local`、`run.call_mcp` 或 `run.call_direct` 获取完整结果，只有显式提供的 `summarize` 摘要会进入对话。供模型调用的 [HTTP／SDK 直连函数](../business-agent.md#接入工具) 须注册到 `local_tools`，并声明 `public_result`，或在工具定义的 `result` 参数或 `BusinessApp.tool_results` 中为该函数配置 `ToolResultRule`；两者都未提供时启动失败。结果声明与操作策略独立，应用映射可按目标替换默认结果规则。未启用 `ToolResultRule` 的工具沿用原有 `public_result` 和流式展示。启用规则后，模型和公开两侧分别按规则筛选、限长，模型、实时事件和历史回放只使用各自筛选后的结果；公开侧转换失败时以 `conversion_failed` 标记且不展示原值。`BusinessApp.tool_results` 与 `ToolResultRule` 的声明、`"same"`、长度限制和失败隔离见[开发指南](../business-agent.md#分别设置模型和公开工具结果)。调用记录中，直连函数的来源为 `local`，两类 MCP 工具的来源均为 `mcp`，发起方另行记录。

### 系统集成与受控外部资源

模板在 [`app/framework/integrations/`](../../backend/app/framework/integrations/) 提供零 SDK、零 Web 框架、零 ORM 依赖的系统集成运行时底座，全部公开类型经 [`app.extensions`](../../backend/app/extensions.py) 导出，零数据库表结构变更，详见 [ADR 0029](../adr/0029-system-integration-runtime.md) 与[接入指南](../business-agent.md#接入受控外部资源与系统集成)。

- **应用级资源生命周期与分级就绪**：业务通过 `BusinessApp.resources` 向 `ResourceRegistry` 声明受控外部资源（`required=True/False`、`enabled=True/False`），每个应用实例独占一份 `AppResources` 与全局 `ExecutionSupervisor`。启动阶段按登记顺序探活并初始化：必要资源失败时回滚已启动资源并阻止应用启动；可选资源失败时记为 `error` 但允许主应用启动。退出阶段按逆序释放资源，单项关闭失败不阻断其余清理。工具内 `current_resource(name)`、业务路由 `resource_for(request, name)` 与运行钩子 `run.resource(name)` 共用同一资源实例。`/api/health` 返回非敏感 `resources` 状态映射；任意必要资源未就绪或服务进入停机排空时返回 HTTP 503（`status="unavailable"`）。
- **不可变执行策略与阻塞隔离**：`ExecutionPolicy` 定义应用级默认超时、并发、排队、查询行数与响应字节硬上限，`with_overrides` 只允许合法窄化或范围内调整，拒绝越界与非法值。`CallRunner` 提供单调只缩不延的 `budget()`、有界并发与排队拒载（`CONCURRENCY_EXCEEDED` / `not_sent`）；`run_blocking` 通过有界 `BlockingExecutor` 隔离同步阻塞 SDK，超时或取消后不阻塞调用方，但并发名额一直保留至后台线程真正退出后归还，`finish_with` 支持资源在最后一个在途调用退出后延迟收尾。
- **无状态受控 `HttpClient` 与直连守卫协同**：`HttpClient` 强制固定 Origin、禁重定向、禁自动重试、禁环境代理与无跨调用 Cookie，并对未压缩、`gzip`（含 RFC 1952 多段拼接流）与 `deflate` 响应执行流式增量解压字节硬上限拦截（不得超过 `policy.http_max_response_bytes`）。现有 `@direct_tool(http=...)` 保持向后兼容；新增 `@direct_tool(resource="...")` 直接绑定受控 `HttpClient`，在成功取得并发槽位后、紧邻发包前执行 `before_http` 守卫（复核权限/委托、校验读写标记、写工具单次 `permit.arm()`/`permit.claim()`，并在返回后按 `pause_execution_budget()` 重算传输超时），确保并发满、排队超时或排队期间撤权时零发包且不提前消费写确认。显式开启 `propagate_correlation=True` 且目标 Origin 匹配时透传 `X-Agent-Run-ID` 与 `X-Agent-Invocation-ID`。
- **受控查询、结果元数据与异常映射**：`QueryLimits` 提供前置请求校验、`truncate`/`reject` 裁剪拒绝及游标与总数完整性校验。`ResultMeta`、`build_result_meta` 与 `ListResult[T]`（字段 `result_meta`、`page_info`、`extra="forbid"`）在活动工具调用外拒绝构建，保证公开 `request_id` 与工具审计对齐。工具抛出 `DependencyError`、`BusinessError` 或 `CapabilityUnavailableError` 时，框架按 15 项 `PublicErrorCode` 自动映射至 `log_tool_audit` 安全 `reason` 与 `upstream_state`、返回脱敏文案（绝不泄露资源名或底层异常原文），并在状态为 `unknown` 时追加“执行结果未知，请勿自动重试”提醒、触发写入工具的回执核对与本轮后续写阻断。
- **共享停机排空**：`AgentServer` 收到停机信号后立即置 `/api/health` 为 503、停止受理并调用 `ExecutionSupervisor` 拒绝新集成调用、唤醒排队等待者；Uvicorn 优雅停机与 `lifespan` 在途排空共享 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算，超时后取消可取消异步任务并逆序关闭托管资源。

### 内置 MCP Service 暴露端

模板在 [`app/framework/mcp_service/`](../../backend/app/framework/mcp_service/) 提供默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`）、零 `agentscope` 与零 ORM 依赖的服务间 `/mcp` 暴露端，基于锁定的 `mcp==2.3.0` 公开低阶 API 实现，不新增第三方依赖，详见 [ADR 0030](../adr/0030-embedded-mcp-service.md) 与[接入指南](../business-agent.md#按需对外共享工具内置-mcp)。

- **路径隔离与传输防护**：开启后在同一进程固定挂载精确路径 `/mcp`（位于 `AGENT_API_PREFIX` 之外，零 307 重定向），完全绕开 `RequestAccess` 与浏览器 Cookie。外层 `MCPSecurityMiddleware` 执行常量时间 Bearer 校验（401 + `WWW-Authenticate: Bearer`，仅 `APP_ENV=local` 监听回环地址时允许省略，命令行 `--host` / `--port` 同步纳入回环与端口判定）、`TransportSecuritySettings` Host（421）与 Origin（403）防护、`X-Request-ID` 清洗隔离及面向 `mcp.server.*` / `mcp.shared.*` / `httpx` / `httpcore.*` 的日志与异常堆栈脱敏。
- **同源编译与受控注入**：通过 `BusinessApp.exposed_mcp_tools` 直接引用已声明读写策略的本地或直连函数（或 `ExposedMCPTool` 包装）。编译期自动剥离 `@direct_tool(resource=...)` 的仅位置客户端首参并在调用期注入受控 `HttpClient` 与守卫上下文，启动校验拒绝暴露旧式 `@direct_tool(http=factory)`、缺失策略、重名、保留名 `get_operation_receipt` 或非严格返回模型（须设 `extra="forbid"`、禁裸 `dict`/`Any`、顶层必含 `ResultMeta`）。
- **全环境委托、授权桥接与写确认防重放**：所有环境（含 `local` 与 `development`）在每次 `tools/call` 强制校验 `params._meta["app/delegation"]` 紧凑 HS256 JWT（支持独立 `AGENT_MCP_DELEGATION_SECRET` 或回退 `MCP_DELEGATION_SECRET`、多 `AGENT_MCP_ALLOWED_ISSUERS`、精确 `aud == AGENT_MCP_SERVICE_NAME`、必填单数字符串数组 `"scope"`、TTL/时钟偏差，以及自定义 `mcp_delegation_verifier`）。核对 `required_scopes` 后，用户委托默认桥接 `BusinessApp.access.decide`（对齐 `Permit` 校验、`PermissionError` 拒绝与 `AGENT_ACCESS_TIMEOUT_SECONDS` 超时，工具级 `authorize` 优先）；服务账号一律禁止写入，只读仅在钩子显式批准且 `result_scope["public_only"] is True` 时放行。暴露任意 `WriteOperation` 工具必须在启动校验阶段配置 `BusinessApp.mcp_receipt_provider`，框架自动注册只读 `get_operation_receipt(operation_id)` 按 `(application_id, subject_kind, subject_id, operation_id)` 隔离查询；所有写工具强制校验 `app/operation_id`，需确认写工具按原始未转换 JSON 参数核对 `args_digest` 并经 `t_mcp_confirmation_jti` 原子消费一次性 `app/confirmation`（跨实例防重放，失败/取消不退回）。
- **结果裁剪与 15 项错误信封**：支持同步 `OutputPolicy` 不变量复核、紧凑 UTF-8 字节计量（`AGENT_MCP_MAX_OUTPUT_BYTES`）与允许 `truncate` 的 `ListResult` 二分最长前缀裁剪（记 `size_limit`、保留可信 `total`、仅当 `page_info is not None` 时重置游标），以及超限自动丢弃的 `summary_builder`。全部失败以原生 `isError=true` 与 `_meta["app/tool_error"]` 返回 15 项 `PublicErrorCode`、`UpstreamExecutionState`、`request_id` 与 `business_code`，`unknown` 状态强制附带“执行结果未知，请勿自动重试。”提示。
- **契约解耦、同仓 Nacos 统一与优雅停机**：对外版本由独立的 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION` 控制，开发期可通过 [`scripts/mcp_contract_snapshot.py`](../../backend/scripts/mcp_contract_snapshot.py) 检查契约差异（不打入运行时镜像）。开启 `AGENT_MCP_NACOS_ENABLED=true` 后复用 `NACOS_BASE_URL` 与共享 `tools/nacos_sdk.py` 发布 `mcp-streamable` 与 `/mcp` 端点元数据，同版本复用时核对完整规范化 Schema、路径与协议方案，冲突绝不覆写；默认 `AGENT_MCP_NACOS_REQUIRED=false` 下故障或冲突降级不阻断主应用，仅在 `/api/health` 报告 `mcp_service.nacos_status="error"|"conflict"`，设为 `true` 时阻断启动。停机时同步撤销就绪、拒绝新入站调用、下线 Nacos 注册并随 `ExecutionSupervisor` 在 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 内排空在途调用。

### 工具操作确认与写入恢复

业务团队在工具定义或受信配置中显式声明读写属性和确认策略。未声明或不满足 MCP 契约的工具不会供模型选择，也不能由业务代码主动调用。应用可以收紧确认要求，不能放宽工具自身的要求。静态 MCP 和 Nacos 工具提示不代替应用声明；具体声明及签发配置见[业务开发指南](../business-agent.md#声明本地和远程工具)。

等待决定时运行保持 `running`。同一运行内至多有一个待确认项，业务写入串行办理，独立只读查询可并行。等待上限默认 120 秒（`AGENT_CONFIRMATION_TIMEOUT_SECONDS`），受整轮剩余时限约束，单次工具执行时限不消耗在等待上。本人可通过运行详情、会话快照中的 `runs[].pending_confirmation` 以及 SSE 取得公开摘要，再提交同意或拒绝。相同决定重复提交只返回已有决定；同意后框架重新核验运行状态、授权、实际绑定和业务条件。内容变化时不能沿用旧同意。未执行的调用不会把模型错误提示显示为工具结果。

拒绝、确认到期、写入结果无法核实时，阻止本轮后续业务写入，允许获准的只读操作继续；必要归档受阻时不交付成功结果。停止不撤销已派发的操作。重试沿用同一笔业务写入的操作标识，先核实原事实，不复用确认决定或自动重发。历史分别记录决定和执行事实；会话删除时清理用户历史，独立审计保留。无回执或结算未获确认时按真实证据核实，不能以停止、失败或断线推断未写入。参见 [ADR 0025](../adr/0025-tool-operation-confirmation.md) 和 [ADR 0026](../adr/0026-write-operation-identity.md)。

### 工具调用审计

模板为本地业务工具、HTTP／SDK 直连、静态与 Nacos MCP 调用、内置 `/mcp` 入站调用、运行内知识检索和 Skill 脚本执行逐次写入 `log_tool_audit`，记录可信身份、发起方、授权依据、是否派发和执行结果。入站 `/mcp` 调用固定写入 `source='mcp_inbound'` 与 `initiator='mcp_caller'`（支持 `owner_kind='service'`），由本端分配唯一 `invocation_id` 并将调用方 `app/run_id`、`app/invocation_id`、本端 `request_id` 与 `operation_id` 关联落盘，绝不写入 `t_write_operation` 或保存令牌原文。一次知识检索共用一个调用标识，审计不保存查询词或片段正文。未公开的预查、被拒绝和参数无效的调用也有记录。能力发现、阅读 Skill、历史回读和压缩只记运行观测。绕过模板直接访问数据源的操作由业务方负责审计。

必要审计写入失败时禁止执行。写入成功后，派发前再次核验运行状态、授权、绑定和所需委托。请求发出后丢失回执或无法保存执行结果时，保留已有线索，按操作标识与调用记录向源系统核实，禁止自动重放。结果是否向用户展示不影响执行结论。入站 `/mcp` 的工具审计在阶段 7 落盘（需确认写操作已在阶段 4 强依赖数据库原子消费 `t_mcp_confirmation_jti`），若阶段 7 数据库写入异常会记录 `stage=mcp_inbound_audit result=failed` 告警日志而不吞没已完成的调用结果，生产部署应对该告警配置监控。参见[核对工具调用和业务回执](../business-agent.md#核对工具调用和业务回执)。

MCP 在 `tools/call` 的 `params._meta` 中传递 `app/run_id` 和 `app/invocation_id`，受保护的调用另带 `app/delegation`。只从本次回执的约定字段取得 MCP 工具请求号 `request_id`，不能用 HTTP 请求号代替。本地和直连函数可在执行期间用 `current_tool_call()` 读取运行号和调用号。关联标识不能用于授权或业务去重。MCP 写入另传递 `app/operation_id`，要求确认的写入还携带绑定本次参数和主体的 `app/confirmation`；回执查询有独立授权。

### 结构化终稿与工具结果状态

业务应用可在 `BusinessApp.output_types` 注册可选输出类型。`GET /api/app` 的 `output_types` 按声明顺序列出 `name` 和 `description`，未注册时为 `[]`。`POST /api/runs` 可带可选的 `output_type`，省略即普通文本；未知名、空白、非字符串以及调用方传入 Schema 等未知字段返回 422，且不创建运行。`Run.output_type` 可供本次预查、提示词和保存后处理读取；重试沿用原类型名，类型已下线时返回 409。完整声明见[开发指南](../business-agent.md#结构化终稿)。

启动时检查输出模型和嵌套对象的严格校验、额外字段策略及声明的默认值。嵌套 `TypedDict` 的有效配置也必须禁止宽松转换和额外字段。使用 `default_factory` 时须开启 `validate_default=True`，让 Pydantic 每次校验实际返回值。

运行详情和会话历史中的每条运行都包含 `output_type`、`answer` 和 `structured_output`。`output_type` 保留本次选择（普通文本为 `null`），失败时仍可识别；只有 `completed` 的结构化运行才返回校验通过的对象（空对象 `{}` 也是有效对象），其余情况为 `null`。正文和对象可同时存在；只有对象的成功回答 `answer` 为空字符串。历史按保存原样返回，不按当前 Schema 重验。

工具的 `status` 表示调用是否成功，`output_status` 表示公开 `output` 的展示状态：`available` 可展示（含空数组或含空数组的对象）、`hidden` 隐藏（`output` 为 `null`）、`truncated` 文本已截断、`too_large` 结构化结果超限（`null`）、`conversion_failed` 公开侧转换失败（`null`）。调用失败、拒绝或超时时两字段均为 `null`；旧记录没有展示状态时也返回 `null`。`output_status` 只说明能展示什么，不证明源数据完整。规则声明与两侧转换见[工具结果筛选](../business-agent.md#分别设置模型和公开工具结果)。

回调方面，`after_result` 必须是可接收一个 `RunResult` 的 `async def`；`after_saved` 保留既有兼容契约（接收正文并返回 awaitable，可为 `async def` 或返回 Future 的同步函数）。两者只能绑定一个；结构化运行不支持 `after_saved`。冲突或不兼容在模型调用前失败，详见[开发指南](../business-agent.md#统一结果回调与-runresult)。

### 存储选择与会话历史

按[选库决策](../adr/0032-project-environment.md)和[环境声明](../../backend/startup.json)配置。进程覆盖所选私有文件，重启时重新加载。独立模板可用 `service.ps1 update local` 或 `bash service.sh update local` 同步缺项。默认使用 PostgreSQL。独立本机单进程可显式设置 `DATABASE_TYPE=sqlite`，声明模板业务表、启用轻量或桥接时必须选 PostgreSQL。`DATABASE_TYPE=postgresql` 需要完整的[连接与批准](../first-deployment.md#数据库与运行身份)。显式空值、连接或迁移失败阻止启动。

**本机调试**时，SQLite 仅用于单机单进程开发。从 `backend/` 启动时默认工作区为 `backend/.agent-workspace/`，可用 `AGENT_WORKSPACE_DIR` 指定其他目录。版本、工作区和应用身份不变时，重启后本人可查历史、补读事件并继续追问。

SQLite 只保证模板自行生成且未经人工修改的表结构，暂不支持跨版本自动迁移。[文件校验](../../backend/app/framework/db/sqlite.py)失败会保留原文件。文件损坏或格式不兼容时，先停服并备份整个 `.storage` 目录，确认需要空库后移开原目录再启动。

**正式部署**按[单账号规则](../../backend/app/framework/db/protocol_v2/README.md)核对归属、修订和权限。生产默认 validate，独立 `db-migrate` 与已绑定 auto 启动共用[迁移入口](../../backend/app/framework/db/upgrade.py)。开发和测试健康响应带项目、环境和服务头，生产不返回这些标识。

从旧共享版本升级 PostgreSQL 时，[`0005_session_access`](../../backend/app/framework/db/alembic/versions/0005_session_access.py) 保留旧会话的空归属，正式用户和开发身份都无法读取或认领。新会话在受理时写入应用、归属类别和用户编号。

[`0008_knowledge_delivery`](../../backend/app/framework/db/alembic/versions/0008_knowledge_delivery.py) 为 `t_run` 增加可空的知识交付记录。存在交付记录时，即使引用为空也会阻止撤列。[`0009_tool_confirmation`](../../backend/app/framework/db/alembic/versions/0009_tool_confirmation.py) 新增 `t_tool_confirmation`、`t_write_operation`、`log_tool_confirmation` 并扩展 `log_tool_audit`。[`0010_embedded_mcp_service`](../../backend/app/framework/db/alembic/versions/0010_embedded_mcp_service.py) 新增跨实例写确认防重放表 `t_mcp_confirmation_jti`（复合主键 `(created_by, issuer, audience, jti)`，无序列）并放宽 `log_tool_audit` 允许 `owner_kind='service'`，存在数据时拒绝降级。[0011](../../backend/app/framework/db/alembic/versions/0011_native_thinking.py) 增加限期思考段、正文批次及会话投影索引。SQLite 当前使用格式 10，在启动事务中升级格式 9。更早的文件保留并拒绝启动。即使未启用检索、写入工具或内置 `/mcp`，也须按存储升级规则处理。升级、备份与回退见[登录与历史升级](../first-deployment.md#登录与历史升级)。

**切换存储**时，两种存储各自保留历史，应用不会复制或同步数据。切回原存储后，须以原应用和相同归属身份访问本人会话。本地和测试环境缺少模型配置时仍可查询获准的历史。发送和重试通过身份、对象及操作授权后返回 `503 model_not_configured`。生产保留模型预检。业务团队自行管理的数据源不参与选库。

## 页面与接口行为

| 操作 | 调用方可观察到的结果 |
| --- | --- |
| 受理 | `POST /api/runs` 接收 `input`、可选的 `session_id` 与可选的 `output_type`。省略 ID 创建会话，省略类型按普通文本；返回 202 和两个 ID。未知字段、空输入、未知或非法输出类型返回 422，会话不存在返回 404，已有活动运行返回 409。 |
| 应用信息 | `GET /api/app` 返回 `viewer_key`、`model_configured`、页面展示内容、工具列表与 `output_types`。网页通过 `X-Chat-Viewer` 回传标记，身份不匹配返回 409 `viewer_changed`，不执行写入。该标记不授予权限。 |
| 对象引用 | 声明 [ContextPolicy](../business-agent.md#关联页面对象) 后可传 `context`。引用无法校验或原样恢复返回 422。受理与重试均按当前权限授权，单次对象拒绝返回 403 `object_denied`，不影响其他已获准的会话。核验异常返回 503。 |
| 查询 | `GET /api/sessions/{sid}` 返回运行列表、活动运行、上下文起点和游标。运行记录包含 `output_type`、`answer`、`thinking`、`structured_output`、`citations`、`pending_confirmation`、`confirmations` 和带 `output_status` 的工具记录。可单独轮询 `GET /api/runs/{rid}`。 |
| 知识库管理 | [连接检测、目录和试查](../business-agent.md#接入外部知识库)要求 `knowledge_manage` 授权。目录和试查还需本人阅读权限。试查不创建会话，不修改绑定。 |
| 打开原文 | `GET /api/runs/{rid}/citations/{number}/original` 核对本人已交付的引用、当前实例和库绑定，在解析入口前后复核文档权限。未接入原文入口时返回 404，撤权返回 403，核验异常返回 503。 |
| 订阅 | 使用快照的 `cursor` 请求 `GET /api/sessions/{sid}/events?after={cursor}`。默认只接收已提交事件，追加 `&live=1` 可提前显示正文。重连优先使用 `Last-Event-ID`。 |
| 操作确认 | `POST /api/runs/{rid}/confirmations/{cid}` 接收 `{"decision":"approve"}` 或 `{"decision":"reject"}`。首次有效决定或相同决定重交返回 200；相反决定或已失效请求返回 409，标识或归属错误返回 404，非法输入返回 422。决定已受理不代表业务写入成功。 |
| 停止与重试 | 向 `/api/runs/{rid}/stop` 发送 POST 只影响指定运行。202 表示正在停止，须等待终态。向 `/api/runs/{rid}/retry` 发送不带查询参数的 POST（空请求体或空对象），获得新运行 ID，并沿用原问题、对话起点与输出类型名。历史引用无法恢复或原输出类型已下线返回 409。 |
| 删除 | `DELETE /api/sessions/{sid}` 在有活动运行时返回 409。删除成功返回 204，两个入口都无法再读取该会话。 |

模型未配置、受理时数据库不可用或事务提交确认丢失都可能返回 503。若无法确认是否受理，先查询本人会话历史，避免重复提交。服务会核对未确认的事务，将已提交但未派发的运行标为中断。

### 正文订阅与恢复

默认订阅和实时订阅共用会话的恢复游标。每个 `answer.delta` 都是已提交的一批正文，按 SSE ID 去重后追加一次。实时订阅完成初始补读后，`stream.ready` 给出对应游标、活动运行及其已保存的末段序号 `through`。此后按运行内序号 `n` 显示 `answer.preview`。就绪帧和预览帧都没有 SSE ID。

例如预览 1、2 已显示“甲乙”。确认批次 `first=1, through=1` 带回“甲”时，把“甲”计入已保存前缀，保留预览 2 的“乙”。页面仍显示“甲乙”，只有已提交事件推进游标。下一次运行的正文序号重新从 1 开始。

两种订阅都在登记后先复核准入，再交付历史。权限失效时停止补读并清空待发内容。若连接可写，最后一帧为 `access.closed`，只含 `code`，没有 SSE ID，不写入历史。客户端应关闭连接、停止自动重连，根据[网页处理规则](web-chat.md#身份变化与权限提示)恢复。运行详情和会话快照可用 `error_code` 区分 `access_revoked` 和 `access_unavailable`。结构化终稿只从运行详情或会话快照读取。

收到真实的非空推理信号才发布 `thinking.started`，正常结束发布 `thinking.finished`，耗时 `duration_ms` 可省略。事件按运行、`reply_id` 和 `block_index` 关联。快照中的 `thinking` 只源于已提交事件，保留空文本，状态为 `active`、`finished` 或 `interrupted`。工具、确认和思考按首次公开事件的 `start_seq` 排序。思考不推进正文序号。先前思考事件还在等待写入时，后续正文直接随提交交付，重连也遵守这个顺序。

每次业务请求独立核验实际输入、工具许可与可见结果。获准的非空推理增量经单独的正文表提交，`thinking.delta` 带连续批号 `n`。首批立即提交，其后按 100 毫秒、64 片或 4 KiB 中最先达到的条件合批。会话事件只保存引用。无许可时只发边界，旧说明不回填。正式回答、跨轮请求、估算及压缩不含原始推理。

普通断线、收到 `reset` 或无法确认片段连续时，关闭旧连接、丢弃未确认末段，重新验证身份并读取快照，确认允许后再订阅。慢订阅积压超限只重置该连接。`confirmation.requested`、`confirmation.resolved` 通知确认变化；断线后以当前快照中的待确认项为准，不从旧事件重新激活请求。收到 `run.ended` 后查询运行终稿与最新会话，收到 `session.deleted` 后停止展示。具体字段和旧版兼容方式见[订阅与恢复](../../README.md#订阅与恢复)。

### 思考与模型配置

模型参数、固定模板与本机测试见[原生思考流与工具进度](../business-agent.md#原生思考流与工具进度)。仅服务端决定模型请求。应用信息不再返回切换能力、预览或偏好键。提问、重试和确认携带客户端思考控制参数返回 422。旧预览头不生效。

快照与运行详情的 `thinking[].text` 为空。段的 `body_status` 为 `available`、`status_only` 或 `expired`。可读段返回 `through` 和 UTC 毫秒 `expires_at`。快照、运行详情、正文分页及 `thinking.started`、`thinking.delta` 对可读段同时返回服务端剩余毫秒数 `remaining_ms`。用 `GET /api/runs/{rid}/thinking/{reply_id}/{block_index}?after=0&through=N` 读取到快照批号 N。每页至多 64 批或 64 KiB，`parts` 按批号返回 `n`、`seq`、`text`。下一页用 `next_after`，保持 N 不变。接口禁止缓存。分页及 SSE 发帧前均复核归属、当前策略、授权和期限。

活动段先补齐至快照批号，再从会话游标续订。历史段展开才按页读取。过期或失权不返回正文。过期时间由首批入库时间和 `THINKING_RETENTION_DAYS` 决定，默认 30 天。清理后的旧游标触发 `reset`。先升级宿主并退出旧连接，再迁移存储和启用写入。回退保留兼容的鉴权读取与清理任务，见[升级与回退](../../.scratch/thinking-stream/design.md#7-升级与回退)。

工具通过 `tool.output` 的 `progress_text` 报告实际进度，与 `output` 互斥。按 `invocation_id` 归属，快照保留 `progress: [{seq, text}]`。完成后不追加，重连按原游标补读。进度及思考正文都不计入回答、模型历史和复制内容。

### 超时与排查

每个活动运行和每条订阅独立[定期复核](../../backend/app/framework/runtime/rechecks.py)，默认间隔 `AGENT_ACCESS_RECHECK_SECONDS=15`。无人订阅、连接空闲或持续出字时仍会检查。登录或准入失效会阻断同一登录的相关运行和订阅，其他登录各自核验。

每批核验共用 `AGENT_ACCESS_TIMEOUT_SECONDS` 指定的时限，默认 5 秒。受理时包含身份解析、准入和对象校验。运行中覆盖在用范围和新增目标。超过截止时间的许可无效。直连 HTTP 和 MCP 的发送前核验单独计时，计入整轮执行时限。

每次请求模型分别限制连接、首次有效响应和后续流空闲，默认依次为 10、60、60 秒。非空正文、可识别的推理或有效工具调用增量算进展，心跳和空帧不延长等待。只有等待模型的时间计入空闲。工具结束后再次调用模型，重新计算首次响应时间。

MCP 和 HTTP／SDK 直连的单次调用时限默认为 20 秒。MCP 通过 [`MCP_CALL_TIMEOUT_SECONDS`](../../README.md#运行与模型超时) 设置，直连函数通过 `@direct_tool(timeout=...)` 单独设置。超时或停止后，下游仍可能完成已发出的操作。未收到确认时记为结果未知，模板不会自动重放。系统集成层的受控 `HttpClient`、`CallRunner` 与停机排空另受 `AGENT_INTEGRATION_*` 与 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 约束，内层 `budget()` 只能缩短不能延长整轮或工具剩余时限。

整轮执行默认上限 600 秒，覆盖工具发现、所有模型和工具调用、SDK 保存和必要的保存后处理，持续出字不重置总时限。先到的时限生效。模型或整轮执行超时均显示“本次请求超时。”，超时前接收的正文仍可查询。按 `run_id` 查看日志中的 `stage` 和 `elapsed_ms`。若同一轮先记录模型阶段超时，收尾又记录整体超时，按同一个运行排查。变量与阶段名称见[运行与模型超时](../../README.md#运行与模型超时)。

## 关键数据流

1. [HTTP 接口](../../backend/app/framework/api/runs.py)校验后，[运行存储](../../backend/app/framework/db/store.py)在事务内记录会话和运行。受理提交后，经[运行管理](../../backend/app/framework/runtime/runs.py)交给 [Agent Service 适配层](../../backend/app/framework/agentscope/service.py)。
2. SDK 保存消息和状态。模板用 `t_session`、`t_run` 和 `log_session_event` 记录会话、运行和事件。SQLite 将两组表保存在同一文件中，用短事务串行写入。使用 PostgreSQL 时，SDK 和模板分别写入 `agentscope` 和 `agent_app`。模板业务表使用同库独立的业务 schema，各域独立维护迁移历史。业务写入用短事务，不在事务中等待确认；运行内的写入协调器按原始运行、业务键和操作标识核实写入，源系统仍负责实际幂等与回执。确认请求、写入身份、独立确认审计分别存储。
3. [运行输出](../../backend/app/framework/runtime/output.py)按运行、回复和内容块合并正文。普通正文到达后即可预览，涉及必查库和强制依据时先按[交付规则](#外部知识检索与引用)核验。当前批次从首段起满 100 毫秒、达到 4 KiB 或 64 段时封批，切换内容块、遇到工具事件或收尾也会提前封批。待保存内容达到上限时暂停接收，确认后继续。提交回执丢失时按来源核对原批次，避免重复追加。
4. [订阅分发](../../backend/app/framework/runtime/events.py)先登记订阅并捕获待确认末段，复核通过后按已提交进度补读。追平后直接分发正文和工具事件的提交回执。会话快照与补读只包含已提交的数据。SQLite 使用显式读事务，PostgreSQL 使用可重复读的只读事务，读取快照时无需等待会话行锁。预览和在线订阅保存在进程内，部署仍使用[单实例、单工作进程](../../README.md#流式输出部署与回退)。
5. [内容合并](../../backend/app/framework/runtime/content.py)对有知识交付记录的成功运行直接读取已核验正文和引用。其他成功运行优先采用已持久化的回复块，缺失部分从事件恢复。受权限保护的运行失败、停止或中断后，[会话读取](../../backend/app/framework/runtime/sessions.py)只采用已保存的公开事件，避免从 SDK 补入迟到内容。优先用 `invocation_id` 配对同一次工具调用，旧事件按 `reply_id` 与 `tool_call_id` 配对。无法确定归属的片段单独展示，中断后缺少终态的调用标记为结果未知。
6. [网页](web-chat.md)与 API 根据同一会话快照继续追问。后端从成功起点恢复对话状态，调用方无需回传历史消息。[ADR 0008](../adr/0008-answer-replay-window.md) 的一小时回放窗口留待存储治理阶段实施，当前没有按时回收正文增量的任务。
