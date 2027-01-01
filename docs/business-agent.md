# Agent 服务模板架构与开发指南

[第一次拿到模板](#初始化并跑通默认助手) · [查目录和依赖](#项目结构与架构设计) · [按任务找修改位置](#开发业务-agent) · [接入业务页面](#开发业务前端) · [验证与升级](#验证交付与升级)

## 模板概览

业务仓根据正式版标签挂载服务，保留产品唯一的宿主前端。

- **后端**在 [agent.py](../backend/app/business/agent.py) 用 AgentScope 定义 Agent，将工具、运行规则等声明组合成一个 `BusinessApp`，导出为 `application`。服务可交付源码部署包或单后端镜像。
- **前端**按需从[对话模块](../frontend-module/index.ts)引入独立完整页、右下角悬浮窗（含圆形 AI 悬浮球）、右侧滑出侧栏或内嵌面板。页面随宿主构建和发布。纯 API 应用可跳过前端。

| 能力 | 模板提供 | 业务团队决定 |
| --- | --- | --- |
| Agent 执行 | 模型接入、排队、流式执行、工具调度 | 角色、提示词、工具、原生中间件或 Agent 子类 |
| 对话体验 | 独立完整页、右下角悬浮窗、侧栏、内嵌面板，共用历史、富媒体流式回答、步骤折叠、知识引用、结构化卡片、就地确认、停止与重试分支 | 首页布局、会话关联、对象引用、输出类型及工具结果／结构化卡片展示 |
| 服务与数据 | 标准 API、事件回放、运行恢复、迁移与权限检查 | 业务 API、对象授权、完成后写入和业务表 |

```mermaid
flowchart LR
    Page[业务页面] --> Chat[完整页 / 悬浮窗 / 侧栏 / 面板]
    Chat --> API[标准对话 API]
    Client[其他 HTTP 客户端] --> API
    API --> Run[运行协调]
    Run --> SDK[AgentScope 执行服务]
    SDK --> Agent[业务 Agent 与工具]
    Page --> Biz[可选业务 API]
```

## 项目结构与架构设计

### 仓库入口

下表从模板仓出发。后文的 `backend/` 在单仓中通常替换为 `agent/`，独立仓则是 `.`。后端接口示例使用默认前缀 `/api`，宿主页面示例使用代理前缀 `/api/agent`。

| 模板路径 | 业务单仓示例 | 作用 |
| --- | --- | --- |
| [backend/](../backend/AGENTS.md) | `agent/` | 服务根目录，含 `app/`、`tests/`、锁文件、配置示例及服务入口 `service.sh` 和 `service.ps1` |
| [backend/scripts/](../backend/scripts/) | `agent/scripts/` | Linux 和 Windows 开发脚本实现、挂载与升级、源码制包、镜像发布、Skill 打包和服务脚本测试 |
| [backend/template.json](../backend/template.json) | `agent/template.json` | 模板来源和版本。初始化另生成 `agent/application.json` 记录业务身份和基线 |
| [frontend-module/](../frontend-module/index.ts) | `frontend/src/modules/agent/` | 可选的白盒模块，依赖和构建配置由宿主统一维护 |
| [test-host/](../test-host/src/main.tsx) | 不挂载 | 测试宿主、开发代理、导入检查及浏览器回归 |
| `scripts/`、`docs/`、`.scratch/`、`examples/` | 不挂载 | 模板发版、文档、规格、工单与参考示例 |

业务单仓根目录维护自己的协作规则和工单，服务内的 [AGENTS.md](../backend/AGENTS.md) 只描述局部技术约定。模板仓的示例分为[直连工具](../examples/direct-tools/)、[系统集成防腐层](../examples/equipment-integration/)和 [Nacos 配置](../examples/nacos/)。[本地 Skill 包](package-skill.md)及其启用清单由开发者或部署方在仓库外维护，按需设置 `AGENT_SKILLS_DIR`。

### 后端

[serve.py](../backend/app/serve.py) 提供开发和部署启动命令，退出时先结束事件订阅。[main.py](../backend/app/main.py) 暴露 ASGI 应用，[migrate.py](../backend/app/migrate.py) 提供独立迁移命令。三个入口共用 [bootstrap.py](../backend/app/bootstrap.py) 读取 `app.business.application`。业务包导入时只构造声明、读取本地资源，独立迁移无需启动模型、工具订阅或 SDK 工作者。

| `backend/app/` 下的模块 | 职责与依赖 |
| --- | --- |
| `business/` | 定义助手和业务扩展。使用原生 AgentScope、[app.extensions](../backend/app/extensions.py) 和业务自己的依赖。 |
| `framework/extensions.py` | 实现公开声明和本轮能力，向业务代码提供受控工具调用、外部资源读取和短事务。 |
| `framework/integrations/` | 提供应用级受控外部资源、不可变执行策略、有界并发与阻塞线程隔离、受控 `HttpClient`、`QueryLimits`、`ResultMeta`/`ListResult` 及依赖/业务异常统一映射（零 SDK、零 Web、零 ORM 依赖）。 |
| `framework/mcp_service/` | 提供默认关闭的服务间 `/mcp` 暴露端、独立安全中间件、全环境委托与确认验签、工具编译、7 阶段调用管线、字节裁剪与 15 项错误信封及同仓 Nacos 暴露发布（零 SDK、零 ORM 依赖）。 |
| `framework/api/` | 处理 HTTP 校验、公开响应和 SSE，调用运行服务。 |
| `framework/runtime/` | 协调会话、执行、停止、重试和恢复。只依赖标准库和运行层自身，由装配入口注入执行与存储实现。 |
| `framework/agentscope/` | 对接 SDK 的模型、队列、状态和工具，按运行契约转发事件、确认回复已保存。 |
| `framework/tools/` | 负责 Nacos 发现、MCP 调用、授权复核和审计。由 SDK 适配层将工具交给模型。 |
| `framework/db/` | 按运行契约保存会话、运行和事件，执行迁移和权限校验。 |
| `framework/config/` | 解析路径、清单、环境变量和连接参数。 |

<details>
<summary>展开后端目录与应用源码职责</summary>

```text
backend/
├── AGENTS.md                         服务开发约定与启停命令
├── template.json                     模板来源与版本，挂载后另生成 application.json
├── .env.example                      私有环境配置的复制起点
├── .python-version                   Python 版本
├── pyproject.toml、uv.lock、uv.toml  依赖、锁定版本和下载源
├── .gitignore、.gitattributes         忽略本机文件，固定 Shell 脚本行尾
├── Dockerfile、.dockerignore         后端镜像与构建上下文
├── build.env.example、compose.yaml   构建源配置示例与单服务调试编排
├── service.sh、service.ps1           Linux 和 Windows 服务入口
├── deploy/                           可选的 systemd 单元模板和生产 Compose 部署文件
├── scripts/
│   ├── linux/                        service.sh 的命令实现和进程管理
│   ├── windows/                      service.ps1 的命令实现和进程管理
│   │   └── tests/                    Windows 脚本测试
│   ├── template.py                   初始化、补挂前端和模板升级
│   ├── service_identity.py           Linux 源码运行时的应用身份检查
│   ├── release.py                    从业务标签发布源码包或单服务镜像
│   ├── package_skill.py              离线 Skill 打包
│   ├── package_sources.py            解析依赖包源
│   ├── listener.py                   Linux 与 Windows 共用的监听配置和探活地址
│   ├── mcp_contract_snapshot.py      开发/CI 期 /mcp 对外工具契约快照校验（不打入镜像）
│   └── tests/                        脚本与交付测试
├── app/
│   ├── main.py                       app.main:app、create_app
│   ├── serve.py                      python -m app.serve
│   ├── bootstrap.py                  加载 application，校验声明，装配与释放资源
│   ├── migrate.py                    python -m app.migrate
│   ├── extensions.py                 业务扩展的公开入口
│   ├── business/                     受保护，初始只提供通用聊天助手
│   │   ├── __init__.py               导出 application
│   │   ├── agent.py                  AgentData、BusinessPrompts、BusinessApp、展示配置
│   │   ├── prompts/
│   │   │   ├── README.md             业务提示词目录约定
│   │   │   ├── manifest.yaml         提示词清单（文件、版本、摘要、预算）
│   │   │   ├── BUSINESS.md           业务定义
│   │   │   ├── WORKFLOW.md           办理流程
│   │   │   └── OUTPUT.md             交付规范
│   │   └── db/versions/.gitkeep      为业务数据库修订保留目录
│   └── framework/
│       ├── extensions.py             公开声明、本轮能力与短事务
│       ├── integrations/             系统集成运行时底座（零 SDK、Web、ORM 依赖）
│       │   ├── resources.py          ManagedClient、ResourceRegistry、AppResources 生命周期
│       │   ├── policy.py             不可变 ExecutionPolicy 与硬上限配置校验
│       │   ├── runner.py             CallRunner 并发排队/单调预算与 ExecutionSupervisor 停机排空
│       │   ├── blocking.py           有界 BlockingExecutor 线程池与 ContextVar 快照复制
│       │   ├── http.py               无状态固定 Origin HttpClient、流式解压限流与对账头透传
│       │   ├── query.py              QueryLimits、QueryPage、QueryWindow 游标完整性校验
│       │   ├── results.py            ResultSource、ResultMeta、PageInfo、ListResult[T]
│       │   ├── errors.py             DependencyError、BusinessError、PublicErrorCode 与统一映射
│       │   └── context.py            IntegrationCallContext 与 current_resource 上下文接缝
│       ├── mcp_service/              内置 /mcp 服务间暴露端（零 SDK、零 ORM 依赖）
│       │   ├── declarations.py       ExposedMCPTool、MCPPrincipal、MCPReceiptProvider 等公开声明
│       │   ├── config.py             AGENT_MCP_* 配置解析与预检
│       │   ├── store.py              MCPStore 持久化端口与内存测试适配器
│       │   ├── credentials.py        HS256 委托验签（必填 scope）、args_digest 与确认消费
│       │   ├── validation.py         严格输入/输出模型检查与 @direct_tool(resource=...) 首参剥离
│       │   ├── results.py            OutputPolicy 复核、UTF-8 字节二分裁剪与 15 项错误信封
│       │   ├── compiler.py           工具编译、写回执强校验与自动注册 get_operation_receipt
│       │   ├── pipeline.py           7 阶段入站执行管线、AccessPolicy 桥接与审计落盘
│       │   ├── security.py           MCPSecurityMiddleware 与 SDK/HTTP 日志脱敏过滤器
│       │   ├── server.py             MCP 2.3.0 lowlevel Server 与 StreamableHTTPSessionManager
│       │   └── nacos_publisher.py    同仓统一 Nacos 协议发布、冲突保护与降级下线
│       ├── outputs.py                编译和校验业务声明的输出类型
│       ├── prompts/                  平台提示词资产、声明、渲染与段落构建（零 SDK 依赖）
│       │   ├── declarations.py       BusinessPrompts 声明
│       │   ├── template.py           {{key}} 严格渲染与路径安全读取
│       │   ├── bundle.py             提示词清单校验、不可变快照与预算核算
│       │   ├── manager.py            四个贡献器与 PromptManager
│       │   ├── task_context.py       平台登记的可信任务上下文变量
│       │   ├── loader.py             框架模板校验、业务提示词编译与候选刷新
│       │   ├── sections.py           动态段落纯文本构建与运行期文案格式化
│       │   ├── platform/             05 平台执行契约 .md
│       │   ├── agent/                10 助手通用基线 .md（PROFILE/SOUL/AGENTS）
│       │   ├── system/               运行期动态段落 .md 模板
│       │   └── runtime/              框架运行期辅助文案 .md 模板
│       ├── config/
│       │   ├── environment.py        校验示例配置，按 APP_ENV 加载单份私有配置
│       │   ├── health.py             核对运行服务的身份、版本和就绪状态
│       │   ├── paths.py              服务根、清单、应用和资源路径
│       │   └── settings.py           配置、稳定身份与连接参数
│       ├── api/
│       │   ├── app.py                健康检查与应用信息
│       │   ├── access.py             登录解析、应用与助手准入、网页身份标记
│       │   ├── runs.py               发问、查询、停止、重试和授权
│       │   ├── sessions.py           列表、详情与删除
│       │   ├── knowledge.py          连接检测、可读目录、试查与原文访问
│       │   ├── events.py             SSE 编码、游标与心跳
│       │   ├── schemas.py            请求模型和公开字段
│       │   └── errors.py             HTTP 状态与安全文案
│       ├── knowledge/
│       │   ├── config.py             服务配置和知识库绑定校验
│       │   ├── weknora.py            逐库查询、核对来源和提取位置
│       │   └── run.py                本轮编号、选材和交付依据
│       ├── runtime/
│       │   ├── contracts.py          AcceptedRun、执行、回复读取、存储、事件回调契约
│       │   ├── access.py             许可校验和核验时限
│       │   ├── run_access.py         本次运行使用的权限与失效处理
│       │   ├── rechecks.py           运行和订阅的定期复核
│       │   ├── manifest.py           成功快照的来源清单与复用校验
│       │   ├── errors.py             运行异常、BusinessFailure 和公开错误限制
│       │   ├── content.py            合并已保存的回复、工具调用和事件
│       │   ├── runs.py               受理、派发、超时、停止、重试、终态与关闭
│       │   ├── sessions.py           协调快照、标题、回复、删除与清理
│       │   ├── events.py             订阅、回放、实时分发与调用配对
│       │   ├── output.py             正文预览、分批保存与收尾确认
│       │   ├── observation.py        运行计量、步骤、预算判定与工具审计
│       │   ├── observation_log.py    输出单行 JSON 观测日志
│       │   └── recovery.py           中断恢复、待清理会话与受理结果核对
│       ├── agentscope/
│       │   ├── service.py            SDK 生命周期、排队、执行、停止与保存确认
│       │   ├── agent.py              组装原生子类、中间件与每轮绑定
│       │   ├── generation.py         校验应用与部署环境的生成参数
│       │   ├── model.py              模型客户端、分阶段超时、流式分片和模型异常
│       │   ├── events.py             RunBus、Attempt 和 SDK 事件转换
│       │   ├── capabilities.py       绑定本次执行可用的能力
│       │   ├── discovery.py          检索已授权能力的公开信息
│       │   ├── direct.py             HTTP 和 SDK 直连工具
│       │   ├── tools.py              RunToolkit、ModelTool 与 FunctionTool 适配
│       │   ├── tool_access.py        工具参数、身份与委托绑定
│       │   ├── results.py            工具结果规则与输出投影
│       │   ├── structured.py         结构化输出适配
│       │   ├── context/
│       │   │   ├── __init__.py       准备本轮模型上下文
│       │   │   ├── prompt.py         系统提示词中间件、SystemMsg 编排与临时消息适配
│       │   │   ├── history.py        历史消息分组与工具调用配对
│       │   │   ├── history_access.py 重建历史时按窗口保留完整轮次
│       │   │   ├── readback.py       回读当前分支的历史工具结果
│       │   │   ├── retention.py      选择保留的历史和证据
│       │   │   └── window.py         计算实际请求的上下文预算
│       │   ├── skills/
│       │   │   ├── catalog.py        加载启用清单，固定本次执行的 Skill 版本
│       │   │   ├── files.py          校验并复制包文件
│       │   │   ├── resources.py      读取已选 Skill 的资源
│       │   │   ├── runner.py         校验并分派脚本执行
│       │   │   ├── process.py        管理隔离解释器与子进程
│       │   │   ├── bootstrap_script.py  隔离解释器的脚本入口
│       │   │   ├── package.py        检查待打包的 Skill
│       │   │   └── install_wheels.py 打包容器内安装依赖
│       │   ├── workspace.py          将 SDK 工作区绑定到会话目录
│       │   ├── storage.py            SDK 回复、标题、工作区读取及清理
│       │   └── schema.py             提供 SDK 表清单和官方修订路径
│       ├── tools/
│       │   ├── catalog.py            服务目录、刷新、监听和恢复
│       │   ├── runtime.py            RunTools、本轮快照、分发与发送前复核
│       │   ├── policy.py             版本、范围、重名与参数约束
│       │   ├── audit.py              调用身份、审计状态与公开摘要
│       │   ├── diagnostics.py        目录发现与连接故障的脱敏诊断
│       │   ├── schema.py             校验工具 JSON Schema 和引用
│       │   ├── static_mcp.py         校验静态 MCP 服务清单
│       │   ├── nacos.py              注册发现和订阅
│       │   ├── nacos_sdk.py          出站与入站共用的 Nacos SDK 3.2.0 建连与清理加固
│       │   └── mcp_transport.py      MCP 连接、列举和调用
│       └── db/
│           ├── declarations.py       BusinessSchema、TableGrant 与路径校验
│           ├── errors.py             DatabaseStartupError 和启动诊断
│           ├── connection.py         PostgreSQL 连接参数与引擎创建
│           ├── startup.py            启动、迁移、验证和释放
│           ├── migrations.py         迁移锁与独立修订历史
│           ├── permissions.py        应用账号的表和序列权限校验
│           ├── schema.py             agent_app 表、索引和约束
│           ├── sqlite.py             单工作区 SQLite 文件存储
│           ├── store.py              会话锁、原子受理、终态、查询和事件持久化
│           ├── mcp_store.py          t_mcp_confirmation_jti 原子防重放与入站审计落盘
│           ├── observation.py        观测快照、恢复和独立审计写入
│           └── alembic/
│               ├── env.py            迁移执行环境
│               └── versions/         agent_app 修订，已发布版本保持不变
│                   ├── 0001_runs.py
│                   ├── 0002_audit_defaults.py
│                   ├── 0003_run_context.py
│                   ├── 0004_run_results.py
│                   ├── 0005_context_fragments.py
│                   ├── 0005_session_access.py
│                   ├── 0006_context_fragments.py
│                   ├── 0007_run_observation.py
│                   ├── 0008_knowledge_delivery.py
│                   ├── 0009_tool_confirmation.py
│                   ├── 0010_embedded_mcp_service.py
│                   └── 0011_native_thinking.py
└── tests/
    ├── browser_service.py            浏览器联调后端
    ├── check_restart.py              进程中断与恢复专项
    ├── conftest.py                   隔离本机环境与离线测试
    ├── business/                     受保护，预留给业务回归用例
    ├── framework/                    框架回归
    └── support/                      测试支持
```

</details>

### 前端

宿主从 [index.ts](../frontend-module/index.ts) 导入组件、会话绑定和类型，同时加载模块样式。可参考[测试宿主装配](../test-host/src/main.tsx)和[嵌入示例](../test-host/src/Host.tsx)。依赖方向由[导入检查](../test-host/scripts/check-imports.mjs)验证。

| `frontend-module/` 下的文件 | 职责与依赖 |
| --- | --- |
| [core/](../frontend-module/core/index.ts) | 请求、流式订阅、会话状态、重试分支聚合、原文鉴权打开、操作确认提交、身份复核和会话绑定。仅依赖协议和 React 运行时，不能导入组件、样式、UI 库或 Markdown 渲染库 |
| [components/](../frontend-module/components/) | 完整页、悬浮窗、侧栏和内嵌面板共用 `Conversation`、[ChatAccess.tsx](../frontend-module/components/ChatAccess.tsx)、富媒体 Markdown、折叠步骤、引用、结构化卡片、确认卡片及轻量交互原语。组件通过核心层调用协议，不依赖宿主组件库 |
| [renderers/](../frontend-module/renderers/index.ts) | 受升级保护的业务展示扩展目录，维护工具结果与结构化终稿渲染器，向宿主导出 `businessToolRenderers` 和 `businessOutputRenderers` |
| [style.css](../frontend-module/style.css) | 自包含双主题样式，作用域限定在 `.agent-chat-root`、`.ag-launcher-fab` 与 `.ag-float-portal`，优先继承宿主的 `--app-color-text`、`--app-color-brand`、`--app-font-family-sans` 等变量，缺省时回退内置令牌，无需宿主配置额外 CSS 编译插件 |

### 代码归属与升级保护

[子树升级](adr/0021-split-delivery-and-subtree-mounting.md)只合并清单记录的挂载目录。相邻业务后端、算法服务、宿主路由和静态资源等由业务仓独立维护。

- **目录保护**覆盖后端 `app/business/`、`tests/business/` 和前端模块 `renderers/`，包括其中未跟踪和被忽略的文件。业务团队按差异提示决定是否采用样板变化。
- **挂载根目录的文件保护**包括 `application.json`、后端的 `.env` 和除 `.env.example` 外的 `.env.*`，以及前端模块的 `.env.private` 和 `.env.*.local`。[升级脚本](../backend/scripts/template.py)不递归扫描挂载根下的虚拟环境或 `node_modules/`。若上游基线或目标子树的任意层级包含对应的私有环境文件，脚本会在写入前中止并提示手工迁移。后端实际只加载[所选环境](releases/README.md#三环境配置)对应的一个私有文件。
- **参与三方合并**的文件包括后端框架、依赖和部署文件、`.env.example`、前端核心、组件及样式。业务可直接修改源码，升级自动保留无冲突修改。业务代码从公开入口使用框架能力，框架不导入业务实现。

<details>
<summary>展开测试目录与用例分工</summary>

```text
backend/tests/
├── conftest.py                         隔离本机环境变量与私有配置
├── browser_service.py                  Playwright 后端、测试登录与可控模型
├── check_restart.py                    多阶段进程中断与恢复
├── support/
│   ├── __init__.py
│   ├── http_fixture.py                 HTTP 测试库
│   ├── access.py                       仅供测试的双用户身份与可调权限
│   ├── store_fixture.py                会话与运行数据
│   ├── output_aliases.py               输出类型的跨模块引用样例
│   ├── run_tasks.py                    运行任务查询与开发身份测试装配
│   ├── runs.py                         with_model、model_stream、wait_run、replay
│   ├── streaming.py                    可控模型分片、暂停正文写入与测量
│   ├── mcp.py                          注册中心、端点、目录测试工厂
│   └── migrations.py                   迁移链辅助函数
├── framework/
│   ├── __init__.py
│   ├── fast/test_environment.py        环境示例、配置优先级与监听参数
│   ├── fast/test_imports.py            Python 静态依赖检查
│   ├── fast/test_runtime.py            运行生命周期
│   ├── fast/test_generation_rules.py   生成参数规则
│   └── test_*.py                       通用回归，含业务扩展契约
└── business/                           预留给业务自有用例，带 __init__.py
backend/scripts/tests/                 服务脚本、挂载升级与交付
backend/scripts/windows/tests/         Windows 挂载路径、环境与重复启动检查
scripts/tests/                         模板仓发版
test-host/tests/
└── framework/
    ├── chat.spec.ts                    浏览器端到端
    ├── contract.spec.ts                请求、事件和交互契约
    ├── embedded.spec.ts                面板、侧栏与会话切换
    ├── reading.spec.ts                 流式阅读、滚动和迟到更新
    ├── streaming.spec.ts               网页和 SSE 对照、慢写与长回答
    ├── host-navigation.ts              宿主页面导航与加载等待
    ├── imports.mjs                     导入规则回归
    └── teardown.ts                     测试收尾
```

</details>

### 一次对话如何完成

```mermaid
sequenceDiagram
    participant UI as 网页或 API 客户端
    participant API as 标准 API
    participant R as 运行协调
    participant S as AgentScope 与业务 Agent
    UI->>API: POST /api/runs
    API->>API: 从登录或委托确认用户，核验应用及助手准入
    API->>R: 校验输入、会话归属和对象权限后受理
    R-->>API: 返回受理结果
    API-->>UI: 202、session_id、run_id
    R->>R: 复核原范围，选择成功快照或按已交付内容重建
    R->>S: 从本次起点执行，绑定本轮身份和扩展
    UI->>API: 读取会话快照，按游标订阅 SSE
    loop 运行中的输出
        S-->>R: 正文片段或工具事件
        opt 实时订阅且收到新正文
            R-->>API: 分发正文预览
            API-->>UI: answer.preview，不推进恢复游标
        end
        R->>R: 正文异步分批提交，工具事件按顺序提交
        R-->>API: 发布已提交事件
        API-->>UI: 按游标确认正文或更新工具记录
    end
    S->>S: SDK 保存回复和状态
    opt 注册了保存后回调 after_saved 或 after_result
        S->>R: 等待本轮正文保存确认
        R-->>S: 已确认
        S->>S: 执行必要的保存后处理
    end
    S-->>R: 返回结果
    R->>R: 确认剩余正文已保存，复核权限后提交成功状态和来源清单
    API-->>UI: run.ended
    UI->>API: 读取终稿
```

上图展示成功路径。运行和订阅各自复核权限。失去准入时阻断同一登录的相关运行和订阅。仅本轮使用的数据权限失效时停止该运行及相关订阅，已经发出的下游操作可能完成，但不再交付迟到结果。详见[撤权后的历史与追问](current/agent-service.md#撤权后的历史与追问)。

一个 `session_id` 对应当前应用中一位用户的会话历史，每次提问或重试有独立的 `run_id`。同一会话同时只允许一次活动运行。只有 `completed` 推进追问起点 `context_head_run_id`。失败、停止和中断保留记录，后续提问沿用上次成功结果。

完整页、悬浮窗、侧栏和内嵌面板共用[实时订阅](current/agent-service.md#正文订阅与恢复)。自建客户端只需要已保存的内容时，使用默认订阅即可。若要提前展示正文，按[订阅与恢复](../README.md#订阅与恢复)处理 `live=1`，确保预览和确认不会重复追加。

本机独立调试可显式选 SQLite。通过 `BusinessApp.database` 声明业务表时按[部署指南](first-deployment.md)配置 PostgreSQL，并把域名加入目标授权。`versions/` 的同级 `structure.json` 记录各批准起点和目标结构，格式参考[框架结构](../backend/app/framework/db/protocol_v2/structure.json)与[业务域夹具](../backend/tests/framework/test_startup_postgres.py)。业务域和流同名。框架依赖变更也要新增业务修订，禁止改写已发布版本。

| schema | 保存内容 | 由谁维护 |
| --- | --- | --- |
| `agentscope` | Agent 配置、会话状态与消息正文 | AgentScope 官方修订 |
| `agent_app` | `t_session` 会话及归属、`t_run` 运行、起点与成功快照的来源清单、`log_session_event` 回放事件、`t_context_fragment` 上下文片段、`t_run_observation` 运行汇总、`log_run_step` 步骤、`log_tool_audit` 独立审计、`t_tool_confirmation` 确认历史、`log_tool_confirmation` 独立决定审计、`t_write_operation` 逻辑写入、`t_mcp_confirmation_jti` 内置 MCP 确认防重放记录 | 模板的 `framework/db/alembic/versions/` |
| 业务自定名称（可选） | 应用自己的表和写入记录 | 派生应用的 `business/db/versions/` |

## 开发业务 Agent

下表中的后端文件相对 [backend/app/business/](../backend/app/business/)，前端示例的模块目录为 `frontend/src/modules/agent/`。标为“可新建”的文件名只是拆分建议。

| 我要做什么 | 修改位置 | 接入方式 |
| --- | --- | --- |
| 接入已有登录，控制应用和助手准入 | `agent.py`、可新建的 `access.py`、服务根目录 `.env.<环境>` | [AccessPolicy 与 principal_for](#接入已有登录和权限) |
| 改角色、欢迎语或推荐问题 | `prompts/BUSINESS.md`、`prompts/WORKFLOW.md`、`prompts/OUTPUT.md`、`prompts/manifest.yaml`、`agent.py` | [BusinessPrompts 与 Branding](#定义助手) |
| 提供本次要求和获准的业务数据 | `agent.py` 或 `hooks.py` | [Run.update_prompt](#提供本次要求和业务数据) |
| 配置生成参数、切换兼容端点 | `agent.py`、服务根目录 `.env.<环境>` | [生成参数与本地调试](#生成参数与本地调试) |
| 限制单次运行的模型用量 | 服务环境配置、`agent.py` 或 `hooks.py` | [部署上限与 RunHooks.token_limit](#设置单次运行的用量预算) |
| 检索企业文档、要求正文或报告给出依据 | 服务私有配置、`agent.py`、`access.py` | [WeKnora 与知识引用](#接入外部知识库) |
| 按应用和用户创建记忆中间件 | `agent.py` | [BusinessApp.memory](#注册长期记忆中间件) |
| 每轮检查条件、调整推理或执行流程 | `agent.py`，可新建 `hooks.py` | [bind、RunHooks 或 agent_cls](#扩展原生执行过程) |
| 增加本地函数或远程工具 | `agent.py`、可新建的 `tools.py`、环境配置 | [local_tools 与 MCP](#接入工具) |
| 托管外部系统资源、并发限流与受控直连 | `agent.py`、可新建的 `integrations/` 与 `tools/`、环境配置 | [受控外部资源与系统集成](#接入受控外部资源与系统集成) |
| 将本应用工具按需共享给其他 Agent（内置 `/mcp`） | `agent.py`、工具模块、服务环境配置 | [按需对外共享工具（内置 MCP）](#按需对外共享工具内置-mcp) |
| 让助手知道当前页面选中的对象 | 宿主页面、`agent.py` | [useChatBinding 与 ContextPolicy](#关联页面对象) |
| 回复后归档、避免重试重复写入 | `agent.py` 或 `hooks.py` | [after_saved 与 Run](#保存结果与重试) |
| 新增独立 API 或业务表 | `agent.py`，可新建 `routes.py`，业务修订放在 `db/versions/` | [router 与 database](#增加业务接口和表) |
| 调整首页、嵌入助手或定制工具与结构化卡片 | 宿主路由、页面及模块 `renderers/` | [对话组件、ToolRenderer 与 OutputRenderer](#开发业务前端) |

### 初始化并跑通默认助手

平台工程用 `biz-init` 创建、`biz-add` 追加模块、`biz-upgrade` 合并框架、`biz-update` 同步本机配置、`biz-doctor` 只读检查。新增业务配置时在 `startup.json` 的 `business_inputs` 追加独立声明，列明适用条件、来源、类型、空值和补救说明，更新项目化样例及验证用例。密钥禁止公开默认值。重命名用 `renamed_from` 显式记录，升级保留业务声明、业务修订和轻量定制冲突。私有值只交本机工具处理。


在目标业务 Git 仓库根目录运行。假设相邻的 `../agent-service-template/` 是指定正式版的模板检出目录，示例标签 `v0.2.0` 须已发布。`--from` 要与该版本 `backend/template.json` 中的 `repository` 完全一致。挂载路径相对业务仓根目录，用正斜杠分隔，彼此不能重叠，目标必须为空或不存在。

```sh
python ../agent-service-template/backend/scripts/template.py init sample-agent 1.0.0 --from https://github.com/VictorW-peng/agent-service-template --tag v0.2.0 --frontend-dir frontend/src/modules/agent
```

离线初始化时，在上面的命令末尾加 `--fetch-from ../agent-service-template`，保留原有的 `--from`。补挂前端和升级时也可用 `--fetch-from` [从本地副本或内网镜像拉取](releases/README.md#从本地副本或内网镜像拉取)。该参数只对本次命令生效，应用清单始终记录权威仓库地址。

- **业务单仓**默认生成 `agent/app/`、`agent/scripts/` 等，和现有 `backend/`、`frontend/`、`algorithm/`、`mcp/` 平级。前端只写入指定的模块目录。将生成的文件连同 `agent/application.json` 一起提交。
- **纯 API**省略 `--frontend-dir` 及其值。需要页面时，在干净工作区执行 `python agent/scripts/template.py add-frontend --frontend-dir frontend/src/modules/agent`，按应用清单的当前基线补挂，提交模块和更新后的清单。
- **独立后端**在仅含 `.git` 的空仓中省略前端参数并增加 `--dir .`。脚本改从 `scripts/template.py` 调用。根目录挂载覆盖整个仓库范围，不能在其内部补挂前端。
- **旧版整仓项目**按 [v0.2.0 手工迁移指引](releases/notes/v0.2.0.md)处理，不能直接跨结构升级。

进入服务根目录，业务单仓默认是 `agent/`。将 `.env.example` 复制为 `.env.local`，按[本机启动](../README.md#本机启动)选择存储并填写模型配置。默认助手无需工具或业务表。

| 操作 | Windows PowerShell | Linux |
| --- | --- | --- |
| 首次安装依赖 | `.\service.ps1 install` | `bash service.sh install` |
| 前台运行并查看日志 | `.\service.ps1 run` | `bash service.sh run` |

保留前台终端，另开终端用 [HTTP API](../README.md#http-api) 让助手记住一个标记，等回答完成，再用同一个 `session_id` 追问。确认 `POST /api/runs` 返回 202 和新的 `run_id`，`GET /api/runs/{run_id}` 最终为 `completed`。接入[宿主页面](#开发业务前端)后，核对同一身份能看到两轮记录。验证完按 Ctrl+C 停服。需要后台运行时，见[启动开发服务](../README.md#启动开发服务)。

### 接入已有登录和权限

使用随附的[业务声明](../backend/app/business/agent.py)时，可以直接选择下列两种方式。两项开关默认关闭，不能同时启用。使用自有认证策略的项目可沿用下方的自定义接法。

| 登录由谁管理 | 后端配置与验证 |
| --- | --- |
| 已有 Java 或 Python 应用 | 两端启用 `AGENT_BRIDGE_ENABLED=true`。Agent 设置 `AGENT_AUTH_MODE=required`，`AGENT_ID` 与应用的 `AGENT_BRIDGE_APP_ID` 一致。将 `AGENT_BRIDGE_COOKIE_NAME` 设为应用实际使用的 Cookie 名。两端在运行时注入同一个独立的 `AGENT_BRIDGE_TOKEN`。 |
| Agent 进程内的轻量应用 | 设置 `AGENT_LIGHT_ENABLED=true`、`AGENT_AUTH_MODE=required`、`AGENT_API_PREFIX=/api/agent` 和明确的 `AGENT_ID`。按[部署说明](../backend/app/business/light/README.md)配置 PostgreSQL、来源和 Cookie，先迁移并初始化首管，再启动服务。默认本地登录，芯境接入需另行配置。 |

桥接时，`AGENT_BRIDGE_BASE_URL` 指向应用的受信 HTTPS 源地址，不带路径。只有非生产环境的回环地址可使用 HTTP。独立容器内的回环指向容器自身，部署时需确保 Agent 可访问应用并验证证书。浏览器只访问公开接口，站点代理应清除外部传入的 `X-Agent-Service-Token`，隔离内部路径及 MCP。

两种接法均可用同一成员分别验证助手使用权 `business:agent:use` 和台账查看权 `business:example:query`。只撤回台账权后，本人可回看已交付答案，不能重新取数。退出当前登录后，另一次有效登录仍可使用。轻量服务的应用接口在 `/api`，对话接口在 `/api/agent`，探活用 `/api/agent/health`。在服务根目录运行 `python scripts/export_application.py --output openapi/application.json` 导出应用接口。启用芯境时用 `--scope xinjing` 另行导出到独立文件。

#### 自定义认证策略

测试和生产环境仅允许 `AGENT_AUTH_MODE=required`（代码默认值），须装配正式认证策略。本机开发示例预设 `development`，只允许在 `local` 使用。该模式跳过登录解析，固定使用开发身份 `local`。如果声明了授权函数，框架仍以该身份调用它。两种模式都不改变数据库选择、`AGENT_PRINCIPAL_ID` 或 `AGENT_ID`。

1. 在业务目录实现两个异步函数。通过 `app.extensions` 导入 `AccessPolicy`、`Login`、`Principal`、`AccessTarget` 和 `Permit`。在现有 `BusinessApp(...)` 中加入 `access=AccessPolicy(resolve=resolve, decide=decide)`，重启后端。缺少正式策略、签名错误、模式为空或未知都会导致启动失败。
2. `resolve(request)` 从请求头或同源 Cookie 验证现有登录或用户委托。成功时返回 `Login(principal=Principal(user_id=stable_id), session_ref=ref)`。同一员工跨入口使用同一稳定编号，长度 1–255，不能含 NUL 或首尾空白。可选的 `ref` 仅用于后台复核登录，不能是凭据。没有引用时，须能按用户编号复核。无凭据、凭据失效或只有应用凭据时返回 `None`，后端响应 401。不要从请求正文、页面对象或未经验证的用户头提取身份。
3. `decide(login, target)` 按当前权限判断 `target.app_id` 下的目标。业务 HTTP 路由要求 `kind="app"`，助手及历史还要求 `kind="agent"`。两者可以共用规则。允许时返回 `Permit()`，明确拒绝时返回 `None` 或抛出 `PermissionError`，后端响应 403。核验依赖异常或超时响应 503。业务路由通过 `principal_for(request)` 取得只读身份，自行检查本业务数据的对象和字段权限。对于 `object`、`data` 和 `tool`，须明确给出非空的 `scope_ref` 或 `public=True`，两者互斥。未识别的目标应拒绝。判定函数只做检查，不执行实际业务调用。
4. 默认一次核验共用 5 秒预算，定期复核间隔默认 15 秒。通过 `AGENT_ACCESS_TIMEOUT_SECONDS`、`AGENT_ACCESS_RECHECK_SECONDS` 设置正有限秒数。正式模式禁止 `--show-model-requests`。模板的 `app.serve` 默认关闭访问日志。适配器、HTTP 客户端和网关须自行避免记录原始请求、凭据和异常内容。Cookie 接入方负责变更请求的来源检查和跨站请求防护。禁止将凭据放入 URL、模型参数或页面持久存储。
5. 在同一后端分别验证员工网页登录、用户委托和无效凭据。撤销助手准入后，业务页面仍可按应用权限使用。网页可将 `GET /api/app` 返回的 `viewer_key` 作为 `X-Chat-Viewer` 请求头，身份变化后收到 409 `viewer_changed` 时应丢弃旧页面状态。普通 API 客户端可省略该头，仍需携带有效凭据。

恢复历史时，`decide` 会收到 `kind="reuse"`。用 `origin_run_id`、`source`、`initiator` 和原 `scope_ref` 核对当前用户是否仍有权读取原范围内的全部对象、记录和字段。`source` 首项为原目标类别。对受限来源，返回 `Permit()` 表示完整认可原范围。权限已缩小或无法确认完整覆盖时，返回 `None` 或抛出 `PermissionError`。返回新的 `scope_ref` 不会裁剪旧快照。原公共来源仍须明确返回 `Permit(public=True)`。任一来源被拒时，框架丢弃混合快照，只从已交付内容重建对话。核验服务故障时应抛出异常，框架会停止本次运行。

### 定义助手

业务提示词由 [prompts/manifest.yaml](../backend/app/business/prompts/manifest.yaml) 显式声明：`BUSINESS.md` 写业务定义，`WORKFLOW.md` 写办理流程，`OUTPUT.md` 写交付规范。清单记录文件顺序、版本、内容摘要、必需性和启用状态；三份文件作为一组校验，任一缺失或为空即整组不通过。只改业务文本时，直接编辑这三份文件并按需更新清单摘要与版本，重启后端。目录规范见 [prompts/README.md](../backend/app/business/prompts/README.md)。需要定制展示、注册动态要求模板或自定义历史压缩提示词时，修改 [agent.py](../backend/app/business/agent.py)。保留 [`__init__.py`](../backend/app/business/__init__.py) 对 `application` 的导出。

```python
from agentscope.app.storage import AgentData
from app.extensions import Branding, BusinessApp, BusinessPrompts

application = BusinessApp(
    agent=AgentData(name="assistant"),
    prompts=BusinessPrompts(bundle="manifest.yaml"),
    branding=Branding(welcome="有什么可以帮你？", suggestions=("帮我整理一份提纲",)),
)
```

`BusinessPrompts(bundle=...)` 声明业务提示词清单（相对 `app/business/prompts/`）；可选命名 `要求模板`（`requirements`）与可选压缩提示词（`compression`）仍由同一对象声明。框架按 05 平台执行契约 → 10 助手通用基线 → 30 业务三文件 → 90 任务上下文组装基础正文，再追加本次业务要求、运行环境、知识检索与引用和可用能力。启动与生产预检会校验清单、文件、摘要与渲染预算。未声明 `prompts` 时仍兼容直接传入 `AgentData(system_prompt=...)`，该文本作为 30 业务段进入同一四层结构。`Branding` 控制页面展示，`AGENT_DISPLAY_NAME`、`AGENT_WELCOME`、`AGENT_SUGGESTIONS` 分别覆盖名称、欢迎语和推荐问题。推荐问题使用 JSON 字符串数组，清空时填 `[]`。重启后用 `GET /api/app` 核对展示配置，新建对话验证提示词。

### 提供本次要求和业务数据

业务规则写在 `prompts/BUSINESS.md`、`WORKFLOW.md`、`OUTPUT.md`，由 `manifest.yaml` 按 BUSINESS → WORKFLOW → OUTPUT 顺序列出。框架在每次推理前按 05 平台执行契约、10 助手通用基线（PROFILE → SOUL → AGENTS）、30 业务三文件、90 任务上下文（日期、时区）、本次业务要求、运行环境、知识检索与引用（启用时）、可用能力的顺序组成一条系统提示词。一次运行在开始时绑定一份通过校验的不可变快照，运行中修改清单或文件不会改变本次请求，下一次运行才读取新的候选；候选无效时保留上一有效版本。运行期如需复用模板，可在 `BusinessPrompts.requirements` 注册后通过 `run.render_prompt(name, **params)` 渲染，再交给 `run.update_prompt(requirements=..., data=...)` 生效。自动模式由对话模型按任务[发现工具和 Skill](adr/0020-intent-based-capability-discovery.md)，首轮不列业务目录。工具说明、MCP 绑定的 `description` 与 Skill 简介只填写可公开的用途，写明业务对象和动作，便于检索。无需在角色提示词中另列清单。

`discover_capabilities` 和 `search_knowledge` 是模板保留名称。升级前请为同名本地工具或静态 MCP 模型工具改名，关闭检索也会检查重名。业务中间件按名称过滤原生工具列表时，如需自动发现，请保留该入口和允许检索的目标。`ToolChoice(mode="auto", tools=...)` 限定候选范围。`none` 禁止发现，指定工具与 `required` 沿用强制选择语义。脚本和业务工具仍须在执行时通过权限检查。

例如，已按[关联页面对象](#关联页面对象)声明 `sample_id` 时，在已有 `bind(run)` 中加入以下代码，保留原有的 `RunHooks` 返回值。

```python
if run.context is not None:
    run.update_prompt(
        requirements="列出已核实的事实和待核实事项。",
        data={"sample_id": run.context.sample_id},
    )
```

- `requirements` 只写业务指令。`data` 传可序列化为 JSON 的字典，只挑选允许模型看到的字段。量测值、员工备注等放在这里，框架将其标为仅供分析的临时用户消息。原先用 `on_system_prompt` 追加这些字段的应用应删除重复拼接。原生 `on_model_call` 调整消息时须保留唯一且位于首位的系统消息，否则本次推理会在发送前失败。
- 每项独立替换，省略或传 `None` 保留原值。传 `requirements=""`、`data={}` 分别清空。工具返回后可调用 `run.update_prompt(requirements="根据回执核对结果。")`，从下一次推理起生效。
- 临时要求和数据不追加到历史，历史回答与工具结果仍保留。追问时以当前授权的对象为准。重试从原问题的起点恢复原引用，按当前权限重新预查并使用最新角色。可连续传入两个不同对象再省略对象，核对模型请求中的临时数据随之切换和清除。

### 原生思考流与工具进度

服务端从 `OPENAI_BASE_URL` 和 `OPENAI_MODEL` 读取地址与别名。内网保持 AgentScope → LiteLLM → vLLM → DeepSeek，本机直连单独配置。先核对所有目标和回退路由的实际模板、解析器及工具协议。确认推理字段与正式回答分离，再选择对应的 **请求字段**。页面没有思考模式或强度选择。

| `MODEL_THINKING_PARAM` | 已核验的路由约定 |
| --- | --- |
| 未配置 | 仅官方 DeepSeek 直连默认发送 `thinking.type=enabled`，强度由 API 决定。其他路由保持未声明 |
| 显式 `none` | 保留旧行为，既不发送开关也不开放正文。它不会要求上游关闭思考 |
| `chat_template_kwargs.enable_thinking` 或 `chat_template_kwargs.thinking` | 向模板发送对应的布尔字段，缺省为 true。只选模板实际使用的一个字段 |
| `thinking.type` | 发送 `{"thinking":{"type":"enabled"}}`，适用于接受该协议的端点 |
| `fixed` | 已核实模板固定开启，无需发送开关。未知路由禁止使用 |

只有端到端实测支持中档时才设置 `MODEL_GENERATION_PARAMS={"reasoning_effort":"medium"}`。只有开关时省略强度，记录模型默认值及其限制。生成参数中的顶层 `null` 会取消对应字段。取消开关后仅对已知默认开启的官方直连保留展示资格。端点拒参时检查路由配置，不自动换地址或删参重试。

**官方直连配置**　在 `backend/.env.local` 中使用账号可用的模型别名和本机密钥。下面的模型名是示例。旧文件如有 `MODEL_THINKING_PARAM=none`，需删除该行或改为 `thinking.type`，并检查系统环境是否覆盖文件。删除已废弃的 `MODEL_THINKING_DESCRIPTION`。后端重启后生效。

```dotenv
OPENAI_BASE_URL=https://api.deepseek.com/v1
OPENAI_MODEL=deepseek-v4-flash
OPENAI_API_KEY=<本机密钥>
MODEL_GENERATION_PARAMS={}
```

仅匹配 HTTPS 的 `api.deepseek.com`、默认端口、根路径或 `/v1`，禁止用户信息、查询、片段和重定向。网关配置 `thinking.type` 只声明开关，不改变目的地址，也不启用官方历史协议。

**每次运行设置一次策略**　在 `app/business/agent.py` 给现有 `BusinessApp` 传入 `resolve_thinking`。以下示例假设已授权的上下文类型有 `phase` 字段。回调只能读取运行标识、重试来源、授权上下文和输出类型。不得写入业务数据、调用工具或从提问解析策略。

```python
from app.extensions import Thinking, ThinkingContext

def resolve_thinking(ctx: ThinkingContext) -> Thinking | None:
    phase = getattr(ctx.context, "phase", None)
    if phase == "planning":
        return Thinking.max()
    if phase == "execution":
        return Thinking.low()
    return None
```

不传回调或返回 `None` 继承部署。显式策略先清除继承的开关和强度。`auto()` 两项都省略，`on()` 只开启，`off()` 关闭。`low()`、`medium()`、`high()`、`max()` 开启并指定强度。[官方思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)默认 high，medium 映射为 high。未知路由仅能继承或省略，fixed 不能关闭，max 仅适用于官方直连。不支持的策略在模型调用前失败。工具续接、确认和纠错沿用本次策略，重新生成重新求值。历史摘要独立运行。

官方思考请求只要携带工具定义，就需按消息配对保留的助手历史，包括没有调用工具的普通追问。运行内使用原始协议字段，跨运行仅复用已成功提交的同一授权分支的公开消息。每个服务实例最多缓存 8 MiB，最长 15 分钟，每次发送前复核来源、有效期和权限。重启、过期或缺失时按权限压缩完整旧轮，摘要不含原始推理。当前工具链缺字段或不能安全压缩时明确失败。缓存不从展示表补正文，不改变页面保留期。

本机直连可在 `backend/` 临时显式开启。先停止原实例并备份工作区的 `.storage`。仅在授权的测试环境使用非敏感问题。

```sh
APP_ENV=local MODEL_THINKING_PARAM=thinking.type uv run --locked python -m app.serve
```

依次测试首问、追问、重新生成和公开工具。浏览器的会话事件流应按顺序出现 `thinking.started`、获准的 `thinking.delta`、`thinking.finished`。新段首批提交后即可显示，刷新后展开历史按页读取。上游未发送独立字段时没有思考步骤。实际路由和工具回传限制需单独[验收](../.scratch/thinking-stream/issues/08-gateway-and-upgrade-verification.md)。

仅当角色指令可以向会话本人公开时才声明 `BusinessPrompts(public_instructions=True)`。默认仅认可原版已审核指令。将审核通过的本地函数同时登记到 `BusinessApp.local_tools` 与 `public_thinking_tools`，并核对 `local_tool_versions`。这不授予工具权限。每次模型请求仍要核对实际授权、来源和用户可见的完整结果。限权、隐藏、截断、私有注入或无法核实时只交付真实边界与可得耗时。

`THINKING_RETENTION_DAYS` 为正整数，默认 30。首批落库时确定该段到期时间。到期立即拒读，后台分批清理。旧预览、旧说明和 SDK 历史均不用于补录。

已在执行的异步本地模型工具可以从 `app.extensions` 导入 `report_tool_progress`，在实际读完一页后调用 `await report_tool_progress("page", page_number)`。阶段还可用 `"items"` 或 `"batch"`，传入可公开的非负整数。只在确实取得对应进度时调用，不能传原始日志、参数或结果。每次调用最多展示 64 条去重里程碑。未提供进度源时保留真实调用状态。带 `ToolResultRule` 的工具不通过此接口发布进度。

### 生成参数与本地调试

在 `BusinessApp` 上声明默认值和端点允许的扩展。下例沿用上面的 `prompt`。

```python
from typing import Annotated
from pydantic import Field

application = BusinessApp(
    agent=AgentData(name="assistant", system_prompt=prompt),
    branding=Branding(),
    generation_defaults={"temperature": 0.3},
    generation_extensions={"top_k": Annotated[int, Field(gt=0)]},
)
```

标准参数为 `temperature`（0 到 2）、`top_p`（大于 0 且不超过 1）和 `max_tokens`（正整数）。扩展名使用端点实际接受的字段，嵌套对象和数组中的对象都要用 Pydantic 模型逐层声明字段。数组请用 `list[T]` 声明。启动时会拒绝延迟校验元素的 `Iterable[T]`（包括嵌套字段）、裸字典、未指定元素类型的列表和跳过中间对象校验的多级别名路径。只声明类型不会发送参数。模型、消息、工具、流式控制、认证和客户端配置等保留字段不能用作扩展。

切换端点时在服务根目录 `.env.<环境>` 修改连接配置，按需设置以下两项并重启。进程环境优先。

```dotenv
MODEL_GENERATION_PARAMS='{"temperature":null,"max_tokens":512,"top_k":20}'
MODEL_MAX_TOKENS_FIELD=max_tokens
```

此时省略温度。未指定的键沿用业务默认值，无默认值时省略。数组和对象整体替换。默认长度字段为 `max_completion_tokens`，上例改为仅发送 `max_tokens`。业务默认值和部署配置分别校验，错误会阻止启动。回答、工具选择、工具返回后的推理和重试使用当前应用参数，自动摘要沿用模型默认值。端点拒绝请求时，核对参数和工具定义后再重试。

临时核对模型请求时，使用 `local` 环境并设置 `AGENT_AUTH_MODE=development`。在服务根目录按当前运行方式选择命令。

| 场景 | Windows PowerShell | Linux |
| --- | --- | --- |
| 前台调试，先结束原实例 | `.\service.ps1 run local --show-model-requests` | `bash service.sh run local --show-model-requests` |
| 已在后台运行，重启以启用调试 | `.\service.ps1 restart local --show-model-requests` | `bash service.sh restart local --show-model-requests` |
| 跟随后台日志 | `.\service.ps1 logs` | `bash service.sh logs` |

调试只显示运行代号、调用序号、阶段、消息数与工具数。通过受控测试捕获非敏感出站选项核对参数。终端和后台日志均不转储消息、参数、工具定义、响应或凭据。调试结束后去掉启动开关并重启。

### 按运行号排查耗时和用量

业务应用沿用原有入口。用受理返回的 `run_id` 查前台标准错误或后台服务日志中的单行 JSON。先看 `run.ended` 的总耗时，再按 `model_call_id` 或 `invocation_id` 区分各次请求。模型的 `first_response_ms` 是首次有效响应耗时，`elapsed_ms` 包含后续生成。历史压缩的步骤耗时已经包含其中的模型请求，汇总时避免重复相加。启停脚本和第三方库也会输出普通文本。

有数据库访问权限的运维人员可在应用范围内用 `t_run.run_no` 找到运行，再用该行的 `id` 关联 `t_run_observation.run_id` 和 `log_run_step.run_id`。汇总只累计端点报告的输入和输出，零值有效，缺报留空。

- `usage_state` 区分未发出模型请求（`none`）、已发出但用量全缺（`unknown`）、部分缺报（`partial`）和全部已知（`complete`）。另查 `details_complete` 判断步骤记录是否有缺口。用量完整时，步骤仍可能缺失。
- 对照发现步骤的 `skill_matches`、模型请求的 `skill_candidates` 与 `skill_pages`，分别核对检索命中、列给模型的候选和实际送入该次请求的页面。成功读取主说明才算使用 Skill。脚本执行另查工具审计。
- 模型步骤用 `prompt_sources` 和 `prompt_revision` 核对提示词来源和更新序号。四层基础正文的键是 `contract`、`agent`、`business`、`task_context`，动态段保留 `requirements`、`environment`、`knowledge`、`capabilities`；`prompt_bundle` 记录快照键、版本、应用、环境和发布序号，`prompt_segments` 记录逐段来源、版本、摘要与 token 估算，`prompt_tokens` / `prompt_budget` 记录基础正文用量与预警阈值。历史压缩使用业务补充提示词时，`business_compression` 记录对应的应用版本。

观测写入异常时，必要交付仍可继续。强退后只恢复已保存的事实，缺失的耗时或用量不能按零计算。删除会话会一并清理汇总、步骤和资源信息。独立保留的 [工具审计](#核对工具调用和业务回执) 仍可按应用、`run_no` 和 `invocation_id` 核对。运行计量与受限审计均不返回给对话页面。

### 设置单次运行的用量预算

在已有的同步 `bind(run)` 中返回 `RunHooks(token_limit=10000)`，其他中间件和回调仍放在同一个 `RunHooks` 中。仅接受 1 至 9223372036854775807 的整数，布尔值、字符串和越界值都会使本次运行在首次执行前失败。默认值 `None` 表示业务不设限。若同时设置[部署上限](../README.md#单次运行的用量预算)，取两者较小值，绑定后本次运行不再改变。不要从用户请求或模型生成的参数直接取值。

达到上限后，仍会校验和保存已经取得的完整回答或合法终稿。必要的 `after_saved` 或 `after_result` 回调可按既有授权和审计调用工具。回调失败时运行仍会失败。需要下一次模型请求或执行模型新提出的业务操作时，用户会看到执行限制提示，后续追问从最近一次成功运行继续。

### 接入外部知识库

未设置 `AGENT_KNOWLEDGE_CONFIG` 或留空时检索关闭，普通对话无需知识服务。首次启用前，按 [WeKnora 联调清单](../.scratch/knowledge-retrieval/issues/10-weknora-joint-verification.md)用目标部署和获准的测试身份核对连接、多库检索、文件范围、出处定位与原文撤权。记录实际版本和验证结果。

按[环境示例](../backend/.env.example)在服务目录内放置私有 JSON，通过服务端环境提供 `key_env` 指定的密钥。每个环境只连一个 WeKnora 实例。业务代码使用逻辑名，切换实际库或停用某个库时更新部署配置并重启。

例如使用 `knowledge.production.json`，在 `APP_ENV_FILE` 指定的私有文件中配置 `AGENT_KNOWLEDGE_CONFIG=knowledge.production.json`。容器部署还需将该文件只读挂载到 `/service/backend/knowledge.production.json`，默认 Compose 没有挂载知识配置。不要将配置打进镜像。目录缺项、超时或拒绝访问不会自动停用绑定，确认库已删除后将对应的 `enabled` 设为 `false` 并重启。

在 [AccessPolicy](#接入已有登录和权限) 配置两个独立判断。

- `decide(login, target)` 遇到 `target.kind == "knowledge_manage"` 时，按企业规则决定谁能检测连接、查看目录和试查。默认 API 前缀下依次调用 `POST /api/knowledge/check`、`GET /api/knowledge/libraries` 和 `POST /api/knowledge/test`。前两项无参数。试查可发送 `{"query":"A08 振动报警","libraries":["manual"]}`，不会创建会话。目录可以包含未绑定的库，查看目录不会改变绑定。
- 异步 `knowledge_scope(login, target)` 根据应用、本人、实际库 ID 与已授权的业务上下文返回 `WholeLibrary()`、`Documents(frozenset(...))` 或 `None`。文件 ID 必须由授权源确认属于该库。管理请求没有业务上下文，未绑定库没有逻辑名。开发身份和管理人员同样需要阅读授权。仅限文件时，请求只携带获准的文件 ID。

部署模式可选 `off`、`auto`（首次推理前预查）、`agentic`（由模型发现并调用 `search_knowledge`）或 `combined`（两者结合）。在 `BusinessApp.knowledge` 声明应用策略，在已有的同步 `bind` 中按任务调整。省略的设置继承上层策略。选库只能收窄，关闭后下层不能重新开启。普通运行请求无需增加参数。以下示例假设已绑定 `safety` 和 `manual` 两个库，并已注册 `risk_report` 输出类型。

```python
from app.extensions import KnowledgePlan, RunHooks

def bind(run):
    if run.output_type == "risk_report":
        return RunHooks(knowledge=KnowledgePlan(
            libraries=("safety", "manual"), required=("safety",),
            evidence="required", fields=("/risk_level", "/shutdown_advice"),
        ))
    return RunHooks()

async def lookup_alarm(run, alarm_code):
    return await run.search_knowledge(
        alarm_code, libraries=("manual",),
        for_model=lambda batch: [hit.number for hit in batch.items[:2]],
    )
```

在异步业务步骤中拿到已授权的报警代码后调用 `lookup_alarm`。省略 `for_model` 时只有业务代码收到本批结果。选材函数同步返回本批编号，所选片段从下一次推理开始参与窗口分配。不要把片段复制到提示词、普通工具结果或记忆中。

`required` 指定必须成功查询的库，正常空结果也算查过。`evidence="required"` 要求核验依据后才显示结论，`fields` 按最终业务对象的 JSON Pointer 指定哪些字段必须有依据。缺少依据时普通回答只说明原因，无法生成合规对象时结构化运行失败。模板核对来源和编号，业务方仍需判断条款是否适用。

收到 `run.ended` 后重读运行详情或会话快照。正文中的 `[n]` 对应本次运行 `citations` 的 `number`，字段关联见 `paths`。普通正文中的 `values[0]` 会保留，正整数下标请用成对反引号标为代码。辅助模式下，反引号内可能是引用的编号会暂缓显示。若本次模型请求结束时反引号仍未闭合，框架按正文核验这些编号，保留有效出处并去掉无效编号。

`after_result` 可通过 `RunResult.citations` 读取出处，原业务对象保持独立。必要的归档步骤可在本轮模型预算用完后按当前权限查询资料，查询仍需审计，不能补写已核验的出处。追问可用历史回答和带原运行编号的公开出处解释当时的判断。核实最新规程时，在 `bind` 中指定必查库，按当前权限重新检索。重试从原问题之前的成功起点开始，引用重新编号。

需要打开原文时，在 `BusinessApp` 注册异步回调 `open_original(login: Login, source: KnowledgeSource) -> str | None`。按逻辑库、文档和片段标识解析受信文档系统的 HTTP(S) 地址，可带页面定位参数或前端路由片段。版本和位置可能为空。无法确认目标时返回 `None`。业务方负责限定可信站点、正确编码标识，并确保文档系统在每次打开时按当前登录身份重新授权，包括再次访问旧地址。禁止返回携带密钥、令牌、签名或自带授权的链接。

客户端只传运行编号和引用编号，调用 `GET /api/runs/{rid}/citations/{number}/original`。服务核对本人归属、已交付引用、当前实例和绑定，在解析入口前后调用 `knowledge_scope` 核验该文档。此时没有本轮业务对象，`target.context` 为空。成功返回 `{"url": "…"}`，禁止缓存。没有可用入口时返回 404，撤权时返回 403，核验异常时返回 503。本人仍有应用和 Agent 准入时可以回看已公开的出处。

### 注册长期记忆中间件

在 `BusinessApp(memory=...)` 传入同步工厂，每次运行绑定时用可信的 `Owner` 创建一个 AgentScope 中间件。按 `scope.app_id`、`scope.kind` 和 `scope.user_id` 隔离业务数据。默认不注册工厂，会话保存和恢复照常工作。开启知识检索不会开启长期记忆，模板也不提供跨会话写回或召回服务。

开启检索的轮次中，记忆中间件的 `on_model_call` 收到的消息会排除本轮内部检索、待核验正文和临时片段。普通工具的调用参数可能包含片段原文，因此在记忆输入和追问历史中都用 `{}` 代替，获准复用的工具结果仍保留。业务中间件是受信代码，其他原生钩子仍可访问 SDK 状态和流事件。需要保存最终回答和引用时，请使用 `after_result`，不要从原始事件写入记忆。

### 扩展原生执行过程

**原生中间件适合处理推理前后的规则。** 例如，只在重试时提醒模型重新核实结论。把下面的定义放在 `agent.py` 的 `application` 之前，在已有的 `BusinessApp(...)` 中加入 `bind=bind`。

```python
from agentscope.middleware import MiddlewareBase
from app.extensions import Run, RunHooks

def bind(run: Run) -> RunHooks:
    class OutputPolicy(MiddlewareBase):
        async def on_system_prompt(self, agent, current_prompt):
            if run.retry_of_run_id is None:
                return current_prompt
            return current_prompt + "\n请重新核实结论和依据。"

    return RunHooks(middlewares=(OutputPolicy(),))
```

框架每次尝试调用一次同步的 `bind(run)`，重试会创建新的中间件实例。一次尝试可能多次调用模型。只做一次的预查放在 `on_reply` 委托前，用 `run.update_prompt(data=...)` 提供获准字段。`on_system_prompt` 可能在估算上下文时反复执行，不在其中发起查询。

<details>
<summary>需要控制流式执行时，使用原生 Agent 子类</summary>

在同一个 `BusinessApp(...)` 中加入 `agent_cls=Assistant`。以下子类记录本次运行 ID，保留服务注入的模型、状态、工具和中间件。

```python
import logging
from contextlib import aclosing

from agentscope.agent import Agent
from app.extensions import run_for

class Assistant(Agent):
    async def reply_stream(self, *args, **kwargs):
        run = run_for(self)
        logging.getLogger(__name__).info("run_id=%s", run.run_id)
        async with aclosing(super().reply_stream(*args, **kwargs)) as stream:
            async for event in stream:
                yield event
```

服务调用 `reply_stream`，只改 `reply` 不会生效。在流内取 `run_for(self)`，逐条转发事件，退出时关闭子流并让异常和取消继续传播。用一次完整回答和一次中途停止验证，检查运行终态和后续追问。

</details>

### 接入工具

#### 按本次访问授权

在异步钩子里用 `run.principal` 取得已认证用户。页面对象可以为空，聊天正文、模型参数中的用户编号不能指定执行身份。业务代码通过以下入口执行工具，模型只能选择本次请求实际开放的子集。每次调用都会用实际参数复核授权，包括本地函数和直连函数的默认值。

| 入口 | `decide(login, target)` 收到的 `kind` 和 `source` |
| --- | --- |
| `await run.authorize_data(name, **args)` | `data`，`(name,)`，操作名由业务代码固定 |
| `await run.call_local(fn, **args)` | `tool`，`("local", fn.__module__, fn.__qualname__)`，只接受已注册的普通函数 |
| `await run.call_direct(fn, **args)` | `tool`，`("direct", fn.__module__, fn.__qualname__)`，函数须带 `@direct_tool(...)` |
| `await run.call_mcp(service, name, args)` | `tool`，静态绑定为 `("static", service, "-", name)`，Nacos 为 `("nacos", service, version, name)` |
| 模型调用 `run_skill_script` | `tool`，`("skill", skill, script)`，`initiator="model"`。脚本路径相对于包内的 `scripts/`。部署清单须同时允许该包执行脚本。 |

同一个判定函数按 `target.app_id`、登录用户、`target.initiator`（`business` 或 `model`）、来源、对象和 `arguments` 限制操作。公共操作须显式返回 `Permit(public=True)`。受限操作的 `scope_ref` 要能重新定位原对象、行和字段，不含凭据、原始参数或工具结果。未识别的操作返回 `None`。权限复核会重复调用判定函数，不能在其中执行查询或写入。

直接调用 Python 函数、打开数据库或发网络请求会绕开工具调度。已注册的普通函数请改用 `run.call_local`。业务自行取数时，紧邻查询前调用 `run.authorize_data`，只用本次获准的参数执行。数据源须按当前用户限制行和字段，缩小或更换目标后重新申请。以下代码放在异步钩子中，`read_remaining` 由业务方实现。

```python
permit = await run.authorize_data("remaining", sample_id=sample_id, fields=["count"])
value = await read_remaining(run.principal, sample_id=sample_id, fields=["count"])
run.update_prompt(data={"remaining": value})
```

跨服务访问须由业务方确认接收方能验证应用、用户、发起方、接收目标、范围和有效期，再用 `Permit(scope_ref=ref, delegation=grant)` 签发短期委托。仅识别服务账号的下游只能提供已确认公开的操作。受限直连和 MCP 缺少委托时不会发送。自行取数涉及远程访问时由业务代码检查并传递 `permit.delegation`，缺失时自行拒绝。

普通函数和直连函数从 `app.extensions` 导入 `current_tool_principal()`、`current_delegation()`，仅在执行期间读取。HTTP 或 SDK 适配器按双方协议把委托放在本次请求中，保留应用凭据。MCP 受保护调用仅在 `tools/call` 的 `params._meta["app/delegation"]` 中发送审计预写后复核的有效委托。升级时须确认服务端能识别这个键并校验委托。公开调用、握手及工具发现均省略委托。不要在 URL、共享请求头、Cookie、模型参数、提示词、摘要、日志或工具返回值中保存委托。

业务调用通过 `summarize` 显式发布摘要。首次访问新目标被拒时，模型收到拒绝提示，工具状态为 `denied`。已使用的权限失效或核验异常会结束运行。只有成功返回的空集合才能报告零条。接入后用两个身份交错验证允许、拒绝、依赖不可用及撤权，核对实际调用次数、模型输入、运行详情和日志。

#### 核对工具调用和业务回执

通过 `run.call_local`、`run.call_direct`、`run.call_mcp` 发起的预查和模型调用自动留下独立审计。未公开的预查、参数无效和拒绝也按调用号区分。`run.authorize_data` 只核验数据访问许可，业务自行执行的读写仍由业务方审计。隐藏、截断或转换公开结果不改变执行结论。

本地和直连函数在执行期间可以从 `app.extensions` 导入 `current_tool_call`，取得只读的 `run_id` 和 `invocation_id`。按下游协议自选传递方式。两个标识只用于核对，不能替代委托或业务幂等键。函数返回或取消后，复制到其他线程或任务的作用域也会失效。

可在 `BusinessApp(local_tool_versions={query_sample: "2.1"})` 按函数对象声明版本。键须为已注册的本地函数或带 `@direct_tool` 的直连函数，版本是至多 255 个字符的非空可打印文本。该只读映射不会向模型开放工具或授予权限。未声明版本时仍记录可信来源和应用版本。

有额外审计要求时，在本轮的 `RunHooks` 上设置同步回调。下面的例子假设业务工具 `create_ticket` 返回字典，且业务方已确认允许保留其中的工单号。

```python
from app.extensions import AuditFields, RunHooks, ToolAuditView


def audit_fields(view: ToolAuditView) -> AuditFields | None:
    if view.source != "direct" or view.tool_name != "create_ticket":
        return None
    if view.phase == "prepare":
        return AuditFields(action="create", object_type="ticket", policy_id="ticket-create")
    if view.outcome == "success" and isinstance(view.receipt, dict):
        return AuditFields(business_no=view.receipt.get("ticket_no"))
    return None


def bind(run):
    return RunHooks(audit_fields=audit_fields)
```

- 回调只做同步字段选择，不请求外部服务。用 `view.invocation_id` 关联同名并发调用，勿用返回顺序。预检拒绝只进入 `finish`。`view.receipt` 只在结果复核通过且业务原本可读该回执时临时提供。不要保存整个视图、参数、原始回执、个人信息或凭据。
- `AuditFields` 只接收 `action`、`object_type`、`object_id`、`policy_id`、`business_no`。每项均可省略，提供时须为不含控制字符的非空短标识，最多 255 个字符。结束时只能补空项，冲突、无效或回调异常会丢弃当次补充。
- 必要审计预写未确认时不会派发。预写后复核权限及委托，构造 HTTP 请求后委托再轮换时拒绝发送。超时可同时表示结果未知。结果更新失败时保留待核实记录，先按运行号和调用号向源端核对，避免重复操作。
- 审计与会话独立保留，删除会话后仍可由有权限的运维人员核对。接入时用两个身份交错调用同一工具，检查下游收到的调用号、授权、受限记录和公开摘要，确认普通日志没有原始用户编号或敏感字段。

#### 确认业务操作

普通查询可用 `ReadOnly()`。高成本查询可指定 `ReadOnly(confirmation="confirm", describe=...)`。应用用 `require_confirmation=(RequireConfirmation(fn, describe),)` 收紧默认规则。写入须用 `WriteOperation`，默认逐项确认，只有明确的低风险操作才能指定 `confirmation="direct", low_risk=True`。

```python
from app.extensions import OperationKey, Preview, WriteOperation, current_tool_call, tool_policy


def describe(ctx):
    return Preview("确认报警", ctx.arguments["alarm_ref"], {"状态": "已确认"}, "更新该报警的处理状态")


@tool_policy(WriteOperation(
    identify=lambda ctx: OperationKey("alarm.ack", ctx.arguments["alarm_ref"]),
    describe=describe,
))
async def acknowledge(alarm_ref: str):
    """确认单条报警记录。"""
    return await equipment.acknowledge(alarm_ref, operation_id=current_tool_call().operation_id)
```

示例中的 `equipment` 由业务提供，源端须按操作号去重并做最终授权。每次调用只处理一笔业务写入。业务键使用稳定的动作域与对象引用，不使用调用顺序、展示文案或个人信息。本地写入未配回执适配器时，正常返回即承诺完成。涉及远端系统时请显式提供 `receipt`，以免把传输成功误认成业务成功。公开摘要只放可展示字段。业务条件可能改变时提供 `recheck(ctx, preview)`，返回 `Proceed()`、`Changed(new_preview)`、`Unnecessary()` 或 `Denied()`。更换真实参数时重新发起调用。

回执适配器用同步 `classify(ctx, result)` 返回 `WriteEvidence(state, source)`，状态可取 `completed`、`rejected`、`not_sent`、`unknown`。可选的 `async lookup(subject, operation_id)` 用当前主体查询原回执，查无记录返回 `None`。本地、直连和脚本的回执查询会单独申请 `data` 权限，名称为 `"receipt." + ".".join(原工具授权来源)`，参数只含 `operation_id`。业务还须核对源端归属、操作号和结果。回执可用 `value` 携带允许本次读取的内容，再用 `restore(ctx, evidence)` 还原原工具返回类型。缺少还原能力时，捕获 `OperationNotExecuted` 的 `already_completed` 分支，按需读取 `receipt`。

要向用户展示源端受理时间和进度，可在 `classify` 中返回 `WriteEvidence("completed", "service", executed_at=accepted_at, result_summary="已提交，待审批")`。`executed_at` 须为源端提供的带时区 `datetime`，历史按 UTC 展示。`result_summary` 仅填写获准公开的单行可打印文本，最多 255 个字符。两个字段均可省略，格式无效的字段留空。它们只随原写入的完成结果保存到确认历史，不进入独立审计或日志。后续 `lookup` 只核实执行状态，不把回执时间、查询明细或原始返回值补入历史。

重试不复用旧决定。源端明确拒绝后，仅在新尝试的回执查询明确允许 `resubmission_allowed=True` 时，才可按原操作号和当前策略重新办理。操作结果不明时应先人工核实。切换工具或更换业务键都不能解除同一问题下的写入限制。

直连 HTTP 写工具对预查请求传入 `extensions=read_request_extensions()`，实际写请求传入 `extensions=write_request_extensions()`。每次调用只允许一次写请求，显式传递操作号，禁用客户端自动重发。脚本从专属环境变量 `AGENT_OPERATION_ID` 取操作号。运行内短事务默认按写入排队，查询使用 `async with run.transaction(readonly=True) as conn`。不要在事务内等待确认或递归发起另一笔写入。

运行中通过 `GET /api/runs/{rid}` 或 `GET /api/sessions/{sid}` 读取 `pending_confirmation`。核对动作、对象、参数、影响和截止时间，再向 `POST /api/runs/{rid}/confirmations/{confirmation_id}` 提交 `{"decision":"approve"}` 或 `{"decision":"reject"}`。按实际前缀替换 `/api`。本人从其他入口提交同一决定仍返回 200，相反决定或失效返回 409，归属或标识错误返回 404，非法输入返回 422。响应丢失或 503 时重新查询。SSE 以 `confirmation.requested` 和 `confirmation.resolved` 通知变化，重连先取快照，再按游标补读。决定与实际执行分别见 `confirmations[].resolution` 和 `execution`。

拒绝、单项到期或写入结果不明时，后续写入受阻。可选步骤捕获 `OperationNotExecuted` 后按 `kind` 说明原因并继续查询。必要步骤应向上传播失败，避免误报归档成功。运行停止不撤销已经发出的写入。

#### 声明本地和远程工具

工具必须声明读写属性。未声明策略的工具不向模型开放，业务主动调用也会受阻。升级时逐项检查 `local_tools`、仅业务使用的直连函数、MCP 绑定和启用脚本。原有 `public_result` 和 `tool_results` 可以保留。

静态 MCP、Nacos 和 Skill 示例使用业务应用注册的只读别名。默认助手已注册 `query`，自建应用可将下面的 `adapters` 传给 `BusinessApp(tool_adapters=(adapters,), ...)`。配置文件中只写别名，不填写 Python 导入路径。

```python
from app.extensions import ReadOnly, ToolAdapterSet

adapters = ToolAdapterSet(operations={"query": ReadOnly()})
```

MCP 的 `policies` 按工具原名分别指定 `operation`。启用脚本可在包或单脚本上声明。两种配置均可通过 `result` 引用 `ToolAdapterSet(results=...)` 中的规则。本地工具用装饰器的 `result` 参数声明默认规则。应用的 `tool_results` 对同一目标整项替换默认结果规则，只影响当前应用。

**MCP 写入**需要先与接收方核实操作号去重、本人批准凭证校验及按主体和应用隔离的回执查询。确认服务具备这些能力后，在静态配置或 Nacos 的服务条目中声明契约。以下片段假设应用注册了 `ack`（`WriteOperation`）和 `query`（`ReadOnly()`），两项均供业务调用。

```json
{
  "tools": ["acknowledge_alarm", "get_operation_receipt"],
  "modelTools": [],
  "issuer": "agent-service-template",
  "ttlSeconds": 300,
  "policies": {
    "acknowledge_alarm": {
      "operation": "ack", "writeContract": "mcp-05",
      "audience": "equipment", "receiptTool": "get_operation_receipt"
    },
    "get_operation_receipt": {"operation": "query"}
  }
}
```

- `audience` 与接收方约定。回执工具须在同一服务中直接只读，接受字符串 `operation_id`，不附加确认或 `recheck`。查询时仍单独申请当前用户的权限和委托。服务账号只负责连接。
- 在两端安全注入 `MCP_DELEGATION_SECRET`（至少 32 个字符），标准签发器使用 HS256。也可以给 `BusinessApp(confirmation_signer=...)` 提供实现 `async sign(grant: ConfirmationGrant) -> str` 的对象。签发方应遵守接收端协议，使用每次独立的凭证标识和短有效期。密钥和凭证均不得写入绑定、提示词或日志。
- 用户委托中的应用标识要与运行归属一致。运行采用框架从 `AGENT_PRINCIPAL_ID`、`AGENT_ID` 派生的应用标识。批准后的凭证绑定原始参数，省略字段、传默认值和传空值有不同含义。回执不可核实时先对账，不能换操作号重发。参见仓内双实例自环回归测试 [test_mcp_service_loopback.py](../backend/tests/framework/test_mcp_service_loopback.py)。

**本地函数**可以直接交给模型。例如，新建 `backend/app/business/tools.py`，函数名应唯一，参数需支持关键字传入。

```python
from app.extensions import ReadOnly, tool_policy


@tool_policy(ReadOnly())
def count_characters(text: str) -> str:
    """统计文本字符数，包含空格和标点。"""
    return str(len(text))
```

同一模块有多个只读函数时可改用 `read_only_tools(fn1, fn2)` 批量声明。在 `agent.py` 导入 `from .tools import count_characters`，给已有的 `BusinessApp(...)` 加上 `local_tools=(count_characters,)`。启动时会校验函数能否按 AgentScope 生成的参数调用。重启后在 `GET /api/app` 的 `tools` 中查找函数，要求助手调用它统计 `abc`，展开回答上方的工具步骤条核对工具名和结果 `3`。

**HTTP 和 SDK 直连**可从[示例](../examples/direct-tools/tools.py)复制所需函数到 `backend/app/business/tools.py`。示例未注册到默认助手。替换示例中的 SDK 对象，或在服务端设置 `SAMPLES_BASE_URL` 和 `SAMPLES_AUTH`（完整认证头值）。HTTP 函数首参留给模板绑定，用 `/` 隔开业务参数。同一服务使用同步无参工厂，每次返回新客户端。装配权限策略时每次调用独立创建并关闭客户端，只有未装配策略的单人开发模式复用客户端至应用退出。不同认证分别定义工厂。请保留认证和请求钩子，跨协议、主机或端口的请求及重定向会被拒绝。

在 `bind(run)` 返回的异步钩子中，按函数引用调用，无需注册。比如查询失败时终止必需步骤，成功后仅公开状态。

```python
from app.extensions import BusinessFailure, DirectCallError
from .tools import public_status, query_sample

async def require_sample(run):
    try:
        return await run.call_direct(query_sample, sample_id="S001", summarize=public_status)
    except DirectCallError as error:
        raise BusinessFailure("无法核实样品状态。") from error
```

业务代码拿到完整值，自行选择加入模型上下文的字段。省略 `summarize` 时只留脱敏调用日志。可选步骤可按 `error.kind` 区分 `denied`、`invalid_arguments`、`timeout`、`failed` 后继续。异步函数直接等待，同步函数在线程执行。默认单次 20 秒，装饰器的 `timeout` 可设为有限正秒数，仍受整轮时限约束。超时或停止后下游可能仍在执行，模板不会重试，重新操作前应先核实结果。

要让模型也能调用，在 `agent.py` 导入该函数并在现有 `BusinessApp` 中设置 `local_tools=(query_sample,)`。装饰器须提供 `public_result`（返回可公开的非空文本或非空 JSON 字典），或者通过装饰器的 `result` / `BusinessApp.tool_results` 为该函数声明 [ToolResultRule](#分别设置模型和公开工具结果)。未配置 `ToolResultRule` 时仍须提供 `public_result`。应用可选用 `tool_results={query_sample: custom_rule}` 定制此目标的结果规则。重启后检查 `GET /api/app` 的工具名，引导助手查询样品，核对步骤条公开结果和追问中只有公开状态。SDK 示例可用同样方式注册 `query_sync` 或 `query_async`。

未启用 `ToolResultRule` 时，让 `public_result` 只返回必要字段，把模型判断所需的状态、编号等放在前面。AgentScope 会按 `tool_result_limit` 截断送入模型上下文的长结果。即使公开工具记录和回放保留了完整的公开字典，模型也可能看不到末尾字段。

**远程 MCP 工具**按[固定地址](../README.md#按固定地址接入-mcp)或 [Nacos 配置](../README.md#为业务-agent-准备-nacos-mcp-配置)接入。`tools` 指定业务可用范围，`modelTools` 是允许模型自主选择的子集。静态清单省略 `modelTools` 时仅限业务调用，Nacos 省略时继承 `tools`。两种来源设为 `[]` 时都只允许业务代码调用。

业务代码在异步钩子内用 `await run.call_mcp(service, name, arguments)`，由代码选定服务和工具，调用前核对目标和权限。需要在对话中展示结果时，传入 `summarize=...` 返回可公开的非空文本或字典。原生中间件的 `list_tools` 无法追加授权。

**核对单次 MCP 调用**　静态与 Nacos 接入均由框架在每个 `tools/call` 的 `params._meta` 写入 `app/run_id` 和 `app/invocation_id`。同一运行内多次调用共用运行号，每次调用号不同。两个标识只用于关联记录，不参与授权和业务去重。

成功时，框架从本次响应的 `structuredContent.result_meta.request_id` 读取工具请求号。若服务契约将元数据字段命名为 `metadata`，在 `BusinessApp(...)` 中按服务名和工具原名声明别名。

```python
mcp_result_meta_aliases={("equipment", "status"): "metadata"},
```

该声明只改变审计取值位置。上例仅读取 `structuredContent.metadata.request_id`，缺失或非法时留空，既不回退到默认字段，也不使用 HTTP 请求号。若业务需补充工单号，可在 `RunHooks.audit_fields` 的 `finish` 阶段从通过结果复核的 `view.receipt.structured_content` 选择允许留存的标识，先检查 `view.receipt` 是否为空。

返回 `isError` 时，框架从响应 `_meta["app/tool_error"]` 分别读取 `request_id`、标准错误码 `code` 和源端执行状态 `execution_state`。例如，Agent 本地拒绝时，审计显示未派发，远端请求号留空。MCP 收到后拒绝时，审计可同时显示已派发、失败原因 `mcp_access_denied` 和源端 `not_sent`。已派发后丢失回执时，按操作标识和调用记录向下游核实，模板不会自动重发。

#### 接入受控外部资源与系统集成

对接 MES、FDC、WMS 等厂内业务源系统时，推荐在 `app/business/integrations/` 封装系统集成防腐层，统一从 `app.extensions` 导入运行时能力（完整四数据源参考见 [examples/equipment-integration/](../examples/equipment-integration/README.md)，该示例不随挂载交付）：

1. **声明受控外部资源**：在 `BusinessApp(..., resources=register_resources)` 中注册 `ManagedClient`（或直接使用内置 `HttpClient`）。按重要性区分 `required=True`（启动失败回滚并阻断启动、未就绪时 `/api/health` 返回 503）与 `required=False`（失败记 `error` 但主应用仍可启动）。关闭时按逆序释放。
2. **跨层共用同一资源**：工具函数与 Gateway 内用 `current_resource(name)`，普通业务路由（`BusinessApp.router`）内用 `resource_for(request, name)`，运行钩子（`bind` / `after_result`）内用 `run.resource(name)`。
3. **受控 HTTP、异步与同步阻塞隔离**：
   - 使用 `registry.execution.with_overrides(...)` 在硬上限内派生单系统策略；
   - HTTP 源系统使用受控 `HttpClient`（固定 Origin、禁重定向/重试/跨调用 Cookie、流式增量解压字节上限；受信下游可开启 `propagate_correlation=True` 透传 `X-Agent-Run-ID` 与 `X-Agent-Invocation-ID`），配合 `@direct_tool(resource="mes.http", ...)` 在拿到并发槽位后自动执行权限复核与延迟写守卫；存量 `@direct_tool(http=...)` 保持兼容；
   - 异步 SDK 与同步阻塞 SDK 通过 `CallRunner.run_async` / `CallRunner.run_blocking` 执行，`run_blocking` 在超时后持续占住并发名额直至后台线程真正退出，资源关闭通过 `runner.finish_with` 延迟释放。
4. **受控查询、结果元数据与规范异常**：分页与只读列表使用 `QueryLimits`（`validate_requested` / `select` / `collect`）防范超限与异常游标；工具结果按需使用 `build_result_meta`、`ResultMeta` 与 `ListResult[T]`（字段名统一为 `result_meta` 与 `page_info`）；失败时抛出 `DependencyError` 或 `BusinessError`，框架自动写入脱敏审计 `reason` 与 `upstream_state`，对 `unknown` 状态追加防自动重试提示并联动写回执核对与本轮写阻断。
5. **停机排空与策略配置**：部署时通过 `AGENT_SHUTDOWN_TIMEOUT_SECONDS`（1–60 秒，默认 10 秒）与 `AGENT_INTEGRATION_*` 调整全局默认上限，详见 [`.env.example`](../backend/.env.example) 与 [系统集成与受控外部资源](current/agent-service.md#系统集成与受控外部资源)。

#### 按需对外共享工具（内置 MCP）

单应用对接厂内业务系统优先使用上文的进程内系统集成直连，无需启用 MCP。只有当本应用已开发的领域工具需要共享给其他异构 Agent 或开发工具（如 DSH）时，再按以下步骤开启内置 `/mcp` 暴露端（完整用法参考 [examples/equipment-integration/](../examples/equipment-integration/README.md)）：

1. **在 `BusinessApp` 勾选暴露清单**：通过 `exposed_mcp_tools=(...)` 传入已声明策略的工具函数或 `ExposedMCPTool(fn, required_scopes=..., authorize=..., output_policy=..., max_output_bytes=..., summary_builder=..., query_limits=...)`（允许同时引用 `local_tools` 与纯集成函数）。工具须返回严格模型（`extra="forbid"`、禁裸 `dict`/`Any`、顶层必含 `ResultMeta`）；`@direct_tool(resource=...)` 自动剥离仅位置客户端首参并在调用期注入托管 `HttpClient`，旧式 `@direct_tool(http=factory)` 须先迁移为 `resource=` 托管资源再暴露。
2. **授权与写工具回执**：未单独配置工具级 `authorize` 时，用户委托自动复用 `BusinessApp.access.decide`（工具级 `authorize` 优先，服务账号仅在钩子显式返回 `result_scope={"public_only": True}` 时允许只读且一律禁写）。只要暴露任意 `WriteOperation` 工具，启动前**必须**配置 `BusinessApp.mcp_receipt_provider`（按 `(application_id, subject_kind, subject_id, operation_id)` 隔离查询并返回带时区 `recorded_at` 的 `OperationReceipt`），框架自动在 `/mcp` 注册只读 `get_operation_receipt(operation_id)`。
3. **开启服务间配置与契约守卫**：在私有环境文件设置 `AGENT_MCP_SERVICE_ENABLED=true`，配置独立的 `AGENT_MCP_BEARER_TOKEN`（非 local 或非回环必填，≥ 16 字符）、`AGENT_MCP_DELEGATION_SECRET`（≥ 32 字符，留空回退 `MCP_DELEGATION_SECRET`）、`AGENT_MCP_ALLOWED_HOSTS`、`AGENT_MCP_ALLOWED_ISSUERS` 与可选 `AGENT_MCP_SERVICE_NAME` / `AGENT_MCP_CONTRACT_VERSION`（详见 [`.env.example`](../backend/.env.example)）。发布前运行 `python scripts/mcp_contract_snapshot.py --snapshot <快照文件>` 检查对外契约变化（`--write` 更新快照）。
4. **按需接入 Nacos 统一注册**：初期可直接让消费方通过 `static-mcp.json` 直连 `/mcp`；多应用动态发现时再开启 `AGENT_MCP_NACOS_ENABLED=true` 并填写 `AGENT_MCP_CONTRACT_VERSION`、`AGENT_MCP_NACOS_PUBLIC_HOST` 与 `NACOS_BASE_URL`（默认 `AGENT_MCP_NACOS_REQUIRED=false` 故障或同版本冲突降级不阻断主应用，`/api/health` 报告 `mcp_service.nacos_status`）。反向代理严禁向终端用户浏览器暴露 `/mcp`。

#### 分别设置模型和公开工具结果

普通本地函数、HTTP／SDK 直连、静态 MCP 和 Nacos MCP 未配置结果规则时沿用原有结果行为，但仍须声明操作策略。需要分别控制模型可见结果与公开工具结果时，在本地 `@tool_policy(operation, result=...)` 或直连 `@direct_tool(operation=..., result=...)` 的定义处声明默认 `ToolResultRule`；MCP 和 Skill 可通过可信部署配置的 `result` 引用 `ToolAdapterSet(results=...)` 中业务注册的规则。`BusinessApp(tool_results={...})` 仍兼容已有映射，按目标整项替换默认规则。键为 `local_tools` 中的函数对象，或 MCP 的 `(服务名, 工具名)` 二元组，只能指向本应用已注册的函数或获准的 MCP 工具。结果规则不授予权限；用户同意并不放宽结果可见性。`app.extensions` 导出 `ToolResultRule`。

```python
from app.extensions import ReadOnly, ToolResultRule, tool_policy

rule = ToolResultRule(
    model=lambda run, value: {"total": len(value)},
    public=lambda run, value: value[-2:],
    model_max_chars=800,
    public_max_chars=200,
)
@tool_policy(ReadOnly(), result=rule)
def records():
    """查询示例记录。"""
    return [{"id": 1}, {"id": 2}, {"id": 3}]

application = BusinessApp(..., local_tools=(records,))
```

- `model(run, value)` 必填，`public` 可为独立选择函数、`"same"` 或省略。省略（`None`）时公开结果隐藏；`"same"` 复用模型侧第一次转换的值，再分别按各自长度限制处理；独立函数分别调用一次。选择函数必须同步、接受 `run` 和原始结果两个参数、只做筛选或摘要，不做网络请求或业务写入；运行中返回非法类型按该侧转换失败处理。
- 返回值须为非空文本，或只含字符串键、有限数值和合法 Unicode 的 JSON 对象／数组，允许 `[]` 和 `{}`。文本按 Unicode 码点计长，JSON 按紧凑序列化文本计长。`model_max_chars` 和 `public_max_chars` 为正整数或 `None`（`None` 不限制）。模型侧文本仍超限时截取并明确告知内容不完整，JSON 仍超限时提示结果过大；模型侧还会检查 SDK 的上下文令牌预算，安全提示也放不下时终止运行。公开侧文本超限为 `truncated` 并保留前缀，JSON 超限为 `too_large` 且 `output` 为 `null`。
- 一侧转换失败不影响另一侧：模型侧失败时模型收到安全工具错误，公开侧失败时调用状态仍为 `success` 并记录 `conversion_failed`。两侧都失败也不暴露原值或原始异常；模板不因转换失败自动重调工具。
- 启用新规则后调用状态仍实时更新，结果收齐并筛选后，公开内容才一次性出现在 `tool.finished`、查询和历史中。未启用规则的工具保留原有流式展示。业务代码主动预查的 `run.call_local`、`run.call_direct` 和 `run.call_mcp` 仍返回获准的完整结果，默认隐藏该次调用，只有显式 `summarize` 才展示摘要。
- MCP 选择函数收到 `CallToolResult`，可读取 `content` 与 `structured_content`（协议字段 `structuredContent`）；模板不自动拼接两者，也不透传未经筛选的文本。

工具记录的 `status` 表示调用是否成功，`output_status` 表示公开 `output` 的展示状态。查询成功时仍可能没有可展示内容；无权访问、调用失败或超时使用 `status` 和安全错误区分，不能当成成功的空集合。

| `output_status` | 公开的 `output` | 含义 |
| --- | --- | --- |
| `available` | 筛选后的结果，可以是空数组或含空数组的对象 | 可展示；空集合可明确表示零条 |
| `hidden` | `null` | 业务规则隐藏结果，仅保留调用信息 |
| `truncated` | 已截取的非空文本 | 内容不完整 |
| `too_large` | `null` | 结构化结果超限，无法完整展示 |
| `conversion_failed` | `null` | 公开侧转换失败，无法展示 |

### 关联页面对象

1. 在后端给 `BusinessApp` 设置 `context=ContextPolicy(schema=Reference, authorize=authorize)`。`Reference` 是 Pydantic 模型，只含必要标识（如 `reference: str`），启用 `strict=True`、`frozen=True`、`extra="forbid"`。字段必须能按原名保存为 JSON 并原样恢复。
2. 实现异步 `authorize(request, context)`，省略对象时收到 `None`。提供对象且配置了访问策略时，还须通过 `decide` 对 `kind="object"` 的判断。两者与准入共用一次核验时限。对象被拒返回 403 `object_denied`，核验异常返回 503。实际读写对象时仍须[按本次访问授权](#按本次访问授权)。
3. 页面用 `useChatBinding({ key: reference, context: { reference } })`。对应的 `POST /api/runs` 请求携带 `context`，在 `bind` 中通过 `run.context` 取得已验证的对象。未声明或无法原样保存的引用返回 422。

重试时服务恢复原对象并重新鉴权。变更字段时同步迁移历史引用，无法恢复的旧引用返回 409。会话历史按应用和用户隔离。失去对象权限后，仍有助手访问权限的本人可回看已交付的回答。重新查询或复用未交付的数据时须核对当前权限。

#### 复核历史来源和回读权限

配置 `ContextPolicy` 后，如需回读已卸载内容，让 `authorize` 返回异步复核函数。下面的 `identify`、`may_use`、`may_read` 由业务实现。只捕获已核实的主体标识，每次复核都查询当前权限。

```python
from app.extensions import ReadTarget


async def authorize(request, context):
    subject_id = await identify(request)
    if not await may_use(subject_id, context):
        raise PermissionError

    async def recheck(target: ReadTarget) -> bool:
        return await may_read(subject_id, target)

    return recheck
```

`may_read` 应核对会话、当前运行、来源运行（`origin_run_id`）、来源（`source`）、作用域和对象（`scope`、`context`）。`ref=None` 表示检查来源。有引用且 `start=None` 时检查目录可见性。回读具体页时还要检查从零开始的 `start` 和请求长度 `count`，单位按引用对应的记录数或字符数。仅明确返回 `True` 时放行。引用本身不授予权限。

框架会保存已送达页的引用和范围，在追问、摘要和重试时重新核对派生回答的依据。重试会重新调用 `authorize`。返回 `None` 仍可普通追问并使用已授权的当前对象事实，但会关闭受保护的卸载回读，也不会再向模型提供依赖这些回读页的回答。撤权不改写已经交付的公开历史。

接入 `AccessPolicy` 的应用还要对历史来源判定 `reuse`。例如脚本执行时的来源为 `("skill", "wafer-check", "mean.py")`，复用时为 `("tool", "skill", "wafer-check", "mean.py")`。框架同时核对原运行、当前包的脚本权限和入口。业务侧的 `ReadTarget.source` 仍使用原来的简短来源，按对象和页范围复核。

### 保存结果与重试

- **预算与重试**　每次重试重新调用 `bind`，按当前配置从零计量，原运行的用量和记录保持不变。已经发出的业务操作不会撤销，重试写入前仍需核对幂等性。
- **保存后处理**　在已有 `bind` 内定义 `async def archive(answer: str)`，将 `after_saved=archive` 加到同一个 `RunHooks`。SDK 回复和状态、模板正文均确认保存后才执行，最终正文为空时跳过归档并判为失败。网页此时可能已显示完整回答，业务成功仍以 `completed` 为准。`after_saved` 沿用既有兼容契约：接收正文字符串并返回 awaitable，可以是 `async def`，也可以是返回 Future 等 awaitable 的同步函数。结构化运行要改用下一节的 `after_result`；它必须是接收一个 `RunResult` 的 `async def`。
- **执行期限**　保存后处理计入[整轮执行时限](../README.md#运行与模型超时)。到期后，`run.transaction()` 和 `run.call_mcp(...)` 会拒绝新操作。让取消继续传播，避免同步阻塞事件循环。已经发出的业务操作仍需核对实际结果。
- **失败处理**　必需步骤失败时抛出 `BusinessFailure` 子类，用类属性 `code`（1–64 字符，不能全为空白）和 `public_message` 提供固定公开信息。无效值分别回退到 `business_error` 和 `业务处理失败。`。可选步骤的异常由业务代码处理。
- **防止重复写入**　`POST /api/runs/{run_id}/retry` 不带请求体和查询参数，沿用原问题和原执行起点。用 `original_run_id`、对象标识和操作类型查重，用 `run_id` 区分尝试，`retry_of_run_id` 指向直接来源。停止和失败不会撤销已提交的写入。写入响应丢失时先按查重键核对结果。
- **升级前的写入**　0009 迁移保留旧历史，不补造操作号。业务接入方须在开放旧问题重试前核对既往写入。存在未核实风险时，用业务侧 `recheck` 阻止派发并提示人工核实。不能用同名工具、问题文本或查无回执来判定可以补发。

#### 结构化终稿

在 `agent.py` 中用 `OutputType` 声明可选的输出类型，按声明顺序加入 `BusinessApp(output_types=(...,))`。`name`、`description` 须为非空文本，`name` 不能有首尾空白或重名。`schema` 是 Pydantic 模型类，根模型及所有嵌套模型（含容器、联合、递归引用及 Python 命名类型别名展开后的模型）都要设置 `model_config = ConfigDict(strict=True, extra="forbid")`；字段上用 `Field(strict=False)` 显式放宽也会在启动时报错。声明的字段默认值必须满足字段类型和约束。所有使用 `default_factory` 的字段（包括无参工厂）都须在模型或字段上设置 `validate_default=True`，否则启动失败。字段设置优先于模型设置。Pydantic 会在每次生成默认值时校验实际结果。根字段不能使用 SDK 注入的 `_agent_state` 或 `self`。校验失败会指出类型与字段。模板不会新增、改写或补默认值到声明的模型。

嵌套的 `TypedDict` 可继承外层模型的严格配置。如果用 `@with_config` 单独配置，即使只想设置标题，也要保留 `strict=True` 和 `extra="forbid"`。启动时会检查实际生效的配置和字段的静态默认值，错误会指出嵌套字段路径。

交付对象沿用 SDK 原生 `model_validate` 后的 `model_dump(mode="json")` 结果，模板不会改写字段名或补回被排除的字段。使用 `alias` 时模型按别名传入，交付对象使用字段名（例如 `value: int = Field(alias="valuePid")` 的输入是 `valuePid`，回调与查询收到 `value`）；`Field(exclude=True)` 会从交付对象移除字段，自定义验证器或序列化器也会改变结果。要让输入字段与交付字段一致，请使用同名普通字段，不声明别名、`exclude` 或自定义序列化；其他用法须按 `model_dump(mode="json")` 的实际结果核对调用方契约。

调用方在 `POST /api/runs` 中传可选的 `output_type`，每次提问单独选择；省略即普通文本。未知类型、空白或非字符串返回 422，且不创建运行。`GET /api/app` 的 `output_types` 只返回 `name` 和 `description`，调用方提交的 Schema 等未知字段会被拒绝。本次运行的 `Run.output_type` 可用于预查、提示词和保存后处理，选择类型不扩大工具或数据权限。

结构化运行期间只允许 AgentScope 自带的 `GenerateStructuredOutput` 工具在本回复内按原始参数执行 Pydantic 严格校验并纠正。该工具不出现在 `GET /api/app` 的 `tools`、模型提示词的能力清单、公开工具事件、运行详情或会话历史中。成功时运行详情与会话查询都返回同一个 `structured_output`；只有对象的回答 `answer` 是空字符串，文字说明仍可实时阅读。正文中的 JSON、业务工具结果、上一轮对象和 SDK 占位文字都不能代替本次校验通过的对象。失败、停止或中断时 `structured_output` 为 `null`，追问起点不推进；`output_type` 保留本次选择，失败时仍可识别，`answer` 始终为字符串。

业务代码可在 `bind(run)` 中按 `run.output_type` 预查并用 `run.update_prompt(...)` 提供本次要求或数据。省略类型的普通追问仍接续最近一次成功运行；模板在下一轮前把上一轮内部输出工具调用替换成标有“上一轮结构化结果”的助手文本，保留真实正文、业务工具结果和其他历史。重试沿用原问题、上下文和类型名，按当前同名结构、授权与预查重新执行；类型已下线时重试返回 409，旧记录仍可原样查看。

要让追问精确保留每条记录的编号，可从 `app.extensions` 导入 `Keep`，给 `OutputType` 设置 `retain=(Keep(scope="session", each="/rows", fields=("/id",)),)`。会话级字段可跨对象使用，仅限当前对象的字段用 `scope="object"`。`each` 按交付对象中的 JSON Pointer 定位数组，例如嵌套路径 `/report/rows`。原对象完整时不重复补入编号，卸载后按权限补入。即使另有 `notes` 数组，只要声明的数组路径唯一，回读该数组就只返回指定行。

#### 统一结果回调与 RunResult

`RunHooks(after_result=archive)` 的回调接收只读的 `RunResult`：`output_type`、`answer` 与 `structured_output`（文本运行的对象为 `None`）。`structured_output` 来自独立 JSON 快照，每次读取都会返回新的原生字典副本；在回调里修改它不会改变已保存的对象、查询或追问内容。`app.extensions` 同时导出 `RunResult`。

| 本次绑定 | 文本运行 | 结构化运行 |
| --- | --- | --- |
| 无回调 | 允许 | 允许 |
| 仅 `after_saved` | 允许，收到正文字符串 | 配置不兼容，运行失败 |
| 仅 `after_result` | 允许，`structured_output` 为 `None` | 允许 |
| 两者都绑定 | 配置冲突，运行失败 | 配置冲突，运行失败 |

模板在业务预查和模型调用前检查这四种绑定和回调接口。`after_result` 必须是可接收一个 `RunResult` 的 `async def`；`after_saved` 保留既有兼容契约，必须是可接收一个正文字符串并返回 awaitable 的可调用对象（`async def`，或返回 Future 等 awaitable 的同步函数）。`after_saved` 的返回值不是 awaitable 时，本次运行以 `callback_invalid` 失败；不会在模型调用前拒绝返回 Future 的同步回调。回复、Agent 状态和本次结果确认保存后才调用回调一次；必需步骤失败时运行结果为 `failed`，不交付对象也不推进追问起点。回调在整轮执行时限内运行，`run.transaction()` 和 `run.call_mcp()` 在到期或停止后拒绝新操作。

**从 `after_saved` 切换到 `after_result`**：把 `async def archive(answer: str)` 改为 `async def archive(result: RunResult)`，原正文改读 `result.answer`，需要时再读 `result.output_type` 和 `result.structured_output`；把 `RunHooks(after_saved=archive)` 改为 `RunHooks(after_result=archive)`，不要同时保留两个（会冲突）。按上面的表格逐个核对 `bind(run)` 的返回分支，结构化运行不能返回 `after_saved`。业务写入仍需用 `original_run_id` 等标识保持幂等：提交确认丢失时，模板只对同一份幂等提交重试确认，不会重新进入业务回调；用户主动发起新的重试运行才会再执行并回调一次。模板不会替你重放或撤销已完成的写入。

### 增加业务接口和表

- 在业务包内定义 FastAPI `APIRouter`，通过 `BusinessApp.router` 注册。路由只写相对路径，如 `/status`。默认不挂载业务路由。注册后路径为 `{AGENT_API_PREFIX}/business/status`，页面通过宿主请求客户端访问同源 `/api/agent/business/status`。模板先检查应用准入。路由内通过 `principal_for(request)` 取得用户，按业务规则核对要访问的数据范围。
- 有业务表时由管理员先准备独立 schema 和授权。通过 `BusinessApp.database` 注册 `BusinessSchema(name, metadata, versions, grants)`，指定 SQLAlchemy 元数据、业务修订目录和按表声明的 `TableGrant`。`TableGrant` 只声明运行所需的表和序列权限，模板在启动时检查，不会替账号授予或撤销权限。每个 schema 保持一个迁移头。
- 在运行中用 `async with run.transaction() as conn`，在路由中用 `async with business_transaction(request) as conn`。短事务在调用外部模型或工具前结束。

## 开发业务前端

### 宿主前端的四处接入点

以下以生成到 `src/modules/agent/` 的 React 模块为例。使用初始化器时保留生成的 `AgentProvider.tsx` 和 `identity.ts`。手动接入时，由宿主提供登录守卫、路由和身份复核。

1. **依赖**　在宿主的 `package.json` 和锁文件中管理依赖。复用宿主已有 React 与 React DOM，对话模块采用自包含样式与轻量原语（无需安装 Ant Design 或配置 Tailwind 等 CSS 编译插件），按[测试宿主依赖](../test-host/package.json)补齐 `clsx`、`lucide-react`、`mdast-util-find-and-replace`、`mdast-util-from-markdown`、`mdast-util-gfm`、`mdast-util-math`、`micromark-extension-gfm`、`micromark-extension-llm-math`、`prismjs`，以及按需异步分块加载的 `katex` 与 `mermaid`（TypeScript 项目同步补充 `@types/katex` 与 `@types/prismjs`）。
2. **路由和页面**　独立页同时注册 `/chat` 和 `/chat/*`，两条路由均要求 `business:agent:use`。保留登录守卫，并让站点支持直接刷新会话地址。仅 API 项目无需安装对话模块。
3. **代理**　在 `vite.config.ts` 和部署网关中优先匹配 `/api/agent/`，再匹配业务后端的 `/api/`。按[代理与鉴权](#代理与鉴权)选择重写或透传。
4. **身份变化**　宿主在退出、账号切换和认证失效时[重置对话身份](#登录退出与切换账号)。以下示例只展示同源 Cookie 与对话提供器的连接。`onInvalidated` 由宿主负责清理当前选择、暂停独立页并触发一次登录复核。

```tsx
import { ChatPage, ChatProvider, businessOutputRenderers, businessToolRenderers } from "./agent";

export function AgentRoute({ base, onInvalidated }: {
  base: string; // 站点前缀，以 / 结尾，例如 /tools/
  onInvalidated: () => void;
}) {
  return (
    <ChatProvider
      baseUrl={base + "api/agent"}
      credentials="same-origin"
      getAuthHeaders={() => ({ "X-App-Client": "browser" })}
      onIdentityInvalidated={onInvalidated}
      renderers={businessToolRenderers}
      outputRenderers={businessOutputRenderers}
    >
      <ChatPage home={base + "chat"} />
    </ChatProvider>
  );
}
```

`ChatPage` 的 `home` 是浏览器实际路径。默认 `/` 作为首页时，会话地址为 `/chat/{session_id}`。部署到 `/tools/` 并指定 `home="/tools/chat"` 时，会话地址为 `/tools/chat/{session_id}`。`ChatProvider` 还可选传 `theme`（`"light" | "dark" | "auto" | "inherit"`；独立页缺省提供三态切换，嵌入式缺省 `"inherit"` 跟随宿主主题）和 `debug`（开启后在每轮操作栏显示 `run_id`、`session_id` 等研发排查浮层，生产环境面向普通用户默认关闭）。悬浮窗、侧栏或内嵌面板放在宿主业务页面时，把同一套 `ChatProvider` 配置移到它们共同的父节点即可。

### 代理与鉴权

在宿主 Vite 的 `server.proxy` 中将以下规则放在通用 API 规则之前。示例中的 `paths` 与页面采用同一部署路径，根站点的 `paths.apiBaseUrl` 为 `/api`。

```ts
[paths.apiBaseUrl + "/agent/"]: {
  target: "http://127.0.0.1:15002",
  rewrite: (path: string) => "/api/" + path.slice((paths.apiBaseUrl + "/agent/").length),
},
```

- **重写**时保留后端默认 `AGENT_API_PREFIX=/api`。根站点的 `/api/agent/health` 转为 `/api/health`。部署在子路径下时，上例同时去掉站点前缀。
- **透传**时设后端 `AGENT_API_PREFIX=/api/agent`。根站点移除 `rewrite`，子路径站点仅剥离站点前缀。两种模式都需保留查询参数、认证头或 Cookie、`X-Chat-Viewer` 和 `Last-Event-ID`，并按[流式输出部署与回退](../README.md#流式输出部署与回退)关闭 SSE 缓冲与缓存。
- **同源 Cookie** 使用上方示例。网页变更请求携带 `X-App-Client: browser`，由服务端核对来源。禁止把凭据放入链接、页面对象或对话状态。
- **Bearer** 客户端单独使用 `Authorization`，不传网页标记。纯令牌宿主应设置 `credentials="omit"`，用 `getAuthHeaders` 在每次请求和 SSE 重连时提供当前令牌。
- **隔离内部 `/mcp` 路径**　若后端开启了内置 MCP Service（`AGENT_MCP_SERVICE_ENABLED=true`），宿主代理和面向终端用户的反向代理**只允许转发 `AGENT_API_PREFIX`**，严禁将根路径 `/mcp` 暴露给浏览器或终端用户。

### 登录、退出与切换账号

在上例的 `token-store.ts` 中写入 `import { resetChatIdentity } from "../../modules/agent/core";`，从核心层导入可以保持页面组件按需加载。宿主退出或切换账号时，**先同步调用 `resetChatIdentity()`，再变更登录态**，同时清理宿主自行保存的会话选择。多标签页由宿主同步通知其他页面执行相同清理。外部账号变化无法由助手即时感知。整页导航后助手重新初始化。

重置会取消在途请求、关闭订阅并清空助手状态，业务页面保留。收到 401 或 409 `viewer_changed` 时，`onIdentityInvalidated` 通知宿主复核。已装配的独立页清除旧会话地址，等用户手动重开。聚焦复核暂时隐藏页面时保持订阅，真正卸载时再解绑。页面恢复可见或重新获得焦点时先复核身份，确认无变化后再显示积压的结果。网页将 `{baseUrl}/app` 返回的 `viewer_key` 作为 `X-Chat-Viewer` 随后续对话请求发送，供后端识别旧请求。该标记不能授权。若数据权限变化导致本轮停止，可主动重新读取会话。确认权限恢复后需自行重新提问。各类提示与恢复操作见[网页对话](current/web-chat.md#身份变化与权限提示)。

### 嵌入悬浮窗、侧栏与内嵌面板

在 `src/modules/` 下添加业务页面组件，由上层提供 `ChatProvider`。推荐直接挂载自带右下角圆形 AI 悬浮触发球的 `ChatWidget`，无需宿主页面额外设计开关按钮，用户可在右下悬浮窗与右侧边栏停靠间一键切换并最小化保活：

```tsx
import { ChatWidget, useChatBinding } from "./agent";

export default function EquipmentWorkbench({ deviceId }: { deviceId: string }) {
  const binding = useChatBinding({
    key: deviceId,
    context: { device_id: deviceId },
    contextLabel: "设备 " + deviceId,
  });
  return (
    <main>
      {/* 宿主业务视图 */}
      <ChatWidget binding={binding} defaultLayout="floating" />
    </main>
  );
}
```

- **受控右侧栏 `ChatDrawer`**：若宿主顶栏已有专属入口按钮，可用 `<ChatDrawer binding={binding} open={open} onClose={() => setOpen(false)} />` 由宿主受控开关，支持用户拖拽左边缘调整阅读宽度。
- **常驻内嵌面板 `ChatPanel`**：需要固定嵌在页面分栏容器内时，使用 `<div style={{ height: 560 }}><ChatPanel binding={binding} /></div>`。

收起悬浮窗或侧栏只隐藏面板，在途流式回答与待确认倒计时继续保活，`ChatWidget` 悬浮球会同步展示运行中状态或待确认角标。

### 选择会话与绑定参数

- `key` 决定当前页面内复用哪段对话。固定键可跨对象共用会话，按对象分配稳定键可分别续问，每次进入分配新键可另起对话。
- `sessionId` 用于指定已有会话。整页刷新后要恢复面板，由宿主保存 `binding.sid`，重新挂载时传回 `sessionId`。
- `context` 只随本次提问传递[已声明的对象引用](#关联页面对象)；可选 `contextLabel` 在输入框下方工具栏显示「携带对象」胶囊开关，用户可对单次提问临时取消携带。切换对象后重试历史问题，仍使用原运行记录的对象引用。
- `outputType` 可为当前业务场景预设已注册的[结构化输出类型](#结构化终稿)（传 `""` 预设为普通文本），用户在发送前仍可在输入框工具栏临时改选。

### 定制工具结果与结构化终稿展示

默认步骤列表按五类 `output_status` 展示公开工具结果与状态说明，默认结构化终稿卡片渲染键值／表格视图、字段引用角标与复制 JSON。需要业务专属展示时，在受升级保护的 `renderers/` 目录编写渲染器并注册到 `renderers/index.ts`。

1. **工具结果渲染器 `ToolRenderer`**：仅在 `output_status` 为 `"available"` 或 `"truncated"` 时调用，接收经 `structuredClone` 隔离的公开副本（`initiator`、`source`、`name`、`status`、`output`、`output_status`）。例如在 `renderers/Count.tsx` 处理前文的本地计数工具：

```tsx
import type { ToolRenderer } from "../core";

export const renderCount: ToolRenderer = ({ source, name, status, output }) => {
  if (source !== "local" || name !== "count_characters" || status !== "success") return null;
  if (typeof output !== "string" || !/^\d+$/.test(output)) return null;
  return <strong>共 {output} 个字符</strong>;
};
```

2. **结构化终稿渲染器 `OutputRenderer`**：按 `output_type` 定制已完成运行的结构化结果卡片，可结合 `citations` 与 `openOriginal(n)` 触发原文鉴权打开：

```tsx
import type { OutputRenderer } from "../core";

export const renderRiskCard: OutputRenderer = ({ output_type, output }) => {
  if (output_type !== "risk_analysis") return null;
  return (
    <div>
      <strong>风险等级：{String(output.risk_level ?? "-")}</strong>
    </div>
  );
};
```

在 `renderers/index.ts` 将函数分别加入 `businessToolRenderers` 和 `businessOutputRenderers`。渲染器按数组顺序匹配，返回 `null` 交给下一项；无匹配或渲染抛错时由内置 `ErrorBoundary` 捕获并自动回退默认视图，不影响整轮回答阅读。

## 验证、交付与升级

按改动选择检查项，在业务测试目录补充对应回归。业务仓遵循本仓协作规则。模板维护者仅在向 `main` 创建非纯文档 PR 前须通过[完整离线测试](../README.md#完整离线测试)。临时集成、组合版本和文档改动沿用[验证范围和 PR 示例](contributing.md#验证范围)。按[专项验收](../README.md#专项验收)准备浏览器或测试库。

| 改动 | 运行位置与命令 | 验收重点 |
| --- | --- | --- |
| 业务 Agent | 在 `backend/tests/business/` 加入 `test_*.py`，从 `backend/` 运行 `uv run --locked pytest -q tests/business` | 模板已提供 `__init__.py`，新用例自动进入全量。 |
| 工具、运行规则 | 在 `backend/` [选择关联模块](../README.md#日常验证)，如 `uv run --locked pytest -q tests/framework/test_tool_boundary.py` | 按改动核对导入边界、工具结果、停止与重试。用网页和 API 对照同一 `run_id`。 |
| 数据与恢复 | `backend/` 下 `uv run --locked python -m app.migrate`，`uv run --locked python tests/check_restart.py` | 独立迁移命令仅适用于 PostgreSQL。重启脚本默认验 SQLite，设置 `STORE_TEST_POSTGRESQL_URL` 和 `STORE_TEST_DATABASE_TARGET_FILE` 后验专用 PostgreSQL 测试库。在测试库核对修订与权限，另验旧数据升级与回退。重启后核对中断状态和追问起点。 |
| 宿主接入 | 在业务前端运行宿主的类型检查和生产构建，如 `npm run typecheck`、`npm run build` | 验证代理、登录和 SSE。切换账号后旧内容应清空，退出后订阅应关闭。 |
| 模板页面与嵌入 | `test-host/` 下 `npm ci`、`npm run build`、`npm run test:contract`、`npm run test:e2e` | 检查导入、类型与浏览器行为。验证收起再打开、切换对象、刷新续问和旧链接。 |

**核对宿主体积预算**　对话模块通过动态 `import()` 将重型富媒体引擎（`katex`、`mermaid`、数学语法扩展及各语言 `prismjs` 语法包）拆分为按需加载的独立异步 chunk，控制首屏主入口包体增长（见 [ADR 0028](adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md)）。若宿主前端配置了静态产物总大小预算，异步分块仍会计入构建产物总量；请以实际产品路由执行 `npm run build`，分别核对首屏主入口体积与总产物预算，单独通过类型检查不能说明构建达标。

- **交付**前验证后端直连 API、宿主网页与同源代理。按[发布指南](releases/README.md#发布应用)交付后，在各目标环境完成[部署核对](first-deployment.md#启动与核对)。
- [升级已挂载的子树](releases/README.md#升级已挂载的子树)时，在干净的升级分支（避开 `main`、`stable`）上从业务仓根目录执行 `python agent/scripts/template.py upgrade <目标标签>`，核对受保护目录的差异报告、共享文件和逐版发布说明。保留应用名、服务主体和 Agent 标识，解决冲突并暂存，再验证旧会话、业务迁移与自定义行为。提交前执行 `python agent/scripts/template.py finish` 更新基线。
