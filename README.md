# agent-service-template

业务项目从模板正式版标签[挂载 Agent 服务](docs/business-agent.md#初始化并跑通默认助手)。单仓默认用 `agent/`，独立空仓可用 `.`。只调用 HTTP API 时只需后端。需要网页时，将[对话模块接入宿主前端](docs/business-agent.md#开发业务前端)，与业务页面共用路由、登录和主题。

| 模板目录 | 用途 | 业务交付 |
| --- | --- | --- |
| [backend/](backend/AGENTS.md) | 自包含的 Python 服务、配置与生命周期脚本 | 可构建标准源码部署包或单后端容器镜像 |
| [frontend-module/](frontend-module/index.ts) | 独立完整对话页、右下角悬浮窗（含圆形 AI 悬浮球）、右侧栏和内嵌面板的白盒源码 | 按需挂载到宿主源码目录，随宿主构建、发布 |
| [test-host/](test-host/src/main.tsx) | 模板开发联调、契约与浏览器回归 | 仅留在模板仓，和根目录的文档、示例、工单一样不随挂载交付 |

已有 `v0.1.x` 整仓项目按 [v0.2.0 发布说明](docs/releases/notes/v0.2.0.md)手工迁移。后续基线升级与服务发版见[发布指南](docs/releases/README.md)。

模板维护者可查[文档索引](docs/README.md)、[已有功能清单](docs/feature-catalog.md)、[现行规格与 ADR](docs/current/README.md)、[SDD 开发流程](docs/sdd-workflow.md)和[模板协作说明](docs/contributing.md)。

本地 Skill 包和 `enabled.json` 放在仓库外。需要启用时，在 `backend/.env.local` 中将 `AGENT_SKILLS_DIR` 设为该目录的绝对路径，留空时不启用。离线部署参见[制作 Skill 离线包](docs/package-skill.md)、[首次挂载](docs/package-skill.md#首次挂载)和[更新与整包回退](docs/package-skill.md#更新与整包回退)。

## 本机启动

后端需要 Python 3.13 和 uv。运行测试宿主另需 Node.js 24 和 npm 11。下文以模板仓 `backend/` 为服务根目录，业务项目替换为实际挂载目录。

直接检出模板仓库即可联调，无需安装业务初始化技能。**前后端一起启动**时在仓库根目录执行 `dev` 命令，**只启动后端**时进入 `backend/` 执行 `service` 命令。Windows 的 `python`、Linux 的 `python3.13`（找不到时使用 `python3`）须为 Python 3.13。

| 目标 | Windows PowerShell | Linux |
| --- | --- | --- |
| 模板仓一键联调（补齐默认本机配置、按锁安装并后台启动后端与测试宿主） | `.\dev.ps1 start` | `bash dev.sh start` |
| 模板仓更新本地配置与依赖（不启动服务） | `.\dev.ps1 update` | `bash dev.sh update` |
| 查看模板仓联调状态 / 重启 / 停止 | `.\dev.ps1 status` / `restart` / `stop` | `bash dev.sh status` / `restart` / `stop` |
| 仅在 `backend/` 准备 IDE 配置和依赖，不连接数据库、不启动服务 | `.\service.ps1 setup local` / `update local` | `bash service.sh setup local` / `update local` |
| 仅在 `backend/` 首次配置并前台运行 | `.\service.ps1 run local` | `bash service.sh run local` |
| 仅在 `backend/` 首次配置并后台启动 | `.\service.ps1 start local` | `bash service.sh start local` |

独立联调默认使用 PostgreSQL，可在现有实例上为本项目新建专用空库。在 `backend/.env.local` 配置连接信息。首次核准时核对配置的连接入口和实际库名，云主机端口映射可能让服务端报告的地址和端口与入口不同。旧版未登记的业务库不会自动接管。

启动后在默认地址 `http://127.0.0.1:15001/` 打开测试宿主。后端健康地址为 `http://127.0.0.1:15002/api/health`。配置模型后，发送一条消息并确认收到回复即可验证基本对话。Windows 在仓库根目录执行 `.\backend\service.ps1 logs` 可查看最近 100 行后端日志并持续跟随，按 Ctrl+C 退出日志查看，后台服务继续运行。

仅模板仓根目录提供 `dev.ps1` 和 `dev.sh`（不随业务挂载交付），仅限本机 `local` 回环联调，拒绝 `APP_ENV_FILE` 及非 `local` 环境。`dev start` 依次委托 `backend/service.* start local` 与托管的 `test-host`（首次或锁文件变更时按 `package-lock.json` 执行 `npm ci`），重复执行会复用已就绪的受管实例，配置端口或代理前缀变更后用 `dev restart` 生效。`dev stop` 核验进程归属后安全停止受管实例，不触碰其他服务。`dev update` 映射为 `backend/service.* update local` 并按锁补齐 `test-host` 依赖与默认端口配置，绝不启动服务。后端私钥和模型凭据留在 `backend/.env.local`，不会复制或传递给前端 `npm`/`vite` 进程。

`setup`、`update` 可省略 `local`。按提示补齐本地缺项，独立模板 `local` 默认 PostgreSQL 需要应用登录和密码；仅在本机单进程调试且显式配置 `DATABASE_TYPE=sqlite` 时无需外部数据库。向导按 `startup.json` 生成私有的 `.env.local`、`.env.test`、`.env.production`，保留手工配置，不把进程值写回文件。测试和生产配置须另行核对。重复执行前请确认私有文件已被 Git 忽略且未纳入索引。不要传入 `APP_ENV_FILE`、首管文件或迁移凭据。

独立检出中缺少任一环境文件或存在 `.startup/setup-local.pending` 时，`run local` 和 `start local`（含仓根 `dev start` 委托后端时）在启动前自动接入向导，按需执行 `prepare local`。准备失败时先核对提示，再重复原命令。数据库目标批准和首管仍通过受控入口完成。三套文件齐全且无待办时沿用原启动流程，直接进入 `backend/` 执行 `service.ps1 start local` 或 `bash service.sh start local` 仍完全允许。需要单独准备数据库时见[启动开发服务](#启动开发服务)。

自动接入要求服务脚本旁有 `scripts/setup_local.py`，服务目录或其父目录有 `.git`，且服务目录向上三层（含自身）均无 `project-manifest.json`。已装配项目使用项目根入口。外部配置文件模式、test、production、`restart` 和离线检查不自动初始化。旧版用户先按[迁移说明](docs/releases/README.md#迁移旧配置)处理。

仅在本机单进程调试默认助手且不想配置外部数据库时，可预先在 `backend/.env.local` 中显式设置 `DATABASE_TYPE=sqlite`，保留 `AGENT_AUTH_MODE=development`。需要对话时再按 [.env.example](backend/.env.example) 填写模型配置。已有键直接编辑，每个键只写一次。

```dotenv
OPENAI_BASE_URL=http://127.0.0.1:8001/v1
OPENAI_MODEL=your-model-name
OPENAI_API_KEY=your-api-key
DATABASE_TYPE=sqlite
```

地址填写端点提供的 API 基础路径。模型服务需支持 Chat Completions 流式响应及工具调用。模型配置缺失时仍可读取已保存的会话，发起运行返回 503。

用命令参数或进程 `APP_ENV` 选择 local（默认）、test 或 production，两者须一致。开发和测试默认只读当前服务的 `.env.local` 或 `.env.test`。生产默认只用进程及声明默认值。指定进程变量 `APP_ENV_FILE` 时只读该文件，不可读就停止。两个选择器不得写入文件。进程同名值优先，显式空值按声明校验，避免误用默认值。三套私有文件、`.startup/`、首管输入与证书均不提交或打包。详见[三环境配置](docs/releases/README.md#三环境配置)。

`development` 只供 `local` 单人调试，所有请求共用固定身份。`test` 和 `production` 仅允许 `AGENT_AUTH_MODE=required`（代码默认值），业务应用须[接入已有登录和权限](docs/business-agent.md#接入已有登录和权限)。沿用 `development` 或缺少正式认证策略都会导致启动失败。切换存储不会切换认证方式。

日常启停和独立的安装、检查、准备命令见[启动开发服务](#启动开发服务)。

### 模型窗口

部署时按端点实际容量配置服务环境变量，修改后重启后端。以下三项未指定时使用默认值。

| 变量 | 配置规则 |
| --- | --- |
| `MODEL_CONTEXT_WINDOW` | 窗口 token 数，正整数，默认 1,000,000 |
| `MODEL_OUTPUT_RESERVE` | 输出预留，正整数，至少覆盖生效的最大生成长度且小于窗口。默认取窗口的八分之一向下取整，限制在 1 到 8192 之间，再与最大生成长度取较大值 |
| `MODEL_COMPRESSION_TRIGGER_RATIO` | 默认沿用 Agent 配置（通常为 0.8）。须大于近期保留比例和上下文提示缓冲比例，最高 0.9 |

例如窗口 32,000、输出预留 4,000、比例 0.8 时，输入预算为 28,000，预计达到 22,400 token 开始整理历史。业务请求和摘要均预留输出空间，预留值不会作为生成参数发往端点。估算值与实际用量可能有差异。

### 单次运行的用量预算

`AGENT_RUN_TOKEN_LIMIT` 限制每次运行继续调用模型和执行模型新提出的业务操作。留空或未设置时只统计。设置时填 1 至 9223372036854775807 的十进制整数，单位为 Token。修改后重启生效，非法值会在停旧进程前被拒绝。业务可通过 [RunHooks.token_limit](docs/business-agent.md#设置单次运行的用量预算) 单独设限或收紧该值。

只累计模型实际报告的输入与输出，包括摘要和终稿纠错。缺报部分不扣减，窗口估算和输出预留也不扣减。最后一次请求可自然结束，实际用量可能超过上限。完整回答或合法终稿仍可按原流程交付。需要继续推理或执行新业务操作时，运行失败并保留已有正文和工具记录。重试单独计量。

### 选择存储

本机调试和调试容器按环境变量选择存储。生产环境必须配置 PostgreSQL。两种存储的历史各自保留，切换时不会搬迁数据。切回原配置时保持应用身份和工作区不变。

- **SQLite** 仅限本机单进程独立开发，显式选择 `DATABASE_TYPE=sqlite` 时无需外部数据库。首次启动创建工作区内的 `.storage/agent.sqlite3`。工作区默认 `backend/.agent-workspace/`，可用 `AGENT_WORKSPACE_DIR` 指定。
- **PostgreSQL** 选择 `DATABASE_TYPE=postgresql`，按[首次部署准备](docs/first-deployment.md)填写分字段。测试、生产、轻量、桥接和业务表均要求 PostgreSQL。每项目每环境一个 UTF8 专库、一个应用登录。开发先运行 `prepare local`，核对实际地址及库并确认专用目标。测试和生产默认只读校验，明确运行 `db-migrate` 才变更。配置、目标、迁移或权限失败都阻断启动。

SQLite 只保证模板自动生成且未经人工修改的表结构。同版本重启可继续使用原有会话。手工改表、修改索引或约束后不保证能继续使用，暂不支持跨版本自动迁移。当前格式为 9，旧文件保留且拒绝启动。升级前请查阅 [SQLite 备份和 PostgreSQL 回退条件](docs/first-deployment.md#登录与历史升级)。

启动时若提示文件损坏或格式不兼容，先停服并备份工作区下整个 `.storage` 目录。确认要重建空库后，移开原目录再启动。

### 运行与模型超时

在服务的私有环境文件中按秒设置，接受有限正数，可用小数。省略或留空时使用默认值。非法值会阻止启动，错误会指出变量名。修改后重启后端，Compose 部署重新创建服务容器。

| 环境变量 | 默认秒数 | 计时范围 |
| --- | ---: | --- |
| `MODEL_CONNECT_TIMEOUT_SECONDS` | 10 | 每次请求等待连接可用，直到可以发送目标请求头。包含代理隧道建立 |
| `MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS` | 60 | 从连接可用到首个有效增量，包含等待响应头的时间。每次调用模型独立计时 |
| `MODEL_STREAM_IDLE_TIMEOUT_SECONDS` | 60 | 每次有效增量后等待下一个有效增量或正常结束。只累计等待模型的时间 |
| `AGENT_ACCESS_TIMEOUT_SECONDS` | 5 | 每批权限核验共用的时限。受理时覆盖登录、准入和对象校验。执行期间核验超时会停止受影响的运行和订阅 |
| `AGENT_ACCESS_RECHECK_SECONDS` | 15 | 活动运行和 SSE 订阅各自复核权限的间隔。调用前仍须检查，与 SSE 心跳独立 |
| `MCP_CALL_TIMEOUT_SECONDS` | 20 | 每次 MCP 工具调用独立计时，扣除发送前的权限核验时间。工具超时后不会自动重放已发出的请求 |
| `AGENT_CONFIRMATION_TIMEOUT_SECONDS` | 120 | 每项确认的最长等待秒数。等待计入整轮时限，超时阻止本轮后续业务写入 |
| `RUN_TIMEOUT_SECONDS` | 600 | 从开始执行到必要业务步骤完成，含工具发现、模型及工具调用、SDK 保存和必要的归档等处理。替代原有的 90 秒上限 |
| `AGENT_SHUTDOWN_TIMEOUT_SECONDS` | 10 | 停机在途调用共享排空预算与优雅停机窗口（范围 1–60 秒）；双端启停脚本按此预算计算外层等待窗口 |

系统集成层另提供 `AGENT_INTEGRATION_*` 应用级默认策略配置（超时、HTTP/异步并发、阻塞线程池、排队长度与超时、查询最大行数、解压后最大响应字节数），默认值、单位与硬上限见 [backend/.env.example](backend/.env.example) 与[系统集成与受控外部资源](docs/current/agent-service.md#系统集成与受控外部资源)。内置 MCP Service 暴露端默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`），按需向其他 Agent 共享工具时的 `AGENT_MCP_*` 配置、安全隔离与契约快照检查见 [backend/.env.example](backend/.env.example) 与[内置 MCP Service 暴露端](docs/current/agent-service.md#内置-mcp-service-暴露端)（反向代理严禁向终端用户暴露 `/mcp`）。

非空正文、模型可识别的非空推理和有效工具名称或参数增量都表示模型有进展。心跳、角色占位和用量信息不延长等待。执行工具期间不计模型空闲时间，工具完成后再次请求模型会重新等待首次响应。整次运行的时限始终不变，先到的时限生效。

模型或整次运行超时后，网页和 API 显示“本次请求超时。”，已收到的正文经保存后仍可查看。按运行标识 `run_id` 查后端日志，`stage` 会标明连接（`model_connect`）、首次响应（`model_first_response`）、流空闲（`model_stream_idle`）或整体执行（`run`），`elapsed_ms` 为该阶段耗时。

### 按固定地址接入 MCP

无需 Nacos。复制[静态清单示例](examples/direct-tools/static-mcp.example.json)到服务根目录的 `static-mcp.json`，按实际服务修改，在服务的私有环境文件设置 `AGENT_STATIC_MCP_FILE=static-mcp.json`。相对路径从服务根目录解析，也可用绝对路径。留空关闭静态来源。修改清单或凭据后重启后端。

- 静态和 Nacos 示例都需要先在业务应用中[注册操作规则](docs/business-agent.md#声明本地和远程工具) `query`。每个服务填写 HTTP(S) 地址、传输方式（`streamable_http` 或 `sse`）和工具原名数组 `tools`，不能用通配符。模型只能选择 `modelTools` 点名的子集。省略或填 `[]` 时仅业务代码可调用。
- 在服务端环境中设置 `MCP_SERVICE_AUTH_VALUE` 为完整认证头值。仅允许引用 `MCP_*` 变量，`credentialOrigin` 必须匹配地址的协议、主机和端口。无认证时删除 `headersFromEnv` 和 `credentialOrigin` 两项。配置或凭据错误会阻止启动。
- 用 `GET /api/app` 检查模型工具。示例只开放 `sample_status`，业务代码还可用 `await run.call_mcp("samples", "read_internal", arguments)`。端点离线后后台重试发现，不重放调用。输入定义以进程首次核验通过的版本为准。变更后暂停该工具，恢复原定义可重新启用，接受新定义需重启并重新核验。
- 可同时启用 Nacos。首次读到 Nacos 配置前无法核实同名冲突。发现同名服务后，两边都停用该服务，修正后重启。其他服务不受影响。

使用本地调试编排时，在服务根目录新建 `compose.static.yaml`，用以下内容只读挂载清单。以 `docker compose -f compose.yaml -f compose.static.yaml up -d --force-recreate --wait` 启动或应用变更。未启用时沿用默认 Compose 命令。

```yaml
services:
  app:
    environment:
      AGENT_STATIC_MCP_FILE: /service/static-mcp.json
    volumes:
      - ./static-mcp.json:/service/static-mcp.json:ro
```

### 为业务 Agent 准备 Nacos MCP 配置

每个 Agent 在每个环境维护一份 Nacos 配置。后端用 `nacos-sdk-python==3.2.0` 监听配置，订阅指定版本，并通过 MCP 客户端核对实际工具。[可复制的 JSON 模板](examples/nacos/agent-mcp.example.json)

1. 在 Nacos **配置管理 → 配置列表**选择 MCP 服务所在的命名空间。新建或编辑 JSON 配置，本次联调使用 `public / AGENT_GROUP / agent-service-template`（命名空间 / Group / Data ID）。其他部署按实际配置填写这三项。
2. 复制模板内容，按业务需要调整后发布。`tools` 是这个 Agent 可以调用的工具；`modelTools` 是其中允许模型自主调用的部分。示例只开放文档搜索。省略 `modelTools` 时继承 `tools`，填 `[]` 时该服务仅供业务代码调用。
3. 在服务的私有环境文件填写与配置列表一致的 `NACOS_NAMESPACE_ID`、`NACOS_CONFIG_GROUP` 和 `NACOS_MCP_POLICY_DATA_ID`，以及下方的连接信息和读取凭据。组名留空取 `DEFAULT_GROUP`。Data ID 留空关闭 Nacos 来源。

简写 `{"langchain-docs":"1.0.0"}` 等价于指定该版本且 `tools` 为 `"*"`。简写没有操作策略，不能直接执行工具。两条路径都需要在可信配置的 `policies` 中按原名声明操作规则，并核对登记状态、实际工具和输入契约。`tools: []` 撤销该服务全部工具。显式 `modelTools` 超过业务名单会使整项绑定失效。

在页面修改版本并发布即可升级或回滚。Agent 仅订阅指定版本，收到变更后重新核对。发布 `{}` 或删除配置会撤销全部 Nacos 绑定，重新发布即可恢复。撤权生效后，旧对话也会在发送前检查权限，已发出的调用可完成。临时断连期间，各进程可沿用本进程上次验证通过的授权，重连后重新核对。冷启动取不到可信配置时仍可用本地和静态工具。

#### SDK 连接与迁移

- `NACOS_BASE_URL` 填客户端 HTTP 地址，包含实际上下文，如 `http://nacos.example.test:8858/nacos`。从后端所在网络放通主端口及主端口加 1000 的客户端 gRPC 端口，示例为 8858 和 9858。代理也需转发 gRPC。当前适配器会拒绝 HTTPS 地址，使用 HTTPS 代理的部署需先提供获准的 SDK 连接入口。
- `NACOS_AUTH_MODE=password` 通过 `NACOS_USERNAME` 和 `NACOS_PASSWORD` 指定可读取配置和 MCP 登记的同一账号。原 `access_token` 部署需迁移到账号模式，SDK 负责登录和续期。仅在服务端允许匿名时显式选 `none`。
- MCP 端点凭据独立配置。在服务绑定对象中同时加入 `"headersFromEnv":{"Authorization":"MCP_SERVICE_AUTH_VALUE"}` 与 `"credentialOrigin":"https://tools.example.test"`，把完整请求头值填入后端环境。仅支持 `MCP_*` 引用，目标协议、主机和端口均需匹配。
- 每个进程使用一个配置客户端，每个获准服务版本各用一个 AI 客户端。SDK 在每轮服务查询后等待约 10 秒，实际更新还需加上网络和工具核对时间。排查时按实例、配置位置、服务版本及运行 ID 关联变更和调用记录。
- SDK 可能漏报配置回滚和读取被拒。首次取得有效配置后，应用在每轮展示工具前和每次远程调用前都通过 SDK 复读该 Data ID。调用还会核对选定版本的登记。并发请求共享进行中的查询，健康空闲时应用不会定时拉取。配置读取被明确拒绝时立即停用全部远程工具。

#### MCP 超时与恢复

以下两项可在服务的私有环境文件中设置，单位为秒，接受有限正数。省略或留空时使用默认值。修改后重新启动后端，Compose 部署重新创建服务容器。

| 环境变量 | 默认值 | 范围 |
| --- | ---: | --- |
| `NACOS_QUERY_TIMEOUT_SECONDS` | 5 | 配置读取和指定版本登记查询分别计时，首次订阅与对应查询共用一次预算 |
| `MCP_DISCOVERY_TIMEOUT_SECONDS` | 15 | 每个服务单独计时，覆盖端点建连、MCP 握手、分页列举。多个候选端点分摊剩余时间 |

首次启动时，读到配置后默认最多再等待 5 秒，慢端点可在后台完成发现。切换版本、撤权、确认下线和工具契约失效时，立即停用受影响的能力。已验证端点首次刷新遇到连接中断或超时，可暂时沿用仍获准的工具。发送前仍核对权限和实时契约。连续两次刷新失败则下线该服务，后台只重试发现，不重放业务调用。

排障时先看 `stage` 和 `elapsed_ms`。例如 `nacos_resolve` 表示查询指定版本，`tcp` 和 `tls` 表示建连和握手，`mcp_session` 表示 MCP 会话初始化，`tools/list` 表示列举工具。失败日志附分段耗时，开启 `app.framework.tools.catalog` 的 DEBUG 日志可查看成功发现的耗时。

相同阶段和原因的离线故障在第 1、5、10 次及后续每 5 次失败时记录告警。默认每 30 秒检查恢复队列，连续同类故障按 1、2、4 个周期重试，最长 4 个周期。订阅通知可提前触发核对。

### 依赖下载源

| 目录 | 项目配置 | 默认源 | 本机安装 |
| --- | --- | --- | --- |
| `test-host/` | [.npmrc](test-host/.npmrc) 中的 `registry` | npmmirror | `npm install`；按锁文件安装用 `npm ci` |
| `backend/` | [uv.toml](backend/uv.toml) 中默认索引的 `url` | 清华 PyPI | `bash service.sh install` 或 `.\service.ps1 install` |

切换内网源时，直接编辑对应配置文件中的 URL。后端首次换源后在 `backend/` 按平台执行 `bash service.sh install --refresh-lock` 或 `.\service.ps1 install --refresh-lock`，更新 `uv.lock` 中的索引和下载地址。团队共用该源时，将配置和核对过的锁文件一并提交。

后端镜像构建默认使用服务目录的包源配置。仅需为构建机换源时，复制 [backend/build.env.example](backend/build.env.example) 为同目录的 `build.env`，取消所需配置项的注释并填写地址。构建时同名环境变量优先于 `build.env`。

### 启动开发服务

在 `backend/` 中，Windows 用 `./service.ps1 check local -json` 或 `./service.ps1 prepare local -json`，Linux 用 `bash service.sh check local --json` 或 `bash service.sh prepare local --json`。短动作只在标准输出写一条脱敏 JSON。退出码 0 表示动作完成，1 表示阻塞或失败，2 表示参数或协议错误。

在 `backend/` 运行。Windows 原生使用 PowerShell，无需 WSL 或 Docker。Linux 另需 Bash、flock、setsid 和 curl。两端都在服务根目录的 `.venv/` 安装依赖。虚拟环境由所在平台创建，不能跨系统复用。

| 操作 | Windows PowerShell | Linux |
| --- | --- | --- |
| 查看帮助 | `.\service.ps1` | `bash service.sh` |
| 独立模板本机初始化 | `.\service.ps1 setup` | `bash service.sh setup` |
| 独立模板补齐配置与依赖（不启服） | `.\service.ps1 update` | `bash service.sh update` |
| 安装 | `.\service.ps1 install` | `bash service.sh install` |
| 前台运行 | `.\service.ps1 run` | `bash service.sh run` |
| 后台启动 | `.\service.ps1 start` | `bash service.sh start` |
| 查看状态 | `.\service.ps1 status` | `bash service.sh status` |
| 跟随后台日志 | `.\service.ps1 logs` | `bash service.sh logs` |
| 重启 | `.\service.ps1 restart` | `bash service.sh restart` |
| 停止 | `.\service.ps1 stop` | `bash service.sh stop` |

**前台调试**用 `run`。服务直接在当前终端运行并持续输出日志。另开一个终端调用 API 或启动测试宿主。按 Ctrl+C 清理订阅并停服。修改配置后重新执行 `run`。如果已有后台实例，先用 `stop` 停掉它。

**后台运行**用 `start` 或 `restart`。终端实时显示本次启动日志，健康检查通过后显示服务 PID、环境和健康地址，随后返回命令行。用 `status` 核对 PID，`logs` 显示最近 100 行服务日志并持续跟随。此时按 Ctrl+C 只退出查看，服务继续运行。用 `stop` 停服。

`run`、`start` 和 `restart` 默认用 `local`，可追加 `test`。同一环境和监听配置下，重复执行 `start` 会复用健康进程，只显示当前状态。修改后台配置后用 `restart`。后台进程记录和日志保留在 `.runtime/` 下，路径见[状态与日志说明](backend/AGENTS.md#验证与启停)。

**验证服务**时，在浏览器打开默认健康地址 [http://127.0.0.1:15002/api/health](http://127.0.0.1:15002/api/health)，确认返回 HTTP 200。若修改了端口或 API 前缀，请使用实际地址。服务默认关闭 Uvicorn 访问日志，健康检查成功时终端也可能没有新输出。要查看模型请求，见[生成参数与本地调试](docs/business-agent.md#生成参数与本地调试)。

Linux 支持[直接运行生产源码](docs/releases/README.md#部署正式源码包)。在已完成鉴权接入和[生产配置](docs/first-deployment.md)的业务服务目录，依次执行 `bash service.sh install production` 和 `bash service.sh start production`。前台托管可用 `bash service.sh run production`。要交付源码包或镜像，在 Linux 从业务标签通过 [`scripts/release.py`](docs/releases/README.md#发布应用) 构建。

重启后可查看已保存内容，未完成的运行标为 `interrupted`。

模板维护者可在仓库根目录用 `.\dev.ps1 start` / `bash dev.sh start` 一键后台联调后端与[研发测试宿主](docs/current/web-chat.md#研发测试宿主)（用 `status` / `restart` / `stop` / `update` 统一管理），也可按需在另一个终端手动启动 `test-host/`。业务项目使用自己的[宿主前端](docs/business-agent.md#开发业务前端)。

```sh
cd test-host
npm ci
npm run dev
```

测试宿主参考示例位于 [test-host/.env.example](test-host/.env.example)。本机端口写在 `test-host/.env.local`（首次执行 `dev start` 或 `dev update` 且该文件缺失时自动按默认本机端口生成，已有文件保留原值），`BROWSER_HOST_PORT` 指定页面端口（默认 15001，仅监听 `127.0.0.1`），`BROWSER_PORT` 指向后端的 `SERVER_PORT`（默认 15002）。后端私有配置放在 `backend/.env.local`，无需也不会在测试宿主中复制凭据。

[Vite 代理](test-host/vite.config.ts)将同源 `/api/agent/*` 改写为后端 `/api/*`。打开 `http://127.0.0.1:15001/`，输入问题或选择推荐问题。首次发送后，地址变为 `/chat/{session_id}`。用同一用户登录同一应用后，可在另一浏览器打开该地址继续对话。调用工具或请求操作确认时，回答上方自动展示可折叠步骤条与就地确认卡片，重试同一问题可通过 `< m / n >` 原地切换版本；研发排查可访问 `?debug=1` 查看并复制会话 ID、运行 ID、上下文起点与调用号。删除已结束的会话会同时影响本人在网页和 API 中看到的历史。

## HTTP API

以下示例直连后端，使用默认 `AGENT_API_PREFIX=/api`。透传代理或直连隔离时可改成 `/api/agent`，同步替换示例前缀。前缀须为不带尾斜杠的绝对路径，健康检查、业务路由、访问控制与 SSE 一起生效。网页和静态资源由宿主提供。

一次请求提交本轮输入。首次省略 `session_id`，续问携带服务端分配的会话 ID。同一用户的网页和 API 共用持久化历史。正式模式下，除健康检查外，访问 API 须携带业务系统可验证的登录或用户委托。身份缺失返回 401，准入被拒返回 403，访问他人会话或运行返回 404，无法核验返回 503。

以下 PowerShell 示例使用本机 `development` 模式，创建会话、等待回答，再提交追问。正式接入时按[业务系统的认证方式](docs/business-agent.md#接入已有登录和权限)为每次请求附带身份。

```powershell
$api = 'http://127.0.0.1:15002/api'
function Send-Input($payload) {
    Invoke-RestMethod "$api/runs" -Method Post -ContentType 'application/json; charset=utf-8' -Body ($payload | ConvertTo-Json)
}
$first = Send-Input @{ input = '请记住标记 A17。' }
do {
    Start-Sleep -Milliseconds 500
    $run = Invoke-RestMethod "$api/runs/$($first.run_id)"
} while ($run.status -in 'accepted','running','stopping')
$run | Select-Object status,answer,error
if ($run.status -eq 'completed') {
    Send-Input @{ session_id = $first.session_id; input = '刚才的标记是什么？' }
}
```

| 操作 | 路径和语义 |
| --- | --- |
| 创建或续问 | `POST /api/runs` 接收 `input`，可附带 `session_id`、`context`、`thinking_enabled` 和 `output_type`，返回 202、`session_id` 和 `run_id`。`output_type` 须为应用注册的类型名，省略即普通文本；未知名、空白、非字符串或 Schema 等未知字段返回 422。仅在应用已声明[业务上下文](docs/business-agent.md#关联页面对象)时可附带 `context`。空输入返回 422。会话不存在返回 404，同会话已有活动运行返回 409。受理失败或提交确认丢失可能返回 503，受理结果不明时先核对本人的会话历史再决定是否重试。 |
| 列表与详情 | `GET /api/sessions` 仅列出当前应用中本人的会话。`GET /api/sessions/{sid}` 返回运行历史、活动运行、最近成功运行和游标。`GET /api/runs/{rid}` 可轮询单次执行。运行记录包含 `output_type`、`answer`、`structured_output`、`citations`、`pending_confirmation`、`confirmations` 和 `tools[].output_status`。 |
| 知识库管理 | `POST /api/knowledge/check` 检测连接，`GET /api/knowledge/libraries` 列出可读库，`POST /api/knowledge/test` 按本人阅读权限试查。三项均需管理授权。[外部知识检索](docs/business-agent.md#接入外部知识库)默认关闭。 |
| 打开原文 | `GET /api/runs/{rid}/citations/{number}/original` 按本人已交付的引用定位文档。接入原文入口并通过当前权限核验后返回 `url`。 |
| 持续订阅 | 先取会话快照，再用其 `cursor` 请求 `GET /api/sessions/{sid}/events?after={cursor}`。默认接收已保存事件，追加 `&live=1` 可提前展示正文。[订阅与恢复](#订阅与恢复)说明两种模式的处理顺序。 |
| 工具操作确认 | `POST /api/runs/{rid}/confirmations/{cid}`，请求体仅含 `decision`（`approve` 或 `reject`）。首次有效决定和相同决定重交返回 200，相反决定或失效返回 409，未知或他人请求返回 404，非法输入返回 422。等待期间保持 `running`；决定已受理不等于业务执行成功。 |
| 停止与重试 | `POST /api/runs/{rid}/stop` 请求停止指定尝试。`POST /api/runs/{rid}/retry` 支持空请求体或仅含布尔值 `thinking_enabled` 的对象，拒绝查询参数。沿用原问题、原执行起点、原对象和原输出类型名，重新鉴权后返回新运行 ID；类型已下线时返回 409。成功后续问沿新的成功结果继续。 |
| 删除 | `DELETE /api/sessions/{sid}` 删除本人会话，返回 204。有活动运行时返回 409。 |
| 助手信息 | `GET /api/app` 需通过应用与助手准入，提供 `viewer_key`、页面展示内容、工具说明和按注册顺序排列的 `output_types`（每项为 `name` 和 `description`）。 |
| 健康探测 | `GET /api/health` 无须登录，提供应用名、版本、模型配置状态及非敏感 `resources`、`mcp_service` 就绪状态；必要外部资源未就绪、已开启的内置 `/mcp` 未就绪或停机排空时返回 503。 |

网页在对话请求中用 `X-Chat-Viewer` 回传 `/api/app` 提供的 `viewer_key`。标记与当前身份不符时，后端在写入前返回 409 `viewer_changed`。该标记不能代替认证。普通 API 调用方可省略此头。单次对象拒绝返回 403 `object_denied`，不影响用户读取本人仍有权访问的历史。

运行详情与会话历史返回相同的 `output_type`、`answer`、`structured_output` 和 `citations`。运行因撤权或核验异常失败时，另有 `error_code`，分别为 `access_revoked` 和 `access_unavailable`。

- 收到 `run.ended` 后重读详情。正文中的 `[n]` 对应 `citations` 中的 `number`，结构化字段通过 `paths` 关联。没有正式引用时返回空数组。强制依据模式下，核验前只能看到进度。见[外部知识检索与引用](docs/current/agent-service.md#外部知识检索与引用)。
- 仅 `completed` 的结构化运行返回校验通过的 `structured_output` 对象（`{}` 也是有效对象）；普通文本、未完成、失败、停止或中断时为 `null`。`output_type` 保留本次选择，普通文本为 `null`。成功回答可以同时有说明文字；只有对象时 `answer` 为空字符串。
- `GET /api/app` 的 `output_types` 按注册顺序列出可选的 `name` 和 `description`，未注册时为 `[]`。`Run.output_type` 可供业务代码读取；输出类型声明和结构化回调见[开发指南](docs/business-agent.md#结构化终稿)。
- `pending_confirmation` 为当前待处理的公开摘要或 `null`；`confirmations` 保留已处理决定和执行事实。通过 `confirmation.requested`、`confirmation.resolved` 获知变化，重连重新读取快照。旧前端无需声明能力；未作决定时请求会到期而非自动同意。见[操作确认](docs/current/agent-service.md#工具操作确认与写入恢复)。
- 工具记录的 `status` 表示调用是否成功，`output_status` 表示公开 `output` 的展示状态：`available` 可展示（含空集合）、`hidden` 隐藏（`output` 为 `null`）、`truncated` 已截断文本、`too_large` 结构化结果超限（`null`）、`conversion_failed` 公开侧转换失败（`null`）。调用失败、拒绝或超时时两字段为 `null`，旧记录没有展示状态时返回 `null`。规则声明与 `ToolResultRule` 见[工具结果筛选](docs/business-agent.md#分别设置模型和公开工具结果)。

**旧客户端迁移**　原 `messages` 请求会返回 422。将历史回传改为仅发送 `input` 和可选的 `session_id`，把在 POST 响应中等待最终 JSON 或消费 SSE 的代码迁移为上述查询或订阅流程。升级后，未记录用户归属的旧会话会保留在原库中，不能通过新接口认领。见[登录与历史升级](docs/first-deployment.md#登录与历史升级)。

### 订阅与恢复

**思考事件升级顺序**　先让所有宿主和长连接识别 `thinking.started`、`thinking.delta`、`thinking.finished`，再部署写入这些事件的服务端。旧客户端跳过新事件会误判游标缺口。不能同步升级的宿主继续使用原服务端。回退时先停止新写入，保留新版读取与脱敏路径。详见[思考与模型配置](docs/current/agent-service.md#思考与模型配置)。

订阅收到 `access.closed` 时关闭连接并停止自动重连。控制帧没有事件 ID，不能推进游标。`access_denied` 表示准入失效，应清空助手状态。`access_revoked` 表示本次运行使用的权限失效，仍可按当前身份重新查询已交付历史。`access_unavailable` 表示暂时无法核验。连接先断开时先重新验证身份并读取快照，禁止自动重发原问题。

**默认模式**（省略 `live` 或设为 `0`）适合只需已保存内容的客户端。按会话内连续递增的 SSE ID `{sid}:{seq}` 处理已提交事件，跳过重复 ID。每个 `answer.delta` 的 `text` 可以包含多段正文，追加一次即可。重连优先使用请求头 `Last-Event-ID`，其次使用 `after`，两者都没有时从头补读。

**实时模式**（`live=1`）可在保存前显示正文。每次运行另有从 1 开始的正文序号 `n`。按以下顺序维护已保存的前缀和待确认的末段。

1. 先按默认模式处理补读事件。收到 `stream.ready` 时核对 `cursor` 与已处理游标一致，用 `active_run_id` 和 `through` 确定活动运行和已保存的末序号。新运行的 `run.accepted` 包含输入及 `base_run_id`、`retry_of_run_id`、`original_run_id`，从此运行重新计数。
2. 仅接收当前运行的下一段 `answer.preview`，按 `n` 去重，临时显示 `text`。就绪和预览帧均省略 SSE ID，浏览器的 `lastEventId` 可能沿用上一帧。先按事件名称识别这两种帧，保持恢复游标不变。
3. 收到 `answer.delta` 时，将本批 `text` 追加到已保存前缀，同时移除 `first` 至 `through`（含两端）已覆盖的预览，保留后续预览。例如已预览“甲乙”，第一批保存“甲”后仍显示“甲乙”。没有预览也可直接接收已保存内容。老服务没有就绪帧，继续按默认模式处理。

两种模式都按 `invocation_id` 区分工具调用，缺失时用 `reply_id` 和 `tool_call_id` 配对。收到 `run.ended` 后读取运行终稿和会话最新状态，只有成功结束才更新追问起点。断线、收到 `reset` 或发现序号缺口时，关闭旧连接，丢弃待确认末段，重取快照并重新订阅，无需重发提问。进程异常退出可能丢失尚未保存的末段。收到 `session.deleted` 后停止展示。不可见会话返回 404，其他 `live` 值返回 422。

## Compose 部署与检查

[开发编排](backend/compose.yaml)在 `backend/` 执行。准备本服务的 `.env.local` 和 `.startup/targets/`，对 PostgreSQL 预置容器路由批准。仅 local 开发容器把文件中的数据库回环地址改成 `host.docker.internal`，test 和 production 保留原地址，进程指定值优先。模型地址需从容器可达。桥接用受信 HTTPS。Linux 示例如下。

```sh
docker compose --env-file /dev/null -f compose.yaml build
docker compose --env-file /dev/null -f compose.yaml -f compose.prepare.yaml run --rm app .venv/bin/python -m app.startup prepare local
docker compose --env-file /dev/null -f compose.yaml up -d --wait
```

使用 TLS 根证书或芯境公钥时，在部署终端将 `AGENT_CERT_DIR` 指向受控证书目录的绝对路径。开发编排可复用[只读证书挂载](backend/deploy/compose/compose.certificates.yaml)。在 `.env.local` 中设置容器内路径，例如 `DATABASE_SSL_ROOT_CERT=/run/certificates/ca.pem` 或 `XJ_PUBLIC_KEY_FILE=/run/certificates/entry.pem`。准备和常驻命令都要叠加同一挂载。

```sh
docker compose --env-file /dev/null -f compose.yaml -f deploy/compose/compose.certificates.yaml -f compose.prepare.yaml run --rm app .venv/bin/python -m app.startup prepare local
docker compose --env-file /dev/null -f compose.yaml -f deploy/compose/compose.certificates.yaml up -d --wait
```

准备任务可写目标目录，常驻服务只读。应用自行解析挂到 `/run/config/local.env` 的文件。默认从宿主 `127.0.0.1:15002` 访问容器 `0.0.0.0:8000`，探针为 `/api/health`。可调整 `BIND_ADDRESS`、`BACKEND_PORT` 和 `BACKEND_IMAGE`。工作区卷挂到 `/service/workspace`。编辑配置后重新创建容器。

正式发布按[源码运行与 systemd](docs/releases/README.md#部署正式源码包)或[生产 Compose](docs/releases/README.md#部署正式镜像)执行。保留项目、助手和用户标识以便读取本人历史。

### 流式输出部署与回退

后端只运行一个实例、一个 Uvicorn worker。运行中的预览和在线订阅保存在进程内，多个进程共用 PostgreSQL 也无法共享这部分状态。

按[宿主代理配置](docs/business-agent.md#开发业务前端)将同源 `/api/agent/` 转发给 Agent 后端，关闭事件流缓存和响应缓冲，透传认证头或 Cookie、`X-Chat-Viewer` 与 `Last-Event-ID`。服务端在空闲时每 15 秒发送一次 SSE 心跳，代理的空闲读超时应长于这个间隔。

1. **升级**　核对[运行与模型超时](#运行与模型超时)，核对宿主前端与后端的协议版本、数据库兼容性，再分别部署。
2. **检查**　在浏览器网络面板确认 `/api/agent/sessions/{sid}/events` 与网页同源，响应类型为 `text/event-stream`。新版网页带 `live=1`，应先完成补读并收到 `stream.ready`，再随新回答看到预览。刷新后核对已完成回答的全文，按[订阅与恢复](#订阅与恢复)用默认订阅复查同一轮正文。
3. **回退**　暂停受理新请求，等待活动运行结束。保留原库、工作区和应用身份，确认数据库兼容后恢复上一版服务与配置，按协议兼容性决定是否同步回退宿主前端。回退到共享历史版本时须先[隔离访问并成套恢复备份](docs/first-deployment.md#登录与历史升级)，避免向多人暴露历史。

## 定制与验证

参考 [Agent 服务模板架构与开发指南](docs/business-agent.md)了解目录分工和依赖关系，或[按任务查找修改位置](docs/business-agent.md#开发业务-agent)。使用本机开发示例时，只需补充模型配置即可聊天。启动、构建、测试和升级都不需要示例目录。

- 需要业务表时，管理员先准备独立 schema 和授权。通过 `BusinessApp.database` 声明 [BusinessSchema](backend/app/framework/db/declarations.py)，指定该域的 SQLAlchemy 元数据、业务修订目录和运行权限。各域独立维护单一迁移头，新增修订须测试已有数据升级和回退。模板的 `app/framework/db/alembic/versions/` 只存模板修订。旧应用先按[存量应用升级](docs/releases/existing-app.md)处理私有迁移头和已有业务表。
- 模板和初始化后的项目都从 [业务定义](backend/app/business/agent.py) 加载 `application`。在 [agent.md](backend/app/business/prompts/agent.md) 修改提示词，在 `Branding` 中设置 `name`、`welcome` 和 `suggestions`。环境变量 `AGENT_DISPLAY_NAME`、`AGENT_WELCOME` 和 JSON 数组 `AGENT_SUGGESTIONS` 分别优先，显示名缺省使用应用清单名。
- 从[模块出口](frontend-module/index.ts)导入对话组件（`ChatPage`、`ChatWidget`、`ChatDrawer`、`ChatPanel`）。在 [renderers/](frontend-module/renderers/index.ts) 注册业务工具展示函数 `businessToolRenderers` 与结构化终稿展示函数 `businessOutputRenderers`，并传给 `ChatProvider`。每个 `ToolRenderer` 只在结果可展示时接收经深拷贝隔离的公开 `initiator`、`source`、`name`、`status`、`output` 和 `output_status`；`OutputRenderer` 按 `output_type` 渲染结构化终稿并可联动引用角标。按顺序匹配，返回 `null` 让下一项处理；未注册、没有匹配或渲染异常时自动回退默认视图。
- 默认模型工具集为空。在业务包定义带类型注解和说明的函数，向 `BusinessApp` 传入 `local_tools=(lookup,)` 即可注册名为 `lookup` 的函数。MCP 沿用上文的环境绑定。
- 后端业务源码和提示词资源放在 `backend/app/business/`，业务迁移预留 `db/versions/` 子目录。业务测试放在 `backend/tests/business/`（带 `__init__.py`），页面测试由宿主前端维护。

### 日常验证

日常开发和评审修复先选能覆盖改动的最小范围，已有有效结果可复用。纯文档只查内容和引用。只改某个平台的脚本时，在该平台验证即可。共享逻辑影响 Windows 和 Linux 时，两端各验证受影响的场景。何时扩大范围见[分级验证规则](docs/contributing.md#验证范围)。

在 `backend/` [安装开发依赖](#启动开发服务)后，无需停服即可执行 `.\service.ps1 test -q tests/framework/fast -k dependency_matrix` 或 `bash service.sh test -q tests/framework/fast -k dependency_matrix`。以下命令的 `uv run --locked pytest` 可替换为本平台的 `test` 入口，以复用已安装的依赖。保留 unittest 用例，使用 pytest 统一收集并执行 unittest 用例和函数式测试。日常默认单进程，按需选一条命令。

| 验证范围 | 命令 |
| --- | --- |
| 单个导入规则用例 | `uv run --locked pytest -q tests/framework/fast/test_imports.py::ImportPolicy::test_dependency_matrix` |
| 按名称筛选 | `uv run --locked pytest -q tests/framework/fast -k dependency_matrix` |
| 快速单元组 | `uv run --locked pytest -q tests/framework/fast` |
| Windows 重复启动提示（在 Windows 上执行） | `uv run --locked pytest -q "tests/framework/test_service.py::test_windows_project_scripts[RepeatedStart]"` |
| Linux 重启前检查（在 Linux 上执行） | `uv run --locked pytest -q tests/framework/test_service.py::test_service_restart_preserves_service_until_preflight_succeeds` |
| 模板挂载与升级 | `uv run --locked pytest -q scripts/tests/test_lifecycle.py` |
| 工具授权集成测试 | `uv run --locked pytest -q tests/framework/test_tool_boundary.py` |
| 生成参数的应用行为与规则 | `uv run --locked pytest -q tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py` |
| 同时验证生成参数与工具授权 | `uv run --locked pytest -q tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py tests/framework/test_tool_boundary.py` |

按归属单选时，在 `uv run --locked pytest -q` 后加 `tests/framework`、`tests/business`（如有）或 `scripts/tests`。仅选脚本时可追加 `-ra` 查看跳过原因。用 `uv run --locked pytest --collect-only -q` 查看默认清单，加路径或 `-k` 可预览选择范围。未选中用例不算通过。

### 完整离线测试

仅在向 `main` 创建非纯文档 PR 前，PR 作者须确保拟提交版本在本地通过以下测试。可复用覆盖该版本的结果。无需在 Windows 和 Linux 各跑一次全量，也无需连带执行所有[专项验收](#专项验收)。

在 `backend/` 运行以下命令，**不要给第一条追加测试路径**。第一条默认发现框架、已有的业务测试和服务脚本，包含较慢的离线集成用例。`pytest tests` 会漏掉 `scripts/tests`。模板仓另用第二条覆盖仓库结构和发版测试，业务挂载后只需第一条。初始模板已预留 `tests/business/`。新业务用例建议命名为 `test_*.py`，全量也会收集旧版 unittest 支持的 `test*.py` 和 pytest 的 `*_test.py`。

```sh
uv run --locked pytest -q -n 4 --dist worksteal --durations=15
uv run --locked pytest -q ../scripts/tests
```

四个进程分担用例，末尾列出最慢的 15 个阶段。本机资源充足时可将 `-n 4` 改为 `-n 6`，测试范围不变。保留 `-q` 可看到子测试跳过及原因。排查并行差异时，用 `uv run --locked pytest -q -n 0 --durations=15` 单进程运行同一集合，或在命令末尾加失败节点单独复现。单独复验服务脚本时使用 `scripts/tests/`，模板发布脚本则用 `../scripts/tests/`。

### 专项验收

离线测试无需外部凭据、真实模型、PostgreSQL 或 Docker。pytest 收集后端测试前禁用自动加载服务环境文件，清除[模板运行配置](backend/tests/conftest.py)和 `STORE_TEST_POSTGRESQL_URL`。测试内仍可显式设置超时、模型参数等配置。收集脚本测试前清除 `RUN_IMAGE_RELEASE_TEST`。按改动和验收项选择以下专项，环境变量仅在专项进程中设置。

- **强制重启**　在 `backend/` 运行 `uv run --locked python tests/check_restart.py`。默认验证 SQLite，忽略服务环境文件并显式选库。脚本覆盖[十六个强制退出窗口](backend/tests/check_restart.py)，可用 `--window` 单独选择。
  - 前八个覆盖受理后、部分结果已保存、首批已保存且末段仅预览、SDK 已保存、终态已提交、已成功交付、结构化候选已保存、筛选后的工具结果已开始。用 `--window preview` 可验证重启后预览末段消失、已保存前缀仍可读。
  - 量测场景 `--window measurement` 在压缩、卸载并成功提交报告后强制退出，`--window measurement-pending` 在归档失败、停止后再次重试并在回调中强制退出。两者都在重启后验证单片回读、权限、Skill 切换和原问题重试。
  - [运行观测与审计](backend/tests/support/restart_observation.py)覆盖模型首帧返回前（`before-frame`）、审计已提交但尚未派发（`audit-prepared`）、工具已派发但尚未返回（`tool-dispatched`），以及三种终态已提交、观测尚未收尾的情况，包括预算阻断（`budget-committed`）、达到预算后归档失败（`archive-failed`）和停止抢先提交（`stop-committed`）。
- **PostgreSQL**　将 `STORE_TEST_POSTGRESQL_URL` 指向已获准且已迁移的专用测试库。涉及服务启动的测试还需 `STORE_TEST_DATABASE_TARGET_FILE` 指向已绑定的本地目标。业务追加单独使用空专库和 `tests/framework/test_startup_postgres.py::test_first_claim_and_extension`，由 `AGENT_STARTUP_TEST_DB` 指定隔离夹具文件。在 `backend/` 设置 `PYTHONPATH=tests`，运行 `uv run --locked python -m unittest -v framework.test_store_postgres framework.test_observation_postgres framework.test_business_database framework.test_storage_startup`，验证并发、运行观测、迁移与存储切换。保留专用库变量再运行上述重启脚本可验证 PostgreSQL 恢复。
- **内置 MCP 双实例自环回归**　在 `backend/` 运行 `uv run --locked pytest -q tests/framework/test_mcp_service_loopback.py tests/framework/test_mcp_service_server.py`，由单仓内应用实例 A（出站 `RunTools`、`MCPTransport`、`StandardSigner`）直连应用实例 B（入站 `/mcp`），离线核对静态绑定、双用户权限、15 项错误码映射、写确认防重放、响应丢失自动查回执与双端审计对账。
- **真实镜像**　准备 Docker，确认未设置 `TEST_IMAGE_REGISTRY`（设置后会推送镜像）。设置 `RUN_IMAGE_RELEASE_TEST=1`，从 `backend/` 运行 `python -m unittest discover -s scripts/tests -k test_real_image_delivery`。默认构建小型测试镜像。要用实际后端 Dockerfile 构建镜像并验收，可加设 `RUN_FULL_IMAGE_RELEASE_TEST=sqlite`，或设为 `1` 并将 `IMAGE_TEST_DATABASE_ENV_FILE`（仅含六个连接字段）与 `IMAGE_TEST_DATABASE_TARGET_FILE`（已绑定） 指向容器可达、已获准且已迁移的专用库。
- **前端**　在 `test-host/` 运行 `npm ci`，按需执行 `npm run build`、`npm run test:contract` 和 `npm run test:e2e`。后两条命令会先构建前端。首次运行 Playwright 前执行 `npx playwright install chromium`。契约测试验证界面交互。浏览器联调使用本机后端、可控模型和临时 SQLite。将 `BROWSER_TEST_POSTGRESQL_URL` 与 `BROWSER_TEST_DATABASE_TARGET_FILE` 指向已获准且已迁移的专用库，可改用 PostgreSQL。
- **真实模型和部署**　按[本机启动](#本机启动)配置模型并用[HTTP API](#http-api)发起对话与追问。用运行 ID 定位模型超时、拒绝访问、流截断和工具错误。生产部署分别按[源码与 Compose 验收步骤](docs/first-deployment.md#启动与核对)核对。

重启后只恢复已保存内容，终态未确认的运行标为 `interrupted`，不会自动重发问题或重做工具调用。只有确认成功的尝试更新后续对话的上下文。

### 复测流式输出

在 `test-host/` 完成构建，将 `BROWSER_TEST_POSTGRESQL_URL` 与 `BROWSER_TEST_DATABASE_TARGET_FILE` 指向已迁移的专用测试库。以下 PowerShell 命令用可控模型和测试宿主验证新提问与长历史追问。测试进程使用独立身份，结束时清理测试会话。

```powershell
$env:STREAM_STAGE = 'candidate'
$env:STREAM_CASES = 'pause'
npx playwright test streaming.spec.ts --max-failures=1
```

`pause` 在首批正文提交前暂停写入。PostgreSQL 用第二条连接核实会话行已锁定，SQLite 仅在事务外等待。放行前，网页和实时订阅应看到两个标记，默认订阅和快照游标保持原状。放行后，刷新页面并追问末段。

完整对照将 `STREAM_CASES` 设为 `pause,dense,matrix,dense-matrix,long`。`dense` 单独检查密集输出。`matrix` 和 `dense-matrix` 分别按 20 毫秒和 1 毫秒的间隔发送片段，均对照新会话或长历史、1 或 5 个窗口、正常写入或每批额外等待 50 毫秒。每种间隔共 8 组，每组预热一次后测三次。`long` 持续输出超过 90 秒。

比较时固定 `STREAM_COUNT`（默认 100 段，适用于密集输出和矩阵）。在带相同采样脚本的旧版本上用 `STREAM_STAGE=baseline`，新版本用 `candidate`。每版分别将 `STREAM_OUTPUT` 指向新的 JSONL 文件，脚本按样本追加记录。复测后清除这些测试环境变量，避免常规回归重复执行速度对照。

数据归属和运行状态见[前后端设计](.scratch/web-app-framework/design.md)。
