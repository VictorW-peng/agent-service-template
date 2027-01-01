# Agent 服务模板架构与开发指南

[初始化并跑通默认助手](#初始化并跑通默认助手) · [查目录与升级边界](#项目结构与架构设计) · [按任务找修改位置](#开发业务-agent) · [接入业务前端](#开发业务前端) · [验证与升级](#验证交付与升级)

## 模板概览

业务仓库从模板正式版标签挂载服务，继续使用产品唯一的宿主前端：

- **后端**：在 [backend/app/business/agent.py](../backend/app/business/agent.py) 中组合 AgentScope 声明、提示词、工具与业务扩展，导出 `BusinessApp` 实例 `application`。可交付标准源码部署包或单后端镜像。
- **前端**：按需从[对话模块](../frontend-module/index.ts)引入独立完整页、右下角悬浮窗（含圆形 AI 悬浮球）、右侧栏或内嵌面板，随宿主构建和发布。纯 API 项目可不挂载前端。

| 能力 | 模板负责 | 业务团队负责 |
| --- | --- | --- |
| Agent 执行 | 模型接入、排队、流式输出、窗口压缩与工具调度 | 角色、提示词、工具、原生中间件或 Agent 子类 |
| 对话界面 | 四类对话组件、富媒体流式渲染、步骤折叠、引用角标、结构化卡片与就地确认 | 页面路由、会话绑定、业务对象引用、输出类型及自定义渲染器 |
| 服务与数据 | 标准 API、SSE 恢复、观测审计、权限复核与迁移校验 | 业务 API、认证授权策略、完成后业务写入与独立业务表 |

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

下表以模板仓路径为基准；挂载到业务单仓时 `backend/` 通常位于 `agent/`，独立后端仓则位于仓根 `.`。后端接口默认前缀为 `/api`，宿主页面通常通过同源代理前缀 `/api/agent` 访问。

| 模板路径 | 业务单仓示例 | 作用 |
| --- | --- | --- |
| [backend/](../backend/AGENTS.md) | `agent/` | 自包含服务根目录，含 `app/`、`tests/`、依赖锁、配置示例及启停脚本 `service.sh` / `service.ps1` |
| [backend/scripts/](../backend/scripts/) | `agent/scripts/` | 双端开发脚本、模板挂载与升级、源码制包、单服务镜像发布、Skill 离线制包与脚本测试 |
| [backend/template.json](../backend/template.json) | `agent/template.json` | 模板来源与版本；初始化后另生成 `application.json` 记录业务身份与基线 |
| [frontend-module/](../frontend-module/index.ts) | `frontend/src/modules/agent/` | 可选白盒前端对话源码，依赖与构建配置由宿主统一维护 |
| [test-host/](../test-host/src/main.tsx) | 不挂载 | 模板仓研发测试宿主、开发代理与浏览器回归 |
| `scripts/`、`docs/`、`examples/` | 不挂载 | 模板发版、文档与参考示例（直连工具 [direct-tools](../examples/direct-tools/)、系统集成防腐层 [equipment-integration](../examples/equipment-integration/)、[Nacos 配置](../examples/nacos/)） |

### 后端

[serve.py](../backend/app/serve.py)（开发／部署启服）、[main.py](../backend/app/main.py)（ASGI 入口）和 [migrate.py](../backend/app/migrate.py)（独立迁移）共用 [bootstrap.py](../backend/app/bootstrap.py) 加载 `app.business.application`。业务包导入时仅应构造声明与读取本地静态资源，避免在导入期建立外部连接。

| `backend/app/` 模块 | 职责与边界 |
| --- | --- |
| `business/` | **业务自有目录**（[轻量受管文件除外](#代码归属与升级保护)）。维护助手声明、提示词 `prompts/`、工具、路由与独立业务迁移 `db/versions/`；仅依赖原生 AgentScope、[app.extensions](../backend/app/extensions.py) 与业务自有库。 |
| `framework/extensions.py` | 实现业务扩展的公开声明、运行钩子能力、受控工具调用与短事务接口。 |
| `framework/integrations/` | 系统集成运行时底座：受控外部资源生命周期、`ExecutionPolicy`、`CallRunner`/`BlockingExecutor`、受控 `HttpClient`、`QueryLimits`、`ResultMeta`/`ListResult` 与规范异常映射。 |
| `framework/mcp_service/` | 默认关闭的服务间 `/mcp` 暴露端：安全中间件、工具调用委托核验、按策略验证写确认凭证、字节裁剪与同仓 Nacos 发布。 |
| `framework/prompts/` | `bundle.py` 校验清单，`manager.py` 组装四层基础正文，`task_context.py` 提供可信变量。 |
| `framework/api/` | HTTP 参数校验、身份准入入口、标准对话／知识库接口与 SSE 编码。 |
| `framework/runtime/` | 运行协调核心：受理、派发、定期权限复核、正文封批与事件恢复、运行观测与中断恢复。 |
| `framework/agentscope/` | 对接 AgentScope SDK 的模型、队列、上下文窗口压缩、能力发现、本地 Skill 与直连工具适配。 |
| `framework/tools/` | 静态与 Nacos MCP 发现、契约校验、发送前授权复核与调用审计。 |
| `framework/db/` | PostgreSQL／SQLite 存储、单账号目标核准与迁移锁、运行权限校验及独立审计表。 |
| `framework/config/` | 路径解析、三环境配置加载与健康检查辅助。 |

### 前端

宿主从 [index.ts](../frontend-module/index.ts) 导入组件、会话绑定与类型，并引入 `style.css`（参考[测试宿主装配](../test-host/src/main.tsx)与[嵌入示例](../test-host/src/Host.tsx)）：

| `frontend-module/` 目录 | 职责与边界 |
| --- | --- |
| [core/](../frontend-module/core/index.ts) | 请求封装、SSE 流式恢复、重试分支聚合、原文鉴权打开、确认提交、身份复核与会话绑定；仅依赖 React 与协议类型，不导入组件或样式。 |
| [components/](../frontend-module/components/) | 独立完整页、悬浮窗、侧栏和内嵌面板的 UI 与富媒体 Markdown／公式／流程图／步骤／引用／卡片渲染，不依赖宿主组件库。 |
| [renderers/](../frontend-module/renderers/index.ts) | **业务自有目录**（升级受保护）。导出 `businessToolRenderers` 与 `businessOutputRenderers`。 |
| [style.css](../frontend-module/style.css) | 自包含双主题样式，作用域限定在 `.agent-chat-root`、`.ag-launcher-fab` 与 `.ag-float-portal`，自动继承宿主 `--app-color-*` 变量，无需额外 CSS 插件。 |

### 代码归属与升级保护

[子树升级](adr/0021-split-delivery-and-subtree-mounting.md)仅对 `application.json` 记录的挂载目录执行三方合并，仓内其他业务后端、算法服务或宿主路由均不受影响：

- **目录级保护**　后端 `app/business/`、`tests/business/` 和 `frontend-module/renderers/` 默认跳过三方合并，保留未跟踪与被忽略文件。脚本列出排除的样板路径，差异须自行比较。
- **轻量应用例外**　[backend/startup.json](../backend/startup.json) 的 `upgrade.light_managed` 列出 19 个随模板升级的 `app/business/light/**` 文件（含 README）。定制受管文件可能阻断升级，旧修订禁止改写。台账 `app/business/light/ledger.py` 与扩展 `app/business/light_extensions.py` 仍受保护。
- **挂载根目录保护**：`application.json`、后端 `.env` 与除 `.env.example` 外的 `.env.*`，以及前端 `.env.private`、`.env.*.local` 均不参与合并。
- **三方合并范围**：后端 `app/framework/`、脚本、部署模板、依赖锁、`.env.example`，以及前端 `core/`、`components/`、`style.css`。业务代码应通过 `app.extensions` 与模块根出口接入框架，框架绝不反向导入业务代码。

### 一次对话如何完成

```mermaid
sequenceDiagram
    participant UI as 网页或 API 客户端
    participant API as 标准 API
    participant R as 运行协调
    participant S as AgentScope 与业务 Agent
    UI->>API: POST /api/runs
    API->>API: 解析用户登录或委托，核验应用与助手准入
    API->>R: 校验输入、会话归属与对象权限后受理
    R-->>API: 返回 202、session_id、run_id
    R->>S: 复核历史来源并绑定本轮身份与钩子后执行
    UI->>API: 读取会话快照，按 cursor 订阅 SSE
    loop 运行中的输出
        S-->>R: 正文片段或工具事件
        R-->>API: live=1 推送 answer.preview，批量落盘后推送已提交事件
        API-->>UI: 实时预览并平滑合并已保存正文与工具状态
    end
    S->>S: SDK 保存回复与状态，执行必要的 after_saved / after_result
    R->>R: 确认落盘并复核权限，提交 completed 与来源清单
    API-->>UI: run.ended
    UI->>API: 读取终稿与最新快照
```

运行与订阅的定期复核、撤权后上下文重建及 SSE 帧序抵消等框架机制详见[Agent 服务与运行](current/agent-service.md#业务规则)。

PostgreSQL 数据库采用多 schema 分域维护，各自独立管理迁移头（配置步骤见[首次部署准备](first-deployment.md)）：

| schema | 保存内容 | 维护方 |
| --- | --- | --- |
| `agentscope` | Agent 配置、会话状态与消息正文 | AgentScope 官方修订 |
| `agent_app` | 会话与归属、运行与来源清单、事件日志、上下文片段、运行观测与步骤、工具确认与写操作、独立工具／确认审计、内置 MCP 防重放记录 | 模板 `framework/db/alembic/versions/` |
| `light_app`（仅轻量应用） | 成员、角色、登录和审计 | 模板受管轻量修订 |
| 业务自定义 schema（可选） | 业务表与业务写入记录（通过 `BusinessApp.database` 声明，同级维护 `structure.json`） | 派生应用 `business/db/versions/` |

## 开发业务 Agent

下表后端路径相对 [backend/app/business/](../backend/app/business/)，前端路径相对挂载目录 `frontend/src/modules/agent/`。

| 开发任务 | 修改位置 | 接入章节 |
| --- | --- | --- |
| 初始化项目并跑通默认助手 | 业务仓根目录、服务根目录 `.env.local` | [初始化并跑通默认助手](#初始化并跑通默认助手) |
| 接入已有登录、桥接或轻量应用 | `agent.py`、可新建 `access.py`、`.env.<环境>` | [接入已有登录和权限](#接入已有登录和权限) |
| 修改角色、欢迎语、推荐问题或提示词模板 | `prompts/manifest.yaml`、`BUSINESS.md`、`WORKFLOW.md`、`OUTPUT.md`、`agent.py` | [定义助手](#定义助手) |
| 注入本次业务要求与获准业务数据 | `agent.py` 或 `hooks.py` | [提供本次要求和业务数据](#提供本次要求和业务数据) |
| 调整模型生成参数与本地请求调试 | `agent.py`、`.env.<环境>` | [生成参数与本地调试](#生成参数与本地调试) |
| 配置模型思考策略与工具进度 | `agent.py`、`.env.<环境>`、本地工具 | [原生思考流与工具进度](#原生思考流与工具进度) |
| 按运行号排查耗时、Token 用量与预算限制 | `.env.<环境>`、`agent.py` 或 `hooks.py` | [排查耗时](#按运行号排查耗时和用量) · [用量预算](#设置单次运行的用量预算) |
| 接入 WeKnora 外部知识库与引用核验 | 私有 JSON、`agent.py`、`access.py` | [接入外部知识库](#接入外部知识库) |
| 注册用户隔离的长期记忆中间件 | `agent.py` | [注册长期记忆中间件](#注册长期记忆中间件) |
| 用原生中间件或 Agent 子类定制执行流程 | `agent.py`、可新建 `hooks.py` | [扩展原生执行过程](#扩展原生执行过程) |
| 注册本地函数、直连或 MCP 工具并控制权限／确认／审计／裁剪 | `agent.py`、可新建 `tools.py`、环境配置 | [接入工具](#接入工具) |
| 托管厂内系统外部资源、并发限流与受控直连 | `agent.py`、可新建 `integrations/` 与 `tools/` | [接入受控外部资源与系统集成](#接入受控外部资源与系统集成) |
| 将本应用工具按需共享给其他 Agent（内置 `/mcp`） | `agent.py`、工具模块、环境配置 | [按需对外共享工具（内置 MCP）](#按需对外共享工具内置-mcp) |
| 传递当前页面业务对象与配置历史回读权限 | 宿主页面、`agent.py` | [关联页面对象](#关联页面对象) |
| 配置结构化终稿、保存后回调与防重写入 | `agent.py` 或 `hooks.py` | [保存结果与重试](#保存结果与重试) |
| 新增业务 HTTP 接口与独立业务表 | `agent.py`、可新建 `routes.py`、`db/versions/` | [增加业务接口和表](#增加业务接口和表) |
| 接入宿主路由、代理、嵌入组件与自定义渲染器 | 宿主前端及模块 `renderers/` | [开发业务前端](#开发业务前端) |

### 初始化并跑通默认助手

在平台多模块工程中，可使用 `biz-init`、`biz-add`、`biz-upgrade`、`biz-update` 与 `biz-doctor` 统一管理；新增业务配置项时须在 `startup.json` 的 `business_inputs` 补充声明并更新 `.env.example`（密钥禁止给公开默认值）。

手工挂载时，在目标业务 Git 仓库根目录执行（假设相邻目录为目标标签的模板仓，`--from` 须与该标签下 `backend/template.json` 的 `repository` 一致；离线拉取可追加 `--fetch-from ../agent-service-template`）：

```sh
python ../agent-service-template/backend/scripts/template.py init sample-agent 1.0.0 \
  --from https://github.com/VictorW-peng/agent-service-template --tag v1.0.0 \
  --frontend-dir frontend/src/modules/agent
```

- **业务单仓**　后端默认挂载到 `agent/`。上例显式传 `--frontend-dir frontend/src/modules/agent` 才会同时挂载前端。省略时仅挂载后端，后续可在干净工作区用 `add-frontend` 按当前基线补挂。
- **独立后端仓**：在仅含 `.git` 的空仓中传 `--dir .` 并省略 `--frontend-dir`。
- **本地运行**　进入实际服务根目录（`agent/` 或 `.`），复制 `.env.example` 为 `.env.local`，按[本机启动](../README.md#本机启动)配置存储和模型。PowerShell 5.1 分行执行以下命令，安装成功后才继续。Linux 对应执行 `bash service.sh install` 和 `bash service.sh run`。随后用 [HTTP API](../README.md#http-api) 验证首问和同会话追问。

```powershell
.\service.ps1 install
.\service.ps1 run
```

### 接入已有登录和权限

模板随附两种开箱即用的互斥模式（均默认关闭），也可直接实现自定义认证策略：

| 场景 | 关键配置与说明 |
| --- | --- |
| 复用已有 Java／Python 应用登录（桥接） | 两端设 `AGENT_BRIDGE_ENABLED=true` 并共享独立 `AGENT_BRIDGE_TOKEN`。Agent 固定 `AGENT_API_PREFIX=/api`、`AGENT_AUTH_MODE=required`，使用 PostgreSQL。`AGENT_ID` 与业务端 `AGENT_BRIDGE_APP_ID` 对齐，`AGENT_BRIDGE_COOKIE_NAME` 使用业务 Cookie 名 `app_session_<id>_<env>`。`AGENT_BRIDGE_BASE_URL` 指向受信 HTTPS 源，仅非生产原生回环允许 HTTP，容器拒绝回环地址。代理清除外部传入的 `X-Agent-Service-Token`。 |
| 同端口轻量应用 | 设 `AGENT_LIGHT_ENABLED=true`、`AGENT_AUTH_MODE=required`、`AGENT_API_PREFIX=/api/agent` 与明确 `AGENT_ID`，按[轻量应用首次部署](../backend/app/business/light/README.md)配置 PostgreSQL、来源与 Cookie 并先完成迁移与首管初始化。可用 `python scripts/export_application.py --output openapi/application.json` 导出应用接口（芯境接口加 `--scope xinjing`）。 |

#### 自定义认证策略

`test` 与 `production` 强制 `AGENT_AUTH_MODE=required`，须在 `BusinessApp` 装配 `access=AccessPolicy(resolve=resolve, decide=decide)`（从 `app.extensions` 导入 `AccessPolicy`、`Login`、`Principal`、`AccessTarget`、`Permit`）：

1. **`async def resolve(request)`**：验证请求头或同源 Cookie，返回 `Login(principal=Principal(user_id=stable_id), session_ref=ref)`（`user_id` 为 1–255 字符的稳定员工编号；`session_ref` 用于后台复核当次登录，不可存凭据原文）。无有效身份或仅有应用凭据时返回 `None`（后端返 401）。
2. **`async def decide(login, target)`**：按当前权限判定 `target.app_id` 下目标——业务路由要求 `kind="app"`，助手及历史还要求 `kind="agent"`；允许返回 `Permit()`，拒绝返回 `None` 或抛 `PermissionError`（返 403），依赖异常抛错（返 503）。针对 `object`、`data`、`tool` 须明确提供非空 `scope_ref` 或 `public=True`（互斥），未识别目标一律拒绝，判定函数不做业务查询或写入。业务路由内用 `principal_for(request)` 获取当前只读身份。
3. **历史复用核验（`kind="reuse"`）**：恢复上下文时，框架按原 `origin_run_id`、`source`、`initiator` 和原 `scope_ref` 调用 `decide`。受限来源须完整覆盖原范围才返回 `Permit()`，公共来源须返回 `Permit(public=True)`；任一来源被拒时框架自动按已交付内容重建上下文。
4. **安全与超时**：通过 `AGENT_ACCESS_TIMEOUT_SECONDS`（默认 5 秒）与 `AGENT_ACCESS_RECHECK_SECONDS`（默认 15 秒）调整核验时限；Cookie 接入方自行负责来源校验与 CSRF 防护，绝不把凭据写入 URL、日志或模型输入。

### 定义助手

在 `app/business/prompts/` 中编辑 `BUSINESS.md`（业务定义与判断口径）、`WORKFLOW.md`（输入、工具条件与失败处理）和 `OUTPUT.md`（交付字段与示例）。[prompts/manifest.yaml](../backend/app/business/prompts/manifest.yaml) 按上述顺序声明三份文件，缺失或留空任一份都会导致整组校验失败。

改正文后，按[目录约定](../backend/app/business/prompts/README.md)同步清单中对应资源的 `digest`、`version` 和发布信息。启动和生产预检会检查路径、编码、摘要与渲染预算。每次运行开始时绑定不可变快照，下一次运行才会读取修改，候选无效时保留上一有效快照。

在 [agent.py](../backend/app/business/agent.py) 声明清单和展示信息，保留 `__init__.py` 对 `application` 的导出。

```python
from agentscope.app.storage import AgentData
from app.extensions import Branding, BusinessApp, BusinessPrompts

application = BusinessApp(
    agent=AgentData(name="assistant"),
    prompts=BusinessPrompts(bundle="manifest.yaml"),
    branding=Branding(welcome="有什么可以帮你？", suggestions=("帮我整理一份提纲",)),
)
```

`BusinessPrompts` 还可注册命名要求模板 `requirements` 和历史压缩提示词 `compression`。未声明 `prompts` 时，`AgentData(system_prompt=...)` 作为第 30 层业务提示词。`Branding` 字段可被环境变量 `AGENT_DISPLAY_NAME`、`AGENT_WELCOME`、`AGENT_SUGGESTIONS`（JSON 数组）覆盖，重启后在 `GET /api/app` 核对。

### 提供本次要求和业务数据

框架按 05 平台执行契约 → 10 助手通用基线 → 30 业务提示词 → 90 任务上下文组装基础正文。`TASK_CONTEXT.md` 只渲染平台提供的 `current_date` 和 `timezone`，可在清单中关闭。前三层不接受 `{{...}}` 占位符。

基础正文后依次追加本次业务要求、运行环境、知识检索与引用（启用时）和可用能力，形成[一条系统提示词](current/agent-service.md#模型参数与分层提示词)。自动模式按意图发现工具与 Skill，无需手写清单。`discover_capabilities` 与 `search_knowledge` 是框架保留名。

在 `bind(run)` 或异步钩子中通过 `run.update_prompt(requirements=..., data=...)` 注入动态指令与获准数据（配合 `run.render_prompt(name, **params)` 可渲染 `BusinessPrompts.requirements` 中的模板）：

```python
if run.context is not None:
    run.update_prompt(
        requirements="列出已核实的事实和待核实事项。",
        data={"sample_id": run.context.sample_id},
    )
```

- `requirements` 仅放业务指令，`data` 仅放可 JSON 序列化且允许模型读取的字段；框架会把 `data` 放入独立的临时用户消息，不污染系统提示词也不写入长期历史。
- 两项参数独立覆盖（传 `None` 或省略保持不变，传 `""` / `{}` 清空），自下一次推理起生效；不要再用 `on_system_prompt` 拼接业务数据。

### 生成参数与本地调试

在 `BusinessApp` 上声明默认参数与允许的端点扩展字段（标准字段为 `temperature`、`top_p`、`max_tokens`；复杂扩展字段须用严格 Pydantic 模型与 `list[T]`，禁用裸字典或保留字段）：

```python
from typing import Annotated
from pydantic import Field

application = BusinessApp(
    agent=AgentData(name="assistant"),
    prompts=BusinessPrompts(bundle="manifest.yaml"),
    branding=Branding(),
    generation_defaults={"temperature": 0.3},
    generation_extensions={"top_k": Annotated[int, Field(gt=0)]},
)
```

部署或切换模型端点时，可在 `.env.<环境>` 覆盖顶层字段（设 `null` 取消默认值）或切换长度字段名（默认 `max_completion_tokens`）：

```dotenv
MODEL_GENERATION_PARAMS='{"temperature":null,"max_tokens":512,"top_k":20}'
MODEL_MAX_TOKENS_FIELD=max_tokens
```

仅在 `local` 且 `AGENT_AUTH_MODE=development` 时可用 `run local --show-model-requests` 或 `restart local --show-model-requests`。终端和后台日志只显示运行代号、调用序号、阶段、消息数与工具数，不输出提示词、消息、参数、工具定义、响应或凭据。用非敏感的受控测试核对实际参数。调试后去掉开关并重启。

### 原生思考流与工具进度

由后端按 `OPENAI_BASE_URL` 和 `OPENAI_MODEL` 对应的实际路由选择协议。先核验主路由和所有回退目标的模板、推理字段与回答分离、工具续接和强度支持。网页不提供开关，也不读取旧偏好。

| `MODEL_THINKING_PARAM` | 发送行为 |
| --- | --- |
| 未配置 | 仅官方 DeepSeek 直连默认发送 `thinking.type=enabled`，其他路由不声明 |
| `none` | 不发开关，不开放正文。上游仍可能自行思考 |
| `chat_template_kwargs.enable_thinking` 或 `chat_template_kwargs.thinking` | 选择模板实际支持的一个布尔字段，默认 `true` |
| `thinking.type` | 默认发送 `{"thinking":{"type":"enabled"}}` |
| `fixed` | 仅用于已核实固定开启的模板，不发开关 |

本机直连可在 `backend/.env.local` 设置 `OPENAI_BASE_URL=https://api.deepseek.com/v1`、账号可用的模型别名和密钥。删除旧的 `MODEL_THINKING_PARAM=none` 或改为 `thinking.type` 后重启。只有 HTTPS 官方域名、默认端口和根路径或 `/v1` 才匹配官方协议。网关声明相同字段不会改变目的地址或启用官方历史配对。

仅在路由支持时配置 `MODEL_GENERATION_PARAMS={"reasoning_effort":"medium"}`。官方直连将 `medium` 映射到 `high`。顶层 `null` 可取消字段。端点拒参时核对路由，框架不会自动删参重试。

如需按运行选择策略，把以下同步函数传给 `BusinessApp(resolve_thinking=resolve_thinking, ...)`。只读取运行标识、重试来源、已授权上下文与输出类型，不从问题解析策略，也不执行工具或业务写入。

```python
from app.extensions import Thinking, ThinkingContext

def resolve_thinking(ctx: ThinkingContext) -> Thinking | None:
    return Thinking.on() if getattr(ctx.context, "phase", None) == "planning" else None
```

返回 `None` 继承部署。显式策略先清除继承的开关与强度。`auto()` 省略两项，`on()` / `off()` 只设开关，`low()` / `medium()` / `high()` / `max()` 开启并指定强度。未声明路由只可继承或省略，`fixed` 不能关闭，`max()` 仅限官方直连。不支持的策略在调用前失败。工具续接、确认与纠错共用策略，重试重新求值，历史摘要独立。

仅在指令可向会话本人公开时才声明 `BusinessPrompts(bundle="manifest.yaml", public_instructions=True)`。默认仅认可审核过的原版快照。公开工具须同时登记在 `local_tools` 与 `public_thinking_tools`，核对 `local_tool_versions`。登记不授予调用权限。私有注入、隐藏或截断结果、来源不明时只显示真实状态和可得耗时。

用非敏感数据验证首问、追问、重试和工具续接。核对[思考事件、分页和到期](current/agent-service.md#思考与模型配置)，`THINKING_RETENTION_DAYS` 为正整数，默认 30 天。无独立信号时不应出现思考步骤。

异步本地模型工具可从 `app.extensions` 导入 `report_tool_progress`，在读完一页后调用 `await report_tool_progress("page", page_number)`。也支持 `"items"` 和 `"batch"`，仅传可公开的非负整数。每次调用最多展示 64 条去重进度，带 `ToolResultRule` 的工具不通过此接口发布。

### 按运行号排查耗时和用量

使用受理返回的 `run_id` 在前台标准错误或后台日志中过滤单行 JSON：先看 `run.ended` 总耗时，再按 `model_call_id` 查 `first_response_ms`／`elapsed_ms`、按 `invocation_id` 查工具耗时（压缩耗时已包含其摘要模型调用，切勿重复累加）。

具备数据库权限时，先用 API 返回的运行号查 `t_run.run_no`，再用 `t_run.id = t_run_observation.run_id` 和 `t_run.id = log_run_step.run_id` 关联记录。查看 `usage_state`（`none` / `unknown` / `partial` / `complete`）与 `details_complete` 判断计量完整性。在 `log_run_step.resources` 的 JSON 中查 `skill_matches`、`skill_candidates`、`skill_pages`、`prompt_sources` 和 `prompt_revision`。删除会话会清理运行观测，独立审计 `log_tool_audit` 仍可按 `run_no` 排查。

用 `prompt_bundle` 核对快照版本、应用、环境和发布序号，`prompt_segments` 核对各段来源、版本和摘要，`prompt_tokens` 与 `prompt_budget` 核对基础正文用量和预警。

### 设置单次运行的用量预算

在同步 `bind(run)` 中返回 `RunHooks(token_limit=10000)` 即可限制本次运行的累计模型 Token（1 至 `9223372036854775807`，默认 `None` 不限）。若同时配置了环境变量 [`AGENT_RUN_TOKEN_LIMIT`](../README.md#单次运行的用量预算)，框架自动取两者较小值；不要直接采信用户输入或模型参数作为预算值。达标后的截断与交付规则见[运行观测与用量预算](current/agent-service.md#运行观测与用量预算)。

### 接入外部知识库

`AGENT_KNOWLEDGE_CONFIG` 留空或文件设为 `{"mode":"off"}` 时关闭外部检索。启用时在服务根目录创建私有 `knowledge.json`，设 `AGENT_KNOWLEDGE_CONFIG=knowledge.json`，单独注入 `WEKNORA_API_KEY`。容器只读挂载到 `/service/backend/knowledge.json`，不要打入镜像。

```json
{
  "base_url": "https://knowledge.example.test",
  "key_env": "WEKNORA_API_KEY",
  "timeout_seconds": 10,
  "mode": "auto",
  "match_count": 8,
  "vector_threshold": 0.5,
  "max_chunk_chars": 2000,
  "max_total_chars": 8000,
  "libraries": {"manuals": {"id": "equipment-manuals", "enabled": true}}
}
```

将地址和库 ID 替换为真实值。`libraries` 至少绑定一个逻辑名，库 ID 不重复。`mode` 可选 `auto`、`agentic` 或 `combined`。超时须为正数，两个字符上限须为正整数，匹配数为 1–200，向量阈值为 0–1。上线前核对连接、多库检索、文件范围、出处定位与原文撤权。

1. **配置访问控制**：在 `AccessPolicy` 中处理两类鉴权：
   - `decide(login, target)` 判定 `target.kind == "knowledge_manage"`，控制 `POST /api/knowledge/check`、`GET /api/knowledge/libraries` 与 `POST /api/knowledge/test`。
   - 实现异步 `knowledge_scope(login, target)`，按应用、用户、实际库 ID 与业务上下文返回 `WholeLibrary()`、`Documents(frozenset(...))` 或 `None`（开发与管理账号同样需要阅读授权）。
2. **声明检索计划与业务主动检索**：在 `BusinessApp.knowledge` 配置应用默认策略（模式可选 `off`、`auto`、`agentic`、`combined`），并在 `bind(run)` 中按任务进一步收窄：

```python
from app.extensions import KnowledgePlan, RunHooks

def bind(run):
    if run.output_type == "risk_report":
        return RunHooks(knowledge=KnowledgePlan(
            libraries=("safety", "manual"),
            required=("safety",),
            evidence="required",
            fields=("/risk_level", "/shutdown_advice"),
        ))
    return RunHooks()

async def lookup_alarm(run, alarm_code):
    return await run.search_knowledge(
        alarm_code,
        libraries=("manual",),
        for_model=lambda batch: [hit.number for hit in batch.items[:2]],
    )
```

- `for_model` 同步返回允许送入模型窗口的本批编号，省略时结果仅供业务代码使用；不要把检索原文手工拼进提示词或长期记忆。
- `required` 声明必查库，`evidence="required"` 与 `fields` 启用强制依据与结构化字段出处核验（交付细节见[外部知识检索与引用](current/agent-service.md#外部知识检索与引用)）。
- **接入原文跳转**：在 `BusinessApp` 注册异步 `open_original(login, source) -> str | None`，返回受信文档系统的 HTTP(S) 链接（禁止携带密钥、令牌或预签名授权；文档系统须在每次打开时按当前登录态重新鉴权）。客户端通过 `GET /api/runs/{rid}/citations/{number}/original` 逐次核权并获取跳转地址，框架不保证地址只能使用一次。

### 注册长期记忆中间件

在 `BusinessApp(memory=...)` 传入同步工厂，框架会在每次运行绑定时以可信的 `Owner` 创建隔离的 AgentScope 中间件，业务代码须按 `scope.app_id`、`scope.kind` 与 `scope.user_id` 隔离数据。开启知识检索的轮次中，记忆中间件的 `on_model_call` 会自动过滤临时检索片段和待核验正文；需要保存最终结论与引用时，应使用 `after_result` 而非从原始流事件写入记忆。

### 扩展原生执行过程

需要在推理前后插入定制逻辑时，在 `bind(run)` 中返回 AgentScope 原生中间件（每次重试都会调用一次同步 `bind(run)` 创建新实例；单次预查应放在 `on_reply` 委托前，不要在可能被估算上下文反复调用的 `on_system_prompt` 中查库）：

```python
from agentscope.middleware import MiddlewareBase
from app.extensions import Run, RunHooks

def bind(run: Run) -> RunHooks:
    class RetryReminder(MiddlewareBase):
        async def on_system_prompt(self, agent, current_prompt):
            if run.retry_of_run_id is None:
                return current_prompt
            return current_prompt + "\n请重新核实结论和依据。"

    return RunHooks(middlewares=(RetryReminder(),))
```

<details>
<summary>需要拦截流式执行时，继承原生 Agent 子类</summary>

在 `BusinessApp(..., agent_cls=Assistant)` 注册子类，覆写 `reply_stream`（仅覆写 `reply` 不会生效），退出时用 `aclosing` 关闭子流并保留异常与取消传播：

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

</details>

### 接入工具

#### 按本次访问授权

在异步钩子中通过 `run.principal` 获取当前认证用户，统一经由框架入口调用工具，避免绕过调度直接访问底层数据源：

| 调用入口 | `decide(login, target)` 收到的 `kind` 与 `source` |
| --- | --- |
| `await run.authorize_data(name, **args)` | `data`，`(name,)` |
| `await run.call_local(fn, **args)` | `tool`，`("local", fn.__module__, fn.__qualname__)` |
| `await run.call_direct(fn, **args)` | `tool`，`("direct", fn.__module__, fn.__qualname__)` |
| `await run.call_mcp(service, name, args)` | `tool`，静态为 `("static", service, "-", name)`，Nacos 为 `("nacos", service, version, name)` |
| 模型调用 `run_skill_script` | `tool`，`("skill", skill, script)`（`initiator="model"`） |

业务代码自行取数前，须紧邻查询调用 `run.authorize_data` 并仅用获准参数执行：

```python
permit = await run.authorize_data("remaining", sample_id=sample_id, fields=["count"])
value = await read_remaining(run.principal, sample_id=sample_id, fields=["count"])
run.update_prompt(data={"remaining": value})
```

受限的远程直连与 MCP 调用须在 `Permit(scope_ref=ref, delegation=grant)` 中签发短期委托；本地／直连函数在执行期内可通过 `current_tool_principal()` 和 `current_delegation()` 读取（严禁写入 URL、日志、提示词或返回值）。业务预查默认隐藏，需要展示给用户时传入 `summarize=...` 返回公开摘要。

#### 核对工具调用和业务回执

通过 `run.call_local`、`run.call_direct`、`run.call_mcp` 发起的调用以及模型调用均自动写入独立审计表 `log_tool_audit`（删除会话后仍保留）。本地和直连函数在执行期内可通过 `current_tool_call()` 读取只读 `run_id` 与 `invocation_id` 用于下游对账；也可在 `BusinessApp(local_tool_versions={query_sample: "2.1"})` 声明工具版本。

如需在审计记录补充业务单号等短标识，在 `RunHooks` 中提供同步 `audit_fields` 回调（仅做字段提取，不发起外部 IO，勿保存原始参数或敏感信息）：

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

#### 确认业务操作

所有工具必须声明读写属性：普通查询用 `ReadOnly()`（高成本查询可用 `ReadOnly(confirmation="confirm", describe=...)`），应用可通过 `require_confirmation=(RequireConfirmation(fn, describe),)` 收紧策略。写入操作必须使用 `WriteOperation`（默认逐项确认，仅明确低风险写入允许 `confirmation="direct", low_risk=True`）：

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

- **幂等键与回执适配器**：每次写调用只处理一笔业务写入，`OperationKey` 须使用稳定的动作域与对象引用。涉及远端写入时显式提供 `receipt` 适配器：同步 `classify(ctx, result)` 返回 `WriteEvidence(state, source, executed_at=..., result_summary=...)`（`state` 取 `completed` / `rejected` / `not_sent` / `unknown`），异步 `lookup(subject, operation_id)` 按当前主体查询源端回执，必要时提供 `recheck(ctx, preview)` 在同意后派发前复核业务条件。
- **直连 HTTP 与脚本写规范**：直连 HTTP 预查传 `extensions=read_request_extensions()`，写请求传 `extensions=write_request_extensions()`（每次调用仅允许一次写请求并禁自动重试）；Skill 脚本从环境变量 `AGENT_OPERATION_ID` 读取操作号；运行内只读短事务用 `async with run.transaction(readonly=True)`，切勿在事务中等待确认。
- **拒绝与异常处理**：可选步骤捕获 `OperationNotExecuted` 按 `kind` 说明原因并继续查询，必要步骤应向上传播失败；确认与跨重试恢复细节见[工具操作确认与写入恢复](current/agent-service.md#工具操作确认与写入恢复)。

#### 声明本地和远程工具

未声明策略的工具不会对模型开放，也无法被业务代码调用。静态 MCP、Nacos 和 Skill 配置通过别名引用业务注册的策略（默认助手已注册只读别名 `query`；自定义应用通过 `BusinessApp(tool_adapters=(adapters,))` 注册）：

```python
from app.extensions import ReadOnly, ToolAdapterSet

adapters = ToolAdapterSet(operations={"query": ReadOnly()})
```

**1. 本地函数**：使用 `@tool_policy(ReadOnly())`（或批量 `read_only_tools(fn1, fn2)`）声明后注册到 `BusinessApp(local_tools=(...))`：

```python
from app.extensions import ReadOnly, tool_policy

@tool_policy(ReadOnly())
def count_characters(text: str) -> str:
    """统计文本字符数，包含空格和标点。"""
    return str(len(text))
```

**2. HTTP／SDK 直连**：参考 [examples/direct-tools/tools.py](../examples/direct-tools/tools.py) 编写带 `@direct_tool(...)` 的函数（推荐优先使用下文受控 `HttpClient` 的 `@direct_tool(resource="...")`）。从相同模板标签取得示例，按[初始化说明](#初始化并跑通默认助手)登记 `SAMPLES_BASE_URL` 等业务输入。业务钩子通过 `run.call_direct` 获取完整结果，需要公开时传 `summarize`：

```python
from app.extensions import BusinessFailure, DirectCallError
from .tools import public_status, query_sample


class SampleUnavailable(BusinessFailure):
    code = "sample_unavailable"
    public_message = "无法核实样品状态。"


async def require_sample(run):
    try:
        return await run.call_direct(query_sample, sample_id="S001", summarize=public_status)
    except DirectCallError as error:
        raise SampleUnavailable() from error
```

要开放直连函数给模型调用，须加入 `BusinessApp(local_tools=(...,))` 并声明 `public_result` 或 `ToolResultRule`（否则拒绝启动）。

**3. 远程 MCP 工具**　按[固定地址](../README.md#按固定地址接入-mcp)或 [Nacos 配置](../README.md#为业务-agent-准备-nacos-mcp-配置)接入，用 `await run.call_mcp(service, name, arguments)` 调用。写工具必须声明写契约，接收方须支持操作号去重和按归属隔离的回执查询。

仅需确认的写操作还要求签发和核验本人批准凭证。调用端使用 `MCP_DELEGATION_SECRET` 或自定义 `confirmation_signer`。内置接收端即便自定义了委托验签器，暴露此类写工具时仍需配置至少 32 字符的共享密钥。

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

若远端 MCP 工具将结果元数据字段命名为非默认键（默认 `result_meta`），可在 `BusinessApp(mcp_result_meta_aliases={("equipment", "status"): "metadata"})` 声明别名，确保审计准确记录源端 `request_id`。完整双实例自环参考见 [test_mcp_service_loopback.py](../backend/tests/framework/test_mcp_service_loopback.py)。

#### 接入受控外部资源与系统集成

对接 MES、FDC、WMS 等厂内源系统时，推荐在 `app/business/integrations/` 封装防腐层，统一从 `app.extensions` 导入集成运行时能力（四数据源完整参考见 [examples/equipment-integration/](../examples/equipment-integration/README.md)）：

1. **托管外部资源**　在 `BusinessApp(..., resources=register_resources)` 注册 `ManagedClient` 或内置 `HttpClient`。必要资源启动失败阻断应用，可选资源失败记为 `error`。`/api/health` 按生命周期状态判断就绪，必要资源未就绪时返回 503，不主动探测各上游。
2. **跨层共享资源**：工具函数内用 `current_resource(name)`，业务路由内用 `resource_for(request, name)`，运行钩子内用 `run.resource(name)`。
3. **受控 HTTP 与阻塞隔离**　用 `registry.execution.with_overrides(...)` 按系统配置策略。并发数与执行时限有上限，队列容量和排队超时只要求非负。HTTP 接口可用 `@direct_tool(resource="mes.http", ...)` 绑定受控 `HttpClient`，固定 Origin、限制解压字节数，在排队结束后发包前复核权限。受信下游可开 `propagate_correlation=True` 透传关联头。异步与阻塞 SDK 分别通过 `CallRunner.run_async` 和 `run_blocking` 执行。
4. **受控查询与结果**　列表查询用 `QueryLimits` 校验分页与游标。活动工具调用内用 `build_result_meta` 生成 `ResultMeta`，列表使用 `ListResult[T]`。失败抛 `DependencyError` 或 `BusinessError` 完成审计映射与脱敏，见[系统集成与受控外部资源](current/agent-service.md#系统集成与受控外部资源)。

#### 按需对外共享工具（内置 MCP）

单应用直连厂内系统无需启用 MCP；仅需将本应用领域工具共享给其他异构 Agent 或开发工具时，按以下四步开启内置 `/mcp`（详见[内置 MCP Service 暴露端](current/agent-service.md#内置-mcp-service-暴露端)与 [equipment-integration 示例](../examples/equipment-integration/README.md)）：

1. **勾选暴露清单**：在 `BusinessApp(exposed_mcp_tools=(...))` 中传入已声明策略的函数或 `ExposedMCPTool(...)`。工具须返回严格模型（`extra="forbid"`、禁裸 `dict`/`Any`、顶层必含 `ResultMeta`）；旧式 `@direct_tool(http=factory)` 须先迁至 `@direct_tool(resource=...)`。
2. **授权与写回执**：用户委托默认复用 `BusinessApp.access.decide`（工具级 `authorize` 优先，服务账号仅在显式批准 `public_only=True` 时允许只读且一律禁写）。暴露任意 `WriteOperation` 工具时，启动前必须配置 `BusinessApp.mcp_receipt_provider`，框架自动在 `/mcp` 注册只读 `get_operation_receipt(operation_id)`。
3. **配置与契约守卫**　在私有环境文件设置 `AGENT_MCP_SERVICE_ENABLED=true`，配置 `AGENT_MCP_BEARER_TOKEN`（仅 local 回环监听可省略，至少 16 个可打印且无空白的 ASCII 字符）、`AGENT_MCP_DELEGATION_SECRET`（去除首尾空白后至少 32 字符，留空回退 `MCP_DELEGATION_SECRET`）、`AGENT_MCP_ALLOWED_HOSTS`、`AGENT_MCP_ALLOWED_ISSUERS` 和可选版本标识（见 [`.env.example`](../backend/.env.example)）。首次在服务根执行 `python scripts/mcp_contract_snapshot.py --snapshot mcp-contract.json --write`，人工审阅后定版。后续发布前去掉 `--write` 只读比较。
4. **按需接入 Nacos**：初期可由消费方通过 `static-mcp.json` 直连 `/mcp`；多应用动态发现时再开启 `AGENT_MCP_NACOS_ENABLED=true` 并配置 `AGENT_MCP_CONTRACT_VERSION`、`AGENT_MCP_NACOS_PUBLIC_HOST` 与 `NACOS_BASE_URL`。反向代理严禁向终端用户浏览器暴露 `/mcp`。

#### 分别设置模型和公开工具结果

需要分别裁剪送给模型的内容与展示给用户的公开结果时，在 `@tool_policy(..., result=...)`、`@direct_tool(..., result=...)`、MCP/Skill 策略别名或 `BusinessApp(tool_results={...})` 中声明 `ToolResultRule`：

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

- `model(run, value)` 必填，须同步且不做外部 IO；`public` 可传独立同步函数、`"same"`（复用模型侧首转值再单独限长）或省略（隐藏公开结果）。返回值须为非空文本或合法 JSON 对象／数组（允许 `[]`、`{}`）；MCP 规则函数接收 `CallToolResult`（含 `content` 与 `structured_content`）。
- 两侧转换与长度截断互相隔离：一侧失败不暴露原值也不影响另一侧；公开侧最终通过 `output_status` 标明展示状态：

| `output_status` | 公开 `output` | 含义 |
| --- | --- | --- |
| `available` | 筛选后的结果（含 `[]` 或空对象） | 可展示，空集合明确表示零条 |
| `hidden` | `null` | 按规则隐藏，仅保留调用信息 |
| `truncated` | 截断后的非空文本 | 文本超限已截断 |
| `too_large` | `null` | 结构化结果超限无法完整展示 |
| `conversion_failed` | `null` | 公开侧转换失败 |

### 关联页面对象

1. 在 `BusinessApp` 配置 `context=ContextPolicy(schema=Reference, authorize=authorize)`：`Reference` 为严格 Pydantic 模型（`strict=True`、`frozen=True`、`extra="forbid"`），仅包含可原样 JSON 往返的必要对象标识。
2. 实现异步 `authorize(request, context)`（省略对象时收到 `None`）；若同时配置 `AccessPolicy`，提供对象时还会调用 `decide(..., kind="object")`。拒绝返回 403 `object_denied`。
3. 前端通过 `useChatBinding({ key: reference, context: { reference }, contextLabel: ... })` 绑定，后端在 `bind(run)` 读取 `run.context`。变更字段结构时须同步迁移历史引用，否则历史重试会因无法还原返回 409。

#### 复核历史来源和回读权限

启用历史卸载内容的 `read_context` 回读时，让 `ContextPolicy.authorize` 返回一个异步复核函数，每次回读均按当前主体重新查询实时权限（绝不凭引用放行）：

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

`may_read` 须核对会话、`origin_run_id`、`source`、`scope`、`context` 及分页参数（`ref=None` 查来源、`start=None` 查目录、具体分页查 `start` 与 `count`），仅明确返回 `True` 时放行；返回 `None` 作为 `authorize` 结果将关闭受保护的卸载回读。

### 保存结果与重试

- **保存后处理**：在 `bind(run)` 中通过 `RunHooks(after_saved=...)`（仅纯文本兼容）或 `RunHooks(after_result=...)`（推荐，同时支持纯文本与结构化终稿）执行归档。回调在 SDK 保存与正文落盘确认后触发且计入整轮时限；必需步骤失败时抛 `BusinessFailure` 子类（自定义 `code` 与 `public_message`），使运行判为失败且不推进追问起点。
- **防重复写入**：`POST /api/runs/{run_id}/retry` 沿用原问题、原起点、原对象与原输出类型并从零计量预算；写工具按 `OperationKey` 识别同一笔业务操作，向源端传递跨重试复用的 `operation_id` 去重。停止或响应丢失后先核查源端回执。

#### 结构化终稿

通过 `BusinessApp(output_types=(OutputType(name=..., description=..., schema=...),))` 注册可选结构化输出类型：

- **严格 Schema 要求**：根模型、所有嵌套模型、联合／递归类型与嵌套 `TypedDict` 均须设 `ConfigDict(strict=True, extra="forbid")`（不可用 `Field(strict=False)` 放宽），使用 `default_factory` 的字段必须开启 `validate_default=True`，根字段禁用保留名 `_agent_state` 与 `self`。
- **交付口径**：交付对象取自 `model_dump(mode="json")`；希望输入与输出字段名完全一致时，请直接使用普通同名字段（避免 `alias` 或 `exclude=True`）。
- **调用与留存**：调用方在 `POST /api/runs` 传 `output_type`，业务可在 `bind(run)` 读取 `run.output_type`。如需在长对话卸载后精确保留关键列表标识，可在 `OutputType` 上配置 `retain=(Keep(scope="session", each="/rows", fields=("/id",)),)`（对象专属字段用 `scope="object"`）。完整运行规则见[结构化终稿与工具结果状态](current/agent-service.md#结构化终稿与工具结果状态)。

#### 统一结果回调与 RunResult

`RunHooks(after_result=archive)` 必须是接收单个只读 `RunResult`（含 `output_type`、`answer`、`structured_output` 与 `citations`）的 `async def` 函数，每次读取 `structured_output` 都会获得独立字典副本：

| `RunHooks` 绑定 | 纯文本运行 | 结构化运行 |
| --- | --- | --- |
| 无回调 | 允许 | 允许 |
| 仅 `after_saved` | 允许（收到正文字符串） | 不兼容，运行失败 |
| 仅 `after_result` | 允许（`structured_output` 为 `None`） | 允许 |
| 同时绑定两者 | 冲突，运行失败 | 冲突，运行失败 |

从 `after_saved` 迁移时，将签名改为 `async def archive(result: RunResult)`、正文改读 `result.answer`，并移除 `after_saved` 避免冲突；业务归档仍须用 `original_run_id` 保持幂等。

### 增加业务接口和表

- **自定义业务路由**：定义 FastAPI `APIRouter`（写相对路径如 `/status`）并注册到 `BusinessApp.router`，对外路径为 `{AGENT_API_PREFIX}/business/status`。模板自动核验应用准入，路由内通过 `principal_for(request)` 获取用户身份并校验业务权限。
- **自定义业务表**：通过 `BusinessApp.database` 注册 `BusinessSchema(name, metadata, versions, grants)`，在 `app/business/db/versions/` 维护独立单头迁移，并在同级提供 `structure.json`（格式参考[框架结构清单](../backend/app/framework/db/protocol_v2/structure.json)）。运行钩子内使用 `async with run.transaction() as conn`，业务路由内使用 `async with business_transaction(request) as conn`，短事务应在调用外部模型或工具前结束。

## 开发业务前端

### 宿主前端的四处接入点

以挂载到 `src/modules/agent/` 的 React 模块为例（使用平台初始化器时保留生成的 `AgentProvider.tsx` 与 `identity.ts`）：

1. **依赖**：复用宿主 React／React DOM，对话模块自带样式与交互原语（无需 Ant Design 或额外 CSS 插件），对照 [test-host/package.json](../test-host/package.json) 补齐 `clsx`、`lucide-react`、`mdast-util-*`、`micromark-extension-*`、`prismjs` 及按需异步加载的 `katex`、`mermaid`（TypeScript 项目加 `@types/katex`、`@types/prismjs`）。
2. **路由与守卫**：独立完整页同时注册 `/chat` 与 `/chat/*`（均挂登录守卫与 `business:agent:use` 权限），并确保服务端支持深链接直接刷新。
3. **代理**：在 Vite 与生产网关中将 `/api/agent/` 匹配规则置于通用 `/api/` 之前。
4. **Provider 与身份重置**：在公共父节点挂载 `ChatProvider` 并接入 `onIdentityInvalidated`：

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

`ChatProvider` 还可选传 `theme`（`"light" | "dark" | "auto" | "inherit"`；独立页默认三态切换，嵌入式默认 `"inherit"` 跟随宿主主题）和 `debug`（面向普通用户的生产环境保持关闭）。

### 代理与鉴权

桥接时，在宿主 Vite 的 `server.proxy` 中将 `/api/agent/` 规则放在通用 `/api/` 之前（根站点 `paths.apiBaseUrl` 为 `/api`）。以下规则将助手请求重写至后端 `/api/`。

```ts
[paths.apiBaseUrl + "/agent/"]: {
  target: "http://127.0.0.1:15002",
  rewrite: (path: string) => "/api/" + path.slice((paths.apiBaseUrl + "/agent/").length),
},
```

- **轻量应用**　后端固定 `/api/agent`，原样转发 `/api/agent/` 与应用 `/api/`，后者包括 `/api/auth/*`、`/api/admin/*` 及轻量业务路由。允许匿名 `POST /api/auth/login`。
- **自定义模式**　按 `AGENT_API_PREFIX` 配置重写或透传。各模式都须保留查询参数、鉴权头或 Cookie、`X-Chat-Viewer` 与 `Last-Event-ID`，并按[流式输出部署与回退](../README.md#流式输出部署与回退)关闭 SSE 缓冲和缓存。
- **Cookie vs Bearer**：同源 Cookie 模式如上例附带 `X-App-Client: browser`；纯 Bearer 宿主应设 `credentials="omit"` 并在 `getAuthHeaders` 中动态返回 `Authorization`。
- **隔离内部 `/mcp`**　浏览器代理仅开放所需助手与应用路由，禁止转发服务间端点 `/mcp`。

### 登录、退出与切换账号

从核心层直接导入 `import { resetChatIdentity } from "../../modules/agent/core"`（保持页面组件按需加载）。宿主退出或切换账号时，**先同步调用 `resetChatIdentity()`，再变更登录态**，同时清除宿主保存的会话选择并广播通知其他标签页。收到 401 或 409 `viewer_changed` 时，`onIdentityInvalidated` 会通知宿主复核；完整交互状态见[身份变化与权限提示](current/web-chat.md#身份变化与权限提示)。

### 嵌入悬浮窗、侧栏与内嵌面板

在 `ChatProvider` 覆盖的业务页面中按形态选择组件；推荐优先使用自带右下角圆形 AI 悬浮触发球的 `ChatWidget`（支持右下悬浮窗与右侧边栏一键互切，收起时后台流式回答与待确认倒计时持续保活）：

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

- **受控右侧栏 `ChatDrawer`**：宿主已有顶栏开关按钮时，使用 `<ChatDrawer binding={binding} open={open} onClose={() => setOpen(false)} />`（支持左边缘拖拽调宽）。
- **常驻内嵌面板 `ChatPanel`**：固定嵌在页面分栏容器内时，使用 `<div style={{ height: 560 }}><ChatPanel binding={binding} /></div>`。

### 选择会话与绑定参数

- `key`：决定页面内复用哪段会话（固定键共用会话，按对象 ID 分配键独立续问）。
- `sessionId`：跨整页刷新恢复会话时，由宿主持久化 `binding.sid` 并在重新挂载时传回。
- `context` 与 `contextLabel`：传递[已声明的页面对象引用](#关联页面对象)，`contextLabel` 在输入框工具栏呈现「携带对象」单次开关；历史重试始终沿用原运行保存的对象。
- `outputType`：预设已注册的[结构化输出类型](#结构化终稿)（传 `""` 预设普通文本），用户发送前仍可临时改选。

### 定制工具结果与结构化终稿展示

在升级受保护的 `renderers/` 目录编写自定义渲染器并注册到 `renderers/index.ts`：

```tsx
import type { OutputRenderer, ToolRenderer } from "../core";

export const renderCount: ToolRenderer = ({ source, name, status, output }) => {
  if (source !== "local" || name !== "count_characters" || status !== "success") return null;
  if (typeof output !== "string" || !/^\d+$/.test(output)) return null;
  return <strong>共 {output} 个字符</strong>;
};

export const renderRiskCard: OutputRenderer = ({ output_type, output }) => {
  if (output_type !== "risk_analysis") return null;
  return <div><strong>风险等级：{String(output.risk_level ?? "-")}</strong></div>;
};
```

`ToolRenderer` 仅在 `output_status` 为 `"available"` 或 `"truncated"` 时收到深拷贝隔离副本；`OutputRenderer` 可结合 `citations` 与 `openOriginal(n)` 联动原文跳转。两者均按注册顺序匹配，返回 `null` 交给下一项，未匹配或抛错时由内置 `ErrorBoundary` 自动回退默认视图。

## 验证、交付与升级

业务仓按改动选择下表验证范围；模板维护者的分级与合入前全量测试规则见[验证范围](contributing.md#验证范围)：

| 改动范围 | 运行位置与命令 | 验收重点 |
| --- | --- | --- |
| 业务 Agent | 服务根 `agent/` 或 `.` 执行 `uv run --locked pytest -q tests/business` | 新增 `test_*.py` 会自动纳入全量测试 |
| 工具与运行规则 | 服务根[选择关联模块](../README.md#日常验证)，如 `uv run --locked pytest -q tests/framework/test_tool_boundary.py` | 核对导入边界、授权、结果裁剪、停止与重试 |
| 中断恢复专项 | 服务根执行 `uv run --locked python tests/check_restart.py` | 使用 PostgreSQL 时指定专用测试库 |
| 宿主前端接入 | 按宿主已有脚本执行类型检查和构建 | 核对代理、鉴权、SSE、换人清空。首屏预算单独核算，总体积另计 `katex`、`mermaid` 等异步块 |
| 模板前端回归 | 在 `test-host/` 逐行执行 `npm ci`、`npm run build`、`npm run test:contract`、`npm run test:e2e`，上一步成功再继续 | `build` 已含 `tsc`，另核对导入边界、契约与浏览器交互 |

**真实数据库迁移专项**　`python -m app.migrate` 转发至 `db-migrate`，会修改已核准的真实数据库。先按[首次部署准备](first-deployment.md)核准环境与目标、停写并完成备份和恢复演练，再在实际服务根执行 `uv run --locked python -m app.migrate`。

- **发布交付**：完成直连 API 与宿主同源代理联调后，按[发布指南](releases/README.md#发布应用)构建源码包或单服务镜像，并在目标环境逐项通过[首次部署核验](first-deployment.md#启动与核对)。
- **模板升级**：在干净专用分支（避开 `main`、`stable`）执行 `python agent/scripts/template.py upgrade <目标标签>`，自行比较受保护目录样板差异并逐版审阅发布说明，解决冲突并验证业务功能后，提交前执行 `python agent/scripts/template.py finish` 更新基线（详见[升级已挂载的子树](releases/README.md#升级已挂载的子树)）。
