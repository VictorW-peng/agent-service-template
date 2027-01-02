# 已有功能清单

本清单汇总当前源码已提供的能力与使用边界；查阅历史正式版时，请从对应 GitHub Release 打开该标签下的清单。下文接口示例使用默认前缀 `/api`，自定义模式可配置 `AGENT_API_PREFIX`。桥接固定 `/api`，代理把 `/api/agent/` 重写为 `/api/`，透传 `app_session_<id>_<env>`，仅非生产原生回环可用 HTTP，容器禁止回环。轻量固定 `/api/agent`，代理原样转发该前缀及 `/api/` 下的认证、管理与业务路由（`/api/auth/*`、`/api/admin/*` 等），允许匿名 `POST /api/auth/login`。所有模式均[隔离浏览器与 `/mcp`](business-agent.md#代理与鉴权)。

| 功能 | 使用方式与边界 |
| --- | --- |
| 对话与追问 | 同一用户可在当前应用的网页与 API 间接续本人会话，刷新或直达链接可回看已保存内容。历史轮次重试沿原上下文起点执行并在原地以 `< m / n >` 切换历次尝试；重新发送相同文字则作为新一轮追加。 |
| 富媒体流式回答 | 独立完整页、右下角悬浮窗、右侧栏和内嵌面板均支持先预览后落盘并按绘制帧合并刷新。内置 GFM 表格、语法高亮与一键复制代码块，以及按需异步懒加载的 KaTeX 公式与 Mermaid 流程图（支持图表／代码切换）。上翻时保持阅读位置，支持一键回到最新回答。 |
| 模型接入与生成参数 | 通过环境变量接入支持流式 Chat Completions 与工具调用的 OpenAI 兼容模型；支持业务声明生成参数默认值与扩展字段、部署期覆盖或取消单项设置及切换长度字段，历史摘要沿用模型默认值，本地开发调试只显示运行代号、调用序号、阶段与计数。 |
| 模型窗口与自动摘要 | 按[端点容量](../README.md#模型窗口)配置输出预留与压缩触发比例；每次推理前核算完整输入并按批摘要较早历史、按需卸载长结果，同时保留当前提问与声明的关键原值，支持受控按页回读。 |
| [原生思考流与工具步骤](current/agent-service.md#思考与模型配置) | 后端决定策略。按调用授权后分段交付，支持 SSE 续订、历史分页与到期清理。受限时只显示状态与可得耗时。私有推理不进入通用历史和窗口估算。见[步骤时间线](prototype/thinking-stream.html)和[本地实时预览](prototype/thinking-live-preview.html)。 |
| [分层提示词](adr/0035-four-layer-prompt-bundle.md) | `BusinessPrompts(bundle="manifest.yaml")` 声明四层基础正文，按平台执行契约、助手通用基线、业务提示词、任务上下文组装，每次运行绑定不可变快照。可通过 `run.render_prompt` 和 `run.update_prompt` 更新动态要求，单独传递业务数据。 |
| [按意图发现能力](adr/0020-intent-based-capability-discovery.md) | 自动模式首轮不向模型注入全量工具目录；主动浏览按页返回简介，任务命中后下一步才注入相关工具定义或 Skill 入口，脚本执行仍须独立授权。 |
| [外部知识检索与引用](business-agent.md#接入外部知识库) | 默认关闭。启用后按环境绑定 WeKnora 实例与多个逻辑库，并按用户限定到库或文件级权限；预查、模型补查与业务查询共用本轮编号，支持必查库、强制依据与结构化字段出处核验。前端将已核验 `[n]` 渲染为可悬停角标与来源面板，点击查看原文每次实时重新鉴权。 |
| [长期记忆扩展](business-agent.md#注册长期记忆中间件) | 默认关闭，启用后按应用、身份类型与用户创建隔离的 AgentScope 中间件，由业务方提供底层存储。 |
| [运行观测与用量预算](../README.md#单次运行的用量预算) | 按 `run_id` 追踪各次模型调用、首响耗时、压缩与工具耗时，支持部署与业务双层 Token 上限（取较小值）；达标后允许交付已完成回答并阻断后续新推理或写操作。删会话清理观测明细，独立保留工具审计；详见[运行排查](business-agent.md#按运行号排查耗时和用量)。 |
| 分阶段超时 | 分别限制模型建连、首次响应、流空闲、单次工具调用、确认等待、整轮运行（默认 600 秒，持续输出不重置总时限）及停机排空预算；配置与排查见[运行与模型超时](../README.md#运行与模型超时)。 |
| 身份认证与准入隔离 | 通过 [BusinessApp.access](business-agent.md#接入已有登录和权限) 接入企业已有登录或委托，或按需启用同端口[轻量应用](../backend/app/business/light/README.md)与登录桥接（默认关闭）。业务路由校验应用准入，助手及历史另校验 Agent 准入；`test` 与 `production` 强制 `required`，仅 `local` 允许开发身份。 |
| 运行中撤权与回看 | 活动运行与 SSE 订阅默认每 15 秒独立复核权限，撤权或核验异常立即终止受影响运行与订阅且不自动重放；仅失去某项数据权限时，本人仍可在具备助手准入的前提下[回看已交付历史](current/agent-service.md#撤权后的历史与追问)。 |
| 业务页面与四种对话入口 | 宿主负责路由、鉴权与静态资源，从[对话模块](../frontend-module/index.ts)按需引入独立完整页、右下角悬浮窗（自带圆形 AI 悬浮球，支持与侧栏互切和最小化保活）、右侧栏或内嵌面板；自包含双主题样式无需额外 CSS 编译插件，退出或换人前须调用 [`resetChatIdentity`](business-agent.md#登录退出与切换账号)。 |
| 页面对象关联与业务接口 | 提问可附带经严格校验的页面业务对象引用，输入框下方提供单次「携带对象」开关，重试按原引用重新鉴权；自定义业务 API 挂载在 `/api/business` 下，由业务代码控制对象权限。 |
| 企业工具与直连调用 | 支持本地函数、HTTP／SDK 直连（`run.call_direct`）、固定地址静态 MCP 与 Nacos 精确版本 MCP 绑定；每次调用均校验发起方范围、当前用户权限与输入 Schema，并通过[工具结果筛选](business-agent.md#分别设置模型和公开工具结果)分别控制模型可见内容与公开展示状态（五类 `output_status`）。 |
| [系统集成与受控外部资源](current/agent-service.md#系统集成与受控外部资源) | 通过 `BusinessApp.resources` 统一托管外部资源生命周期并在工具、业务路由与运行钩子间共用，`/api/health` 按必要／可选资源状态返回 200 或 503；内置不可变 `ExecutionPolicy`、`CallRunner`/`BlockingExecutor` 并发与阻塞隔离、固定 Origin 流式解压限流 `HttpClient`、`QueryLimits`、`ResultMeta`/`ListResult`、规范异常审计映射与共享停机排空；详见[接入指南](business-agent.md#接入受控外部资源与系统集成)。 |
| [内置 MCP Service 暴露端](current/agent-service.md#内置-mcp-service-暴露端) | 默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`），按需通过 `BusinessApp.exposed_mcp_tools` 在隔离路径 `/mcp` 向其他 Agent 共享领域工具（独立 Bearer 与 Host/Origin 防护，严禁暴露给终端用户）。工具调用在所有环境校验委托。暴露写工具时自动注册 `get_operation_receipt`，需确认的写入通过 `t_mcp_confirmation_jti` 防重放。支持 15 项工具错误码、契约快照与 Nacos 发布；详见[接入指南](business-agent.md#按需对外共享工具内置-mcp)。 |
| [结构化终稿](business-agent.md#结构化终稿) | 通过 `OutputType` 注册严格校验的 Pydantic 结构，前端或调用方在 `POST /api/runs` 指定 `output_type`；仅完成且校验通过的对象在 `structured_output` 可见，前端支持正文加卡片或纯卡片渲染及 `businessOutputRenderers` 定制。 |
| [工具操作确认与写入恢复](business-agent.md#确认业务操作) | 业务写入按策略串行请求用户就地确认（非模态卡片加实时倒计时），同意后派发前复核权限与业务条件；用户拒绝、超时或写入结果不明时阻断本轮后续写入，跨重试沿用 `operation_id` 先核查源端回执而不复用旧决定。 |
| [工具调用审计](business-agent.md#核对工具调用和业务回执) | 独立落盘每次本地、直连、出站／入站 MCP、知识检索与 Skill 脚本调用的可信主体、授权、派发与回执线索；普通用户界面隐藏工程标识，仅显式调试模式提供复制。 |
| [离线 Skill 打包与挂载](package-skill.md) | 基于目标后端镜像离线打包 Skill 及全部传递依赖，通过外部只读目录挂载与 `enabled.json` 原子切换实现免重启更新与整包回退，单次运行锁定副本版本。 |
| API 协议与 SSE 恢复 | `POST /api/runs` 异步受理返回 202，客户端可轮询快照或[订阅会话 SSE](../README.md#订阅与恢复)（默认已提交模式，`live=1` 开启实时预览）；进程异常重启仅恢复已持久化数据，不自动重发提问。 |
| 子树挂载与三方合并升级 | 从模板正式版标签[挂载后端与可选前端](releases/README.md#创建和升级业务应用)，支持 `--fetch-from` [本地副本或内网镜像拉取](releases/README.md#从本地副本或内网镜像拉取)；升级时对已挂载子树做三方合并，`app/business/` 中仅 [backend/startup.json](../backend/startup.json) 的 `upgrade.light_managed` 列出的 19 个 `app/business/light/**` 文件随模板升级。`light/ledger.py`、`light_extensions.py`、`tests/business/` 和 `frontend-module/renderers/` 仍受保护。 |
| 存储、迁移与轻量应用 | 默认使用[单账号 PostgreSQL 专库](first-deployment.md#新建应用库)（支持同库独立业务 schema、显式迁移、已绑定自动迁移与外管模式；测试与生产默认只读校验），仅本机单进程调试可显式选 SQLite；轻量应用支持通过[受控首管入口](../backend/app/business/light/README.md#首次迁移与首管初始化)安全开通管理员。 |
| 联调、测试与生产交付 | 模板仓根目录提供 `dev.ps1` / `dev.sh` 一键联调后端与测试宿主，后端提供 `service.ps1` / `service.sh` 双端[开发与启停命令](../README.md#启动开发服务)；Linux 从同一业务标签通过 `scripts/release.py` [构建源码部署包或单服务镜像](releases/README.md#发布应用)，分别支持[源码直跑／systemd 托管](releases/README.md#部署正式源码包)与[生产 Compose 部署](releases/README.md#部署正式镜像)。 |
