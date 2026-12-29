# 已有功能清单

本清单描述当前源码提供的能力。查阅某个正式版本时，从对应 GitHub Release 打开该标签下的清单。示例采用默认 API 前缀 `/api`，设置 `AGENT_API_PREFIX` 后所有接口随此前缀变更。

| 功能 | 使用方式与边界 |
| --- | --- |
| 对话与追问 | 同一用户可在同一应用的网页与 API 间接续自己的会话。刷新或直接打开本人的会话链接可查看已保存回答；旧轮重试从原起点执行并在原地通过 `< m / n >` 切换历次尝试，新发相同文字则独立追加新一轮。 |
| 流式回答 | 独立完整页、右下角悬浮窗、侧边栏和内嵌面板均可先显示正文，再按浏览器绘制帧合并更新。支持 GFM 表格、带复制的按需语法高亮代码块，以及异步懒加载的 KaTeX 公式与 Mermaid 流程图（支持图表／代码切换）。上翻时保留阅读位置，可主动返回最新回答。 |
| 模型接入 | 通过环境配置接入支持流式回答和工具调用的 OpenAI 兼容模型。健康接口显示模型配置是否齐全。 |
| [外部知识检索与引用](business-agent.md#接入外部知识库) | 默认关闭。启用后按环境绑定 WeKnora 知识库，按用户限制到库或文件。预查、模型补查和业务主动查询共用本轮编号。可要求必查库、正文依据及报告字段出处；前端将已核验的 `[n]` 渲染为可悬停预览的角标与参考资料面板，成对反引号内的代码、数学公式和 `values[0]` 这样的零下标不计为引用。点击查看原文每次实时重新鉴权，单篇无权限仅轻提示而不清空会话。 |
| [长期记忆扩展](business-agent.md#注册长期记忆中间件) | 按应用、身份类型和用户创建可选中间件，默认关闭。业务方提供记忆后端。 |
| [运行观测](business-agent.md#按运行号排查耗时和用量) | 按运行号核对各次模型请求、首响应、历史压缩和工具耗时，追溯实际使用的资源与版本。删除会话时清理观测明细和汇总，独立保留工具审计。 |
| 模型生成参数 | 业务应用声明默认值和允许的扩展参数，部署时可覆盖或取消单项设置并切换输出长度字段。历史摘要沿用模型默认参数。本地可临时查看实际请求。 |
| 模型窗口与自动摘要 | 按[端点容量](../README.md#模型窗口)配置输出预留和压缩比例。每次推理前核算完整输入，按批次整理历史，保留当前问题。 |
| [分层提示词](adr/0027-context-prompt-architecture.md) | 模板按通用约束、Agent 专属指令、本次业务要求、运行环境、知识检索与引用（启用时）和可用能力六段组装系统提示词；业务通过 `BusinessPrompts` 声明单/多文件指令、命名要求模板与可选压缩提示词，运行期通过 `run.render_prompt` 与 `run.update_prompt` 更新要求并单独传递非指令业务数据。 |
| [按任务发现能力](adr/0020-intent-based-capability-discovery.md) | 自动模式首轮不注入业务目录。主动浏览只看简介，查找命中后下一步才提供相关工具定义或 Skill 阅读入口。按需阅读主说明和引用资料，脚本另行授权。 |
| [单次运行的用量预算](../README.md#单次运行的用量预算) | 默认只统计已知输入与输出。应用和业务均可设限，取较小值。达标后仍可交付已完成的回答，停止新推理和模型提出的新业务操作，重试重新计量。 |
| 分阶段超时 | 可分别限制模型连接、首次响应、流空闲、单次 MCP 调用和整次运行。整次执行默认最多 600 秒，持续输出不重置总时限。[配置与排查](../README.md#运行与模型超时) |
| Agent 定制 | 通过 [BusinessApp](business-agent.md) 声明提示词、工具、Agent 子类、运行中间件和保存后回调。本机使用示例开发模式时，默认助手配置模型后即可使用 SQLite，未注册工具，无需业务表或示例目录。 |
| 身份与准入 | 通过 [BusinessApp.access](business-agent.md#接入已有登录和权限) 接入已验证的员工登录或委托。业务 HTTP 路由检查应用准入，助手及其历史还要求 Agent 准入。`test` 和 `production` 要求正式认证，仅 `local` 可使用示例中的固定开发身份。 |
| 应用登录与台账助手 | [复用 Java 或 Python 登录](business-agent.md#接入已有登录和权限)，或在同一端口运行[轻量应用](../backend/app/business/light/README.md)。两种模式默认关闭。助手使用与查询在用工装分别授权。轻量应用可选接入芯境。
| 运行中撤权 | 活动运行和订阅各自定期复核权限，默认间隔 15 秒。发现撤权或无法核验时停止受影响的运行和订阅，不自动重放。数据权限变化后，本人仍可在获准使用助手时[回看已交付内容](current/agent-service.md#撤权后的历史与追问)。 |
| 业务页面与对话入口 | 宿主负责页面、路由和静态资源。从[对话模块](../frontend-module/index.ts)导入独立完整对话页、右下角悬浮窗（自带圆形 AI 悬浮触发球，支持与侧栏停靠互切和最小化保活）、右侧滑出侧栏或内嵌面板，自包含双主题样式无需额外 CSS 插件。通过 `ChatProvider` 统一配置 REST 与 SSE 的接口地址、Cookie 或 Bearer 鉴权、可选主题与调试开关。宿主[退出或换人](business-agent.md#登录退出与切换账号)前调用 `resetChatIdentity`。 |
| 业务对象与接口 | 可在提问时提交严格校验的业务对象引用，输入框下方工具栏支持单次开关「携带当前页面对象」，重试按原引用重新授权。业务路由挂在 `/api/business` 下，业务团队负责对象权限。 |
| 企业工具 | 按服务选择固定地址或 Nacos 精确版本绑定。静态名单重启生效，Nacos 名单支持运行时更新。按业务代码或模型发起方核对应用绑定，并在发送前复核用户许可和输入定义。 |
| HTTP／SDK 直连 | 业务代码用 `run.call_direct` 取得完整结果。显式注册并提供 `public_result` 或 `ToolResultRule` 后，模型可调用同一函数，模型和对话历史只接收筛选后的结果。[接入指南](business-agent.md#接入工具) |
| [系统集成与受控外部资源](current/agent-service.md#系统集成与受控外部资源) | 通过 `BusinessApp.resources` 托管应用级外部资源生命周期并在工具与业务路由间共用，`/api/health` 按必要/可选资源状态返回 200 或 503；内置不可变 `ExecutionPolicy`、`CallRunner`/`BlockingExecutor` 并发与慢阻塞隔离、固定 Origin 流式解压限流 `HttpClient`（支持 `@direct_tool(resource=...)` 与对账头透传）、`QueryLimits`、`ResultMeta`/`ListResult`、依赖/业务异常审计映射，以及贯通双端启停脚本的 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 共享停机排空预算。[接入指南](business-agent.md#接入受控外部资源与系统集成) |
| [内置 MCP Service 暴露端](current/agent-service.md#内置-mcp-service-暴露端) | 默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`），按需通过 `BusinessApp.exposed_mcp_tools` 将已声明工具在隔离的根路径 `/mcp` 共享给其他 Agent 或开发工具（独立 Bearer 与 Host/Origin 防护，严禁面向终端用户与浏览器 Cookie）；全环境强制校验 MCP-05 `app/delegation`（必填 `"scope"`）与一次性 `app/confirmation`（`t_mcp_confirmation_jti` 持久化跨实例防重放），写工具强校验 `mcp_receipt_provider` 并自动注册 `get_operation_receipt`，复用 `log_tool_audit` 审计表与同仓统一 Nacos 协议注册降级，配合 `scripts/mcp_contract_snapshot.py` 守卫解耦的契约版本。[接入指南](business-agent.md#按需对外共享工具内置-mcp) |
| 结构化终稿 | 业务应用用 `OutputType` 注册 Pydantic 结构，前端输入框工具栏或宿主 `useChatBinding({ outputType })` 可选定格式，调用方在 `POST /api/runs` 传入 `output_type`；运行详情和会话历史返回 `output_type`、`answer` 与 `structured_output`。仅校验通过且完成交付的对象可见，前端支持「正文 + 结构化卡片」、纯结构化卡片直出及 `businessOutputRenderers` 定制。[结构化终稿](business-agent.md#结构化终稿) |
| 工具结果筛选 | 通过 `BusinessApp.tool_results` 的 `ToolResultRule` 分别选择模型可见结果与公开工具结果，支持 `"same"`、两侧长度限制和转换失败隔离；工具记录用 `output_status` 区分五类展示状态，前端在自动收起的步骤条中明确区分空集合、截断、按规则隐藏、超限与转换失败。[工具结果筛选](business-agent.md#分别设置模型和公开工具结果) |
| Skill 离线制包 | [制包命令](package-skill.md)使用目标后端镜像，从批准源或断网 wheel 仓库准备整包依赖，不执行实际业务脚本。 |
| 本地工具 | 注册普通 Python 函数供模型选择或由业务代码通过 `run.call_local` 调用。正式模式下两种调用均须按[实际参数授权](business-agent.md#按本次访问授权)。 |
| [工具操作确认](business-agent.md#确认业务操作) | 模型与业务代码调用工具时按策略逐次请求用户确认，对话流在输入框上方内联展示非模态确认卡片与实时倒计时，同意后在执行前复核权限和业务条件，并在步骤记录中区分用户决定与业务执行状态。用户拒绝、单项确认超时或无法核实写入结果时，本次运行停止后续业务写入，仍可执行获准的只读查询。 |
| 工具审计与详情 | [按调用标识核对工具执行](business-agent.md#核对工具调用和业务回执)，独立记录可信身份、发起方、来源、授权、派发和结果。面向普通用户隐藏运行 ID、调用号等工程标识（仅在显式开启调试模式时提供一键复制）；业务预查默认不公开，显式摘要和模型公开结果可用业务组件展示，未匹配或渲染异常时回退文本或 JSON。 |
| API 与错误反馈 | POST 受理后返回会话及运行 ID。可查询快照或[订阅会话级 SSE](../README.md#订阅与恢复)。默认接收已提交事件，`live=1` 可预览正文。进程异常退出时仅恢复已保存内容，未确认的末段可能丢失。 |
| 独立发布 | 按正式标签[挂载后端及可选的前端模块](releases/README.md#创建和升级业务应用)，可按当前基线补挂前端。初始化、补挂和升级均可用 `--fetch-from` [从本地副本或内网镜像拉取](releases/README.md#从本地副本或内网镜像拉取)，清单保留权威仓库地址。升级对已挂载子树做三方合并，跳过后端业务代码、业务测试和前端业务渲染器，业务团队验证后更新基线。 |
| 业务数据 | 在同一 PostgreSQL 数据库中按需接入独立业务 schema 和迁移历史。启动和独立迁移命令共用迁移锁及运行权限校验。 |
| 后端开发 | Windows 用 `service.ps1`、Linux 用 `service.sh` [安装和启停服务](../README.md#启动开发服务)。`run` 前台调试，`start` 后台运行，`status` 核对后台 PID 和健康状态，`logs` 持续跟随后台日志。重启前检查依赖锁、鉴权、用量上限和监听配置。支持选跑测试、全量验证和清理缓存。 |
| 后端发布 | 在 Linux 上从[同一业务标签](releases/README.md#发布应用)分别构建源码部署包或单服务镜像，记录业务提交和模板基线。支持仓级和服务前缀标签、镜像推送与离线导出。页面随宿主前端部署。 |
| 生产上线 | Linux 业务源码目录和[正式源码包](releases/README.md#部署正式源码包)统一通过 `service.sh` 安装运行依赖、预检和启动。可直接后台运行，也可由 systemd 或已有平台托管前台进程。[生产 Compose](releases/README.md#部署正式镜像) 通过配套的 `deploy.sh` 准备、预检并上线镜像。 |
| 存储与部署 | `POSTGRESQL_DATABASE_URL` 留空或未设置时默认助手使用 SQLite，仅限单机单进程开发。正式部署或声明业务表时需[配置 PostgreSQL](first-deployment.md)，本机开发专库可用一个账号。生产默认校验，独立迁移与显式启动迁移都隔离迁移身份。 |
| 轻量应用与对话 | [首次开通](../backend/app/business/light/README.md)通过受控入口设置首管。开发和测试环境未配置模型时，获准用户可登录、办理业务和查看会话，四种对话入口均提示并禁发。 |
