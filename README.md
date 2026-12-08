# agent-service-template

通用 Agent 服务的起始工程。业务团队通过 GitHub **Use this template** 从最新正式版创建独立仓库。前后端分开开发，部署时页面和 API 共用同一镜像。

参阅[已有功能清单](docs/feature-catalog.md)、[规划功能清单](docs/planned-features.md)和[逐版发布说明](docs/releases/notes/)。业务项目初始化、升级及镜像交付见[发布指南](docs/releases/README.md)。开发与验收按[SDD开发流程](docs/sdd-workflow.md)进行，提交和合并 PR 见[模板协作说明](docs/contributing.md)。

## 本机启动

准备 Python 3.13、uv、Node.js 24 和 npm 11。从本目录复制 `.env.example` 为 `.env`，填写模型服务的三个参数。环境中同名变量优先，修改后重启后端。

```dotenv
OPENAI_BASE_URL=http://127.0.0.1:8001/v1
OPENAI_MODEL=your-model-name
OPENAI_API_KEY=your-api-key
```

地址填写端点提供的 API 基础路径。模型服务需支持 Chat Completions 流式响应及工具调用。仅启动页面、查看健康状态或运行自测时可以不配置模型。

### 依赖下载源

| 目录 | 项目配置 | 默认源 | 本机安装 |
| --- | --- | --- | --- |
| `frontend/` | [.npmrc](frontend/.npmrc) 中的 `registry` | npmmirror | `npm install`；按锁文件安装用 `npm ci` |
| `backend/` | [uv.toml](backend/uv.toml) 中默认索引的 `url` | 清华 PyPI | `uv sync`；校验锁文件用 `uv sync --locked` |

切换内网源时，直接编辑对应配置文件中的 URL。后端首次换源后在 `backend/` 执行 `uv sync`，让 uv 更新 `uv.lock` 中的索引和下载地址。团队共用该源时，将配置和核对过的锁文件一并提交。

Compose 和发布脚本默认使用上述配置。仅需为构建机换源时，复制根目录的 [build.env.example](build.env.example) 为 `build.env`，取消所需配置项的注释并填写地址。构建时同名环境变量优先于 `build.env`。

### 启动开发服务

在第一个终端从仓库根目录安装依赖并启动后端。

```sh
cd backend
uv sync
uv run --locked uvicorn app.main:app --port 8000
```

在第二个终端从同一目录安装依赖并启动前端。

```sh
cd frontend
npm install
npm run dev
```

打开终端显示的页面（通常是 `http://localhost:5173`）。点击「查询当前 UTC 时间」，展开工具调用，将模型给出的时间与工具的实际返回值核对。接着提问可引用上一轮回答。刷新或点击「新对话」后重新开始。

## HTTP API

从 PowerShell 运行以下示例可通过 JSON 直接调用同一后端。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
$body = @{ messages = @(@{ role = 'user'; content = '现在的 UTC 时间是多少？' }) } | ConvertTo-Json -Depth 4
Invoke-RestMethod http://127.0.0.1:8000/api/runs -Method Post -ContentType 'application/json; charset=utf-8' -Body $body
```

`GET /api/health` 返回应用名、版本及模型配置状态。`POST /api/runs` 默认返回 `answer`、`tools` 和 `run_id`。追问时依次传入上一轮用户消息、助手回答和新问题。指定 `Accept: text/event-stream` 可接收文本增量、工具事件及终止事件。

## Compose 部署与检查

从模板根目录执行 `docker compose up --build -d`。默认入口为 `http://127.0.0.1:8080`，通过该入口的 `/api/health` 可查后端版本。在测试主机需要对指定网络开放时设置 `BIND_ADDRESS` 和 `PORT`。容器中的 `OPENAI_BASE_URL` 应指向后端容器可以访问的模型地址。

安装依赖后，后端离线回归在 `backend/` 执行 `uv run --no-sync python -m unittest discover -s tests`。测试使用固定的协议响应验证 Agent 循环和本地工具。前端在 `frontend/` 执行 `npm run build` 检查类型并构建静态文件。

浏览器回归在 `frontend/` 执行 `npm run test:e2e`。首次运行先安装项目锁定版本对应的 Chromium（`npx playwright install chromium`）。回归通过本机 18741 端口临时启动真实后端和确定性模型端点，验证增量可见、追问、刷新与新对话隔离、截断失败和工具结果。测试使用单独的模型配置。

失败时可用页面或 API 返回的运行 ID 查后端日志。若看到「模型回答未完整结束」，可检查上游是否送达正常结束原因，或是否触发了输出上限、内容过滤。

业务派生工程可从 `backend/app/agent.py` 修改提示词和登记工具，在 `frontend/src/` 调整页面。工程结构、模型配置及验收要求见[首版设计](.scratch/agent-service-template-v1/design.md)。领域用语见[术语表](docs/GLOSSARY.md)。
