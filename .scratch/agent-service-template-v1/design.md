# Agent 服务模板首版设计

本设计对应[首版需求规格](spec.md)。

首版交付一个可运行的通用 Agent。开发者配置模型后即可通过独立页面或 HTTP API 提问。首版用“现在的 UTC 时间是多少？”验证模型能调用本地工具并据实作答。业务团队可在分支上替换提示词、工具和页面，也可直接将本目录拆为独立仓库。模板的文档、依赖和启动所需的文件都随源码交付。

## 开发环境与工程结构

| 范围 | 工程基线 |
| --- | --- |
| 后端 | Python 3.13、uv、FastAPI、Uvicorn、AgentScope 2.0.12。依赖锁定在 `backend/uv.lock`。 |
| 前端 | React 19.2.5、Ant Design 6.3.6、TypeScript 6.0.3、Vite 8.2.1。与 Overlay Analysis、deep-agents 的 assistant-web、app-service-platform 的 React 模板对齐。使用 Node.js 24 和 npm 11，以 `package-lock.json` 锁定依赖。 |
| 开发与部署 | 本机分别启动后端和 Vite 开发服务。Vite 将 `/api` 转发到后端。Linux 上通过 Compose 启动静态页面服务和后端，沿用相同的同源 API 路径。 |

开发命令和部署路径均相对于模板自身。

```text
agent-service-template/
├── backend/
│   ├── app/
│   │   ├── main.py         # HTTP 入口、健康检查和请求校验
│   │   ├── agent.py        # 装配模型、通用提示词和工具，执行一次运行
│   │   ├── settings.py     # 加载和校验后端配置
│   │   └── tools/          # 随应用交付的本地工具
│   ├── tests/
│   ├── pyproject.toml      # Python 依赖、应用标识和版本；tool.agentos 声明所需资源
│   ├── uv.lock
│   └── Dockerfile
├── frontend/
│   ├── src/                # 提问页面、请求状态和响应事件处理
│   ├── package.json
│   ├── package-lock.json
│   └── Dockerfile
├── compose.yaml            # 页面服务和 Agent 后端
├── .env.example            # 配置项说明和示例值
├── docs/                   # 模板设计、术语与决策
└── README.md               # 配置、启动、示例请求和验收步骤
```

## 模型配置

后端使用 AgentScope 的 `OpenAIChatModel` 访问 OpenAI 兼容的 Chat Completions 接口。LiteLLM、团队自建网关及本机兼容服务均可通过同一组配置接入。端点应支持流式响应；要运行工具示例，端点和所选模型还需支持工具调用。[AgentScope 2.0.12 模型适配器](https://github.com/agentscope-ai/agentscope/blob/v2.0.12/src/agentscope/model/_openai_chat/_model.py)

| 后端环境变量 | 用途 |
| --- | --- |
| `OPENAI_BASE_URL` | 服务公布的 API 基础地址，例如 `http://127.0.0.1:8001/v1`。客户端在其后拼接 `chat/completions`。容器部署时填写后端容器可达的地址。 |
| `OPENAI_API_KEY` | 当前应用访问该端点的凭据，从本机环境或部署密钥注入。 |
| `OPENAI_MODEL` | 端点接受的模型名或部署别名，原样传给模型服务。 |

前端只访问模板后端。示例配置仅列配置项；真实密钥保留在后端环境中。

## 一次提问怎样运行

1. 页面或 API 调用方把消息列表提交给 `POST /api/runs`。列表从用户消息开始，用户和助手消息交替，最后一条为新问题。后端校验输入并分配运行 ID，每次请求创建独立的 Agent 上下文。页面在追问时携带最近 20 个已完成的问答，刷新或新建对话会清空历史。失败或中断的运行不参与后续上下文。
2. 后端在本进程内执行 AgentScope 循环，向配置的模型端点发送问题。模型可直接回答，也可调用 `get_current_time` 获取 UTC 时间。后端把工具结果交回模型，再返回最终回答。开发者可在 `app/tools/` 定义业务工具，并在 Agent 装配处注册。
3. 同一接口按调用方的 `Accept` 返回结果。页面使用 `text/event-stream` 展示回答增量和工具输出。系统客户端可使用 `application/json` 取得最终回答、工具记录及运行 ID。两种响应格式共用一次运行的执行逻辑。
4. 请求格式错误返回 422，缺少模型配置返回 503。模型流逐次检查 Chat Completions 的 `finish_reason`。正常回答以 `stop` 结束，工具请求以 `tool_calls` 结束。流提前关闭、达到输出长度上限或被内容过滤时，JSON 客户端收到 502，已开始的事件流通过 `error` 结束。页面保留已显示的文本，仅把成功完成的问答带入后续上下文。
5. `GET /api/health` 返回应用标识、版本及服务状态。这个接口用于核对实际启动的应用，模型和工具的可用性通过一次实际提问验证。

用户输入每条最多 16,000 字符。助手历史允许原样回传服务已生成的回答，页面保留最近 20 轮已完成问答。运行失败时，后端记录运行 ID 和错误类别，运维人员可用客户端收到的 ID 搜索日志。模型凭据仅留在后端。

## 首版怎么验收

| 检查 | 通过条件 |
| --- | --- |
| 独立启动 | 将模板复制到独立目录，按 README 配置环境，前后端分别启动；从页面能访问后端。 |
| 模型与工具 | 填写三项模型配置。普通提问可得到文本回答；分别从页面和 API 询问当前 UTC 时间，核对每次回答与对应运行的工具结果。 |
| 失败反馈 | 输入无效时 API 返回参数错误；模型调用失败时页面结束等待，给出可定位的错误和运行 ID。 |
| Compose 部署 | 在获准的 Linux 测试机从工程启动两项服务，经部署入口重复提问，核对健康接口的版本和本次部署的版本。 |

模型联调使用开发者指定的服务。模板独立验收所需的外部依赖为模型端点；资源注册、跨重启会话恢复和应用登记按后续平台里程碑接入。
