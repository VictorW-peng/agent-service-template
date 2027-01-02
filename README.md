# agent-service-template

业务项目从模板正式版标签[挂载 Agent 服务](docs/business-agent.md#初始化并跑通默认助手)：单仓默认挂载到 `agent/`，独立空仓可用 `.`。只调用 HTTP API 时仅需后端；需要网页界面时，将[对话模块接入宿主前端](docs/business-agent.md#开发业务前端)，与业务页面共用路由、登录和主题。

| 模板目录 | 用途 | 业务交付 |
| --- | --- | --- |
| [backend/](backend/AGENTS.md) | 自包含的 Python 服务、配置与生命周期脚本 | 可构建标准源码部署包或单后端容器镜像 |
| [frontend-module/](frontend-module/index.ts) | 独立完整页、右下角悬浮窗（含圆形 AI 悬浮球）、右侧栏和内嵌面板的白盒源码 | 按需挂载到宿主前端目录，随宿主构建和发布 |
| [test-host/](test-host/src/main.tsx) | 模板开发联调、契约与浏览器回归 | 仅留在模板仓，不随业务挂载交付 |

更多入口：[文档索引](docs/README.md) · [已有功能清单](docs/feature-catalog.md) · [现行规格与 ADR](docs/current/README.md) · [业务二开指南](docs/business-agent.md) · [发布指南](docs/releases/README.md) · [离线 Skill 打包与挂载](docs/package-skill.md) · [模板协作说明](docs/contributing.md)。

## 本机启动

后端需要 Python 3.13 和 `uv`，运行测试宿主另需 Node.js 22–24 和 npm 10–11（已验证组合为 Node.js 24 与 npm 11）。下文以模板仓 `backend/` 为服务根目录，业务项目替换为实际挂载目录。直接检出即可联调：前后端一键启动在仓根执行 `dev` 脚本（仅模板仓提供，限定本机 `local`），只启动后端在 `backend/` 执行 `service` 脚本。

| 目标 | Windows PowerShell | Linux |
| --- | --- | --- |
| 模板仓一键联调（补齐配置、按锁安装并后台启停后端与测试宿主） | `.\dev.ps1 start` / `update` / `status` / `restart` / `stop` | `bash dev.sh start` / `update` / `status` / `restart` / `stop` |
| 仅在 `backend/` 准备本机配置与依赖（不连库、不启服） | `.\service.ps1 setup local` / `update local` | `bash service.sh setup local` / `update local` |
| 仅在 `backend/` 前台运行 / 后台启动 | `.\service.ps1 run local` / `start local` | `bash service.sh run local` / `start local` |

启动后在 `http://127.0.0.1:15001/` 打开测试宿主，后端健康地址为 `http://127.0.0.1:15002/api/health`。通过命令参数或进程 `APP_ENV` 选择 `local`（默认）、`test` 或 `production`，进程同名变量优先；生产默认仅读取进程环境或 `APP_ENV_FILE` 指定的单个私有文件，详见[三环境配置](docs/releases/README.md#三环境配置)。

独立联调默认使用 PostgreSQL。仅在本机单进程调试默认助手时，可在 `backend/.env.local` 显式选用 SQLite，并按 [.env.example](backend/.env.example) 填入支持流式 Chat Completions 与工具调用的模型配置（模型未配置时仍可查历史，发起运行返 503）：

```dotenv
OPENAI_BASE_URL=http://127.0.0.1:8001/v1
OPENAI_MODEL=your-model-name
OPENAI_API_KEY=your-api-key
DATABASE_TYPE=sqlite
```

`AGENT_AUTH_MODE=development` 仅限 `local` 单人调试；`test` 与 `production` 必须使用 `required` 并[接入已有登录和权限](docs/business-agent.md#接入已有登录和权限)。需要外部本地 Skill 时在 `backend/.env.local` 设置 `AGENT_SKILLS_DIR` 指向仓库外目录（留空关闭），离线部署见[制作 Skill 离线包](docs/package-skill.md)、[首次挂载](docs/package-skill.md#首次挂载)和[更新与整包回退](docs/package-skill.md#更新与整包回退)。

### 模型窗口

按模型端点的实际容量配置以下环境变量，修改后重启后端（历史摘要请求同样预留输出空间）：

| 变量 | 说明与默认值 |
| --- | --- |
| `MODEL_CONTEXT_WINDOW` | 上下文窗口 Token 数，正整数，默认 `1000000` |
| `MODEL_OUTPUT_RESERVE` | 输出预留 Token 数，至少覆盖最大生成长度且小于窗口；默认取 `min(max(window // 8, 1), 8192)` 与最大生成长度的较大值 |
| `MODEL_COMPRESSION_TRIGGER_RATIO` | 触发历史自动摘要的输入占比，默认 `0.8`，上限 `0.9` |

### 单次运行的用量预算

按实际路由设置 `MODEL_THINKING_PARAM`。仅官方 DeepSeek 直连在未配置时默认发送 `thinking.type=enabled`。`THINKING_RETENTION_DAYS` 默认 30 天，详见[原生思考流与工具进度](docs/business-agent.md#原生思考流与工具进度)。

`AGENT_RUN_TOKEN_LIMIT` 限制单次运行的累计模型 Token（1 至 `9223372036854775807`），留空仅统计；业务侧可通过 [RunHooks.token_limit](docs/business-agent.md#设置单次运行的用量预算) 设限，两者同时生效取较小值。预算仅累计模型实际报告的输入输出，在途请求可自然完成；达标后仍交付已完成的回答或合规终稿，但阻断继续推理与新业务操作。

### 选择存储

两种存储的数据各自独立，切换时不搬迁历史。

- **PostgreSQL（默认）**　测试、生产、轻量应用、登录桥接和自定义业务表均要求 `DATABASE_TYPE=postgresql`。配置主机、端口、库名、用户名、密码五项连接信息，另设 TLS 模式，验证证书时提供根证书。按[首次部署准备](docs/first-deployment.md)设置 `DATABASE_TARGET_FILE` 并核准目标。
- **迁移模式**　`DATABASE_MIGRATION_MODE=validate`（测试和生产默认）启动时只校验，变更结构须显式执行 `db-migrate`。`auto`（本机默认）允许 `prepare`、`db-prepare` 和已绑定服务启动时持锁迁移。`disabled` 由外部管理修订，禁止 `db-migrate`，显式 `db-validate` 仍检查内置修订。
- **SQLite（仅限本机单进程调试）**：显式设置 `DATABASE_TYPE=sqlite`，数据位于工作区（默认 `backend/.agent-workspace/`，可用 `AGENT_WORKSPACE_DIR` 覆盖）下的 `.storage/agent.sqlite3`。当前格式为 10，启动时只支持从格式 9 事务升级。文件损坏或不兼容时会保留原文件并阻止启动，需停服备份并移开 `.storage` 后重建空库。

### 运行与模型超时

以下变量均按秒配置（有限正数），修改后重启生效，先到的时限生效：

| 环境变量 | 默认秒数 | 计时范围 |
| --- | ---: | --- |
| `MODEL_CONNECT_TIMEOUT_SECONDS` | 10 | 建立模型连接与代理隧道 |
| `MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS` | 60 | 每次模型调用从连接就绪到首个有效增量 |
| `MODEL_STREAM_IDLE_TIMEOUT_SECONDS` | 60 | 流式输出期间相邻有效增量最大间隔 |
| `AGENT_ACCESS_TIMEOUT_SECONDS` / `AGENT_ACCESS_RECHECK_SECONDS` | 5 / 15 | 单批权限核验时限 / 活动运行与 SSE 定期复核间隔 |
| `MCP_CALL_TIMEOUT_SECONDS` / `AGENT_CONFIRMATION_TIMEOUT_SECONDS` | 20 / 120 | 单次 MCP 调用时限 / 单项操作确认等待上限 |
| `RUN_TIMEOUT_SECONDS` / `AGENT_SHUTDOWN_TIMEOUT_SECONDS` | 600 / 10 | 整次运行总时限 / 优雅停机与在途排空预算（1–60 秒） |

运行超时保留已保存正文。权限核验、等待确认和用量预算耗尽各有对应提示，可按 `run_id` 查日志中的 `stage` 与 `elapsed_ms`。系统集成策略（`AGENT_INTEGRATION_*`）见[系统集成与受控外部资源](docs/current/agent-service.md#系统集成与受控外部资源)；内置 `/mcp` 默认关闭（`AGENT_MCP_SERVICE_ENABLED=false`），按需开启见[内置 MCP Service 暴露端](docs/current/agent-service.md#内置-mcp-service-暴露端)。

### 按固定地址接入 MCP

无需 Nacos 时，复制[静态清单示例](examples/direct-tools/static-mcp.example.json)为服务根目录 `static-mcp.json`，在环境文件设置 `AGENT_STATIC_MCP_FILE=static-mcp.json` 后重启。

- 每个服务须声明 HTTP(S) 地址、传输方式（`streamable_http` 或 `sse`）、显式工具原名数组 `tools` 及在业务应用中[注册的操作规则](docs/business-agent.md#声明本地和远程工具)；`modelTools` 限定模型可调用子集，省略或 `[]` 仅业务代码可用 `run.call_mcp(...)` 调用。
- 认证头通过 `headersFromEnv` 引用 `MCP_*` 变量并配合 `credentialOrigin` 严格校验协议、主机和端口；无认证时删除这两项。静态与 Nacos 可并存，同名服务双方同时停用。本地调试 Compose 可通过附加文件只读挂载 `static-mcp.json` 到 `/service/backend/static-mcp.json`。

### 为业务 Agent 准备 Nacos MCP 配置

每个 Agent 在每个环境维护一份 Nacos JSON 配置（参考[配置模板](examples/nacos/agent-mcp.example.json)），后端通过 `nacos-sdk-python==3.2.0` 监听配置并订阅精确版本：

1. 在 Nacos **配置管理 → 配置列表**选定命名空间，创建或更新 JSON 配置（如 `public / AGENT_GROUP / agent-service-template`）。
2. 在配置中按服务声明精确版本、`tools`、`modelTools`（省略继承 `tools`，`[]` 仅业务调用）、`policies` 及按需的 `headersFromEnv` / `credentialOrigin`。
3. 在服务环境文件填写 `NACOS_NAMESPACE_ID`、`NACOS_CONFIG_GROUP`、`NACOS_MCP_POLICY_DATA_ID`（留空关闭 Nacos）及连接变量：`NACOS_BASE_URL`（如 `http://nacos.example.test:8858/nacos`，需同时放通主端口与 `+1000` gRPC 端口）、`NACOS_AUTH_MODE=password` 与 `NACOS_USERNAME` / `NACOS_PASSWORD`（仅允许匿名时显式设 `none`），以及超时变量 `NACOS_QUERY_TIMEOUT_SECONDS`（默认 5 秒）和 `MCP_DISCOVERY_TIMEOUT_SECONDS`（默认 15 秒）。

SDK 复读校验、断连容错、契约冻结与后台恢复周期等内部机制见[工具接入与结果展示](docs/current/agent-service.md#工具接入与结果展示)。

### 依赖下载源

`test-host/` 依赖源位于 [test-host/.npmrc](test-host/.npmrc)（默认 npmmirror，`npm ci` 安装）；`backend/` 依赖源位于 [backend/uv.toml](backend/uv.toml)（默认清华 PyPI，`service.* install` 安装）。换内网源时直接改对应配置，后端换源后跑 `install --refresh-lock` 更新 `uv.lock`；镜像构建单独换源可复制 [backend/build.env.example](backend/build.env.example) 为 `build.env`。

### 启动开发服务

在 `backend/` 中，Windows 用 `.\service.ps1`、Linux 用 `bash service.sh`，依赖安装在各自平台的 `.venv/`（不跨系统复用）：

| 操作 | Windows PowerShell | Linux |
| --- | --- | --- |
| 帮助 / 安装 / 预检 / 准备 | `.\service.ps1` / `install` / `check local -json` / `prepare local` | `bash service.sh` / `install` / `check local --json` / `prepare local` |
| 前台运行 / 后台启动 | `.\service.ps1 run` / `start` | `bash service.sh run` / `start` |
| 状态 / 日志跟随 / 重启 / 停止 | `.\service.ps1 status` / `logs` / `restart` / `stop` | `bash service.sh status` / `logs` / `restart` / `stop` |

`run`、`start`、`restart` 默认 `local`，可传 `test`（Linux 另支持 `production` 源码直跑与 systemd 托管，见[部署正式源码包](docs/releases/README.md#部署正式源码包)）。`start` 重复执行会复用健康进程，改配置用 `restart`；日志路径见 [backend/AGENTS.md](backend/AGENTS.md#验证与启停)，仅 `local` 开发认证下可用 `--show-model-requests` 查看运行代号、序号、阶段与计数，不输出请求正文、响应或凭据，见[生成参数与本地调试](docs/business-agent.md#生成参数与本地调试)。仓根 `dev.*` 可一键联动[研发测试宿主](docs/current/web-chat.md#研发测试宿主)，或在 `test-host/` 手动执行 `npm ci`，成功后另起一行执行 `npm run dev`（代理见 [test-host/vite.config.ts](test-host/vite.config.ts)，配置示例见 [test-host/.env.example](test-host/.env.example)）。

## HTTP API

下文以默认前缀 `/api` 为例。正式认证下，除健康探测外，助手 API 要求有效登录或用户委托（无效 401、无准入 403、越权访他人 404、核验异常 503）。[网关与认证](docs/business-agent.md#代理与鉴权)按模式配置，所有模式都禁止向浏览器开放服务间端点 `/mcp`。

| 模式 | 后端 `AGENT_API_PREFIX` | 同源代理与登录 |
| --- | --- | --- |
| 桥接 | 固定 `/api` | 将 `/api/agent/` 重写为 `/api/`，透传 `app_session_<id>_<env>`。桥接仅非生产原生回环允许 HTTP，容器禁止回环地址。 |
| 轻量 | 固定 `/api/agent` | 原样转发助手 `/api/agent/` 与应用 `/api/`。后者包括 `/api/auth/*`、`/api/admin/*` 和轻量业务路由，匿名用户可调用 `POST /api/auth/login`。 |
| 自定义 | 可配置，默认 `/api` | 按实际前缀转发，业务应用提供认证策略。 |

以下 PowerShell 示例在 `local` 的 `development` 模式演示建会话、轮询与追问。

```powershell
$api = 'http://127.0.0.1:15002/api'
function Send-Input($payload) { Invoke-RestMethod "$api/runs" -Method Post -ContentType 'application/json; charset=utf-8' -Body ($payload | ConvertTo-Json) }
$first = Send-Input @{ input = '请记住标记 A17。' }
do { Start-Sleep -Milliseconds 500; $run = Invoke-RestMethod "$api/runs/$($first.run_id)" } while ($run.status -in 'accepted','running','stopping')
$run | Select-Object status,answer,error
if ($run.status -eq 'completed') { Send-Input @{ session_id = $first.session_id; input = '刚才的标记是什么？' } }
```

| 能力 | 接口与核心行为 |
| --- | --- |
| 创建或续问 | `POST /api/runs` 传 `input` 及可选 `session_id`、`context`、`output_type`，返 202、`session_id`、`run_id`（已有活动运行返 409，非法输入或未知类型返 422）。 |
| 会话与运行查询 | `GET /api/sessions` 列本人会话；`GET /api/sessions/{sid}` 返历史、活动运行、追问起点与游标；`GET /api/runs/{rid}` 返运行详情（含 `output_type`、`answer`、`thinking`、`structured_output`、`citations`、`pending_confirmation`、`confirmations` 及带 `output_status` 的工具记录）。 |
| SSE / 确认 / 控流 | `GET /api/sessions/{sid}/events?after={cursor}`（加 `&live=1` 开启预览）；`POST /api/runs/{rid}/confirmations/{cid}` 提交 `approve`/`reject`；`POST /api/runs/{rid}/stop` 停止；`POST /api/runs/{rid}/retry`（空请求体或 `{}`，无查询参数）沿原起点、对象与输出类型重试；`DELETE /api/sessions/{sid}` 删已结束会话（204）。 |
| 知识管理与原文 | `POST /api/knowledge/check`、`GET /api/knowledge/libraries`、`POST /api/knowledge/test`（需管理授权）；`GET /api/runs/{rid}/citations/{number}/original` 实时鉴权返原文 `url`。 |
| 应用信息与探活 | `GET /api/app` 返 `viewer_key`、展示配置、工具及 `output_types`；`GET /api/health` 无须登录，返模型状态及 `resources`/`mcp_service` 就绪态（必要资源异常或排空返 503）。 |

思考策略由后端决定，提问、重试和确认传 `thinking_enabled` 返回 422。快照只含步骤元数据，获准后通过 `GET /api/runs/{rid}/thinking/{reply_id}/{block_index}?after=0&through=N` 分页读取正文。

网页通过 `X-Chat-Viewer` 回传 `viewer_key` 防换人串读（变化返 409 `viewer_changed`），普通 API 可省略。字段细节见[结构化终稿](docs/business-agent.md#结构化终稿)、[知识引用](docs/current/agent-service.md#外部知识检索与引用)、[操作确认](docs/current/agent-service.md#工具操作确认与写入恢复)与[工具结果筛选](docs/business-agent.md#分别设置模型和公开工具结果)。

### 订阅与恢复

客户端先拉取 `GET /api/sessions/{sid}` 快照，再用其 `cursor` 建立 SSE 订阅：

- **默认模式（省略 `live` 或 `live=0`）**：仅接收已保存事件，按连续 SSE ID（`{sid}:{seq}`）去重追加；断线重连优先用 `Last-Event-ID`，其次用 `after`。
- **实时模式（`live=1`）**：初始补读后收到 `stream.ready`，通过 `answer.preview` 提前展示未落盘正文，并在落盘后由 `answer.delta` 平滑覆盖（完整帧序抵消规则见[正文订阅与恢复](docs/current/agent-service.md#正文订阅与恢复)）。
- **思考步骤**　先让所有宿主和长连接识别 `thinking.started`、`thinking.delta`、`thinking.finished`，再启用写入。逐次授权的正文先提交再交付，受限时只显示状态与可得耗时。恢复与回退见[思考与模型配置](docs/current/agent-service.md#思考与模型配置)。
- **收尾与重连**：收到 `run.ended` 后重读运行终稿与会话快照；收到 `access.closed` 立即断开并停止重连；断线、收到 `reset` 或游标缺口时重取快照重新订阅，禁止自动重发提问。

## Compose 部署与检查

在 `backend/` 准备 `.env.local` 和 `.startup/targets/` 后执行[调试编排](backend/compose.yaml)。`local` 容器会将文件中的回环库地址映射为 `host.docker.internal`。首次准备 PostgreSQL 时，须在可用 TTY 中核对并批准可识别的目标，或预置按容器实际连接信息核准的目标文件（默认 `.startup/targets/local.json`）。无交互的 CI 必须预置该文件。仅前台准备任务叠加 `compose.prepare.yaml` 以写回绑定。

```sh
docker compose --env-file /dev/null -f compose.yaml build
docker compose --env-file /dev/null -f compose.yaml -f compose.prepare.yaml run --rm app .venv/bin/python -m app.startup prepare local
docker compose --env-file /dev/null -f compose.yaml up -d --wait
```

挂载自定义 TLS 根证书或芯境公钥时，设 `AGENT_CERT_DIR` 并叠加 `-f deploy/compose/compose.certificates.yaml`（容器内路径 `/run/certificates/...`）。默认将容器 `0.0.0.0:8000` 映射到宿主 `127.0.0.1:15002`。正式生产部署见[部署正式源码包](docs/releases/README.md#部署正式源码包)与[部署正式镜像](docs/releases/README.md#部署正式镜像)。

### 流式输出部署与回退

预览与在线订阅驻留进程内存，后端须**单实例、单 Uvicorn worker** 运行。反向代理转发同源 `/api/agent/` 时须关闭 SSE 缓冲与缓存，透传鉴权头或 Cookie、`X-Chat-Viewer`、`Last-Event-ID`，且空闲读超时须长于 15 秒心跳（见[代理与鉴权](docs/business-agent.md#代理与鉴权)）。

升级前核对协议与数据库兼容性并先停写备份；上线后在网络面板核对 `text/event-stream`、`stream.ready` 预览及刷新全文一致；不兼容回退须保持停写并成套恢复同时间点的数据库、工作区与程序备份（见[已有环境升级](docs/first-deployment.md#已有环境升级)）。

## 定制与验证

见[业务 Agent 开发指南](docs/business-agent.md#开发业务-agent)。默认模型工具集为空，业务从 [agent.py](backend/app/business/agent.py) 与 [prompts/manifest.yaml](backend/app/business/prompts/manifest.yaml) 开始定制，分别在 `BUSINESS.md`、`WORKFLOW.md`、`OUTPUT.md` 维护业务定义、流程与交付规范，通过 `BusinessApp.database` 声明 [BusinessSchema](backend/app/framework/db/declarations.py)。

升级默认保护 `app/business/`，其中 [backend/startup.json](backend/startup.json) 的 `upgrade.light_managed` 列出的 19 个 `app/business/light/**` 文件随模板升级。`light/ledger.py`、`light_extensions.py`、`tests/business/` 和 `frontend-module/renderers/` 仍受保护。

### 日常验证

日常开发优先运行覆盖本次改动的最小测试集，纯文档只核对内容与链接（策略见[验证范围](docs/contributing.md#验证范围)）。在 `backend/` 执行（`uv run --locked pytest` 可换为 `.\service.ps1 test` / `bash service.sh test`）：

| 验证范围 | 命令 |
| --- | --- |
| 静态导入边界 / 快速单元组 | `uv run --locked pytest -q tests/framework/fast/test_imports.py::ImportPolicy::test_dependency_matrix` / `tests/framework/fast` |
| 模板挂载升级 / 工具授权 | `uv run --locked pytest -q scripts/tests/test_lifecycle.py` / `tests/framework/test_tool_boundary.py` |
| 生成参数规则与行为 | `uv run --locked pytest -q tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py` |
| 平台脚本示例 | `uv run --locked pytest -q "tests/framework/test_service.py::test_windows_project_scripts[RepeatedStart]"`（Win） / `test_service_restart_preserves_service_until_preflight_succeeds`（Linux） |

### 完整离线测试

向 `main` 创建非纯文档 PR 前，须在 `backend/` 通过完整离线测试（第一条不加测试路径，业务挂载后只需第一条；排查并行差异用 `-n 0`）：

```sh
uv run --locked pytest -q -n 4 --dist worksteal --durations=15
uv run --locked pytest -q ../scripts/tests
```

### 专项验收

- **强制重启与恢复**：`backend/` 下运行 `uv run --locked python tests/check_restart.py`（覆盖[十六个窗口](backend/tests/check_restart.py)及[观测审计](backend/tests/support/restart_observation.py)，支持 `--window` 单选）。
- **PostgreSQL 专项**：配好 `STORE_TEST_POSTGRESQL_URL` 与 `STORE_TEST_DATABASE_TARGET_FILE` 后，在 `backend/` 设 `PYTHONPATH=tests` 运行 `uv run --locked python -m unittest -v framework.test_store_postgres framework.test_observation_postgres framework.test_business_database framework.test_storage_startup`（保留变量重跑 `check_restart.py` 验 PG 恢复）。
- **内置 MCP 双实例自环回归**：`backend/` 下运行 `uv run --locked pytest -q tests/framework/test_mcp_service_loopback.py tests/framework/test_mcp_service_server.py`。
- **真实镜像交付**：配 Docker 并设 `RUN_IMAGE_RELEASE_TEST=1` 后，在 `backend/` 运行 `python -m unittest discover -s scripts/tests -k test_real_image_delivery`（完整 Dockerfile 加设 `RUN_FULL_IMAGE_RELEASE_TEST=sqlite` 或 `1`）。
- **前端契约与浏览器回归**：`test-host/` 下执行 `npm ci`，按需跑 `npm run build`、`npm run test:contract`、`npm run test:e2e`（首次跑 Playwright 先 `npx playwright install chromium`）。
- **真实模型与生产上线**：走通真实模型 [HTTP API](#http-api) 追问并按[上线核对清单](docs/first-deployment.md#启动与核对)逐项验收。

### 复测流式输出

在 `test-host/` 构建并配置专用 PostgreSQL 测试库变量后，用可控模型复测流式提交、密集输出、多窗口矩阵与长流：

```powershell
$env:STREAM_STAGE = 'candidate'; $env:STREAM_CASES = 'pause'
npx playwright test streaming.spec.ts --max-failures=1
```

完整对照设 `STREAM_CASES='pause,dense,matrix,dense-matrix,long'`，配合 `STREAM_COUNT`（默认 100）和 `STREAM_OUTPUT` 记录样本 JSONL；复测后清除上述环境变量。
