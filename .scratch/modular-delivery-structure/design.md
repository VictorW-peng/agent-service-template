# Agent 服务模板模块化与分轨交付结构改造 设计

规格：[spec.md](spec.md) · 决策：[ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md) · [ADR 0022](../../docs/adr/0022-single-service-delivery-and-runtime-contract.md) · 术语：[GLOSSARY.md](../../docs/GLOSSARY.md)

集成验收与评审修复记录见[工单 06](issues/06-docs-host-compat-and-full-acceptance.md)。

---

## 模块与接口

本节按“目录与架构变化 → 6 个核心模块接口（采用深度模块与清晰接缝设计）→ 依赖方向与静态检查”展开，完整承接规格[实现决策 1–6](spec.md#implementation-decisions)。

### 1. 仓库目标结构与迁移对照（Before → After）

研发期保持单仓走现有 SDD；交付态按两条轨道抽取子树（`backend/` → 业务[挂载目录](../../docs/GLOSSARY.md)，`frontend-module/` → [宿主前端](../../docs/GLOSSARY.md)模块目录）。

```text
agent-service-template/                      # 模板仓库根（研发态，不整仓复制给业务）
├── backend/                                 # [交付物 A] 100% 自包含纯 Agent 后端（挂载为 <project>/agent/ 或 .）
│   ├── app/                                 #   [KEEP] main.py, serve.py, migrate.py, bootstrap.py, extensions.py
│   │   ├── framework/                       #     [MODIFY] config/environment.py(+), paths.py, settings.py, api/*, 移除 site.py
│   │   ├── db/errors.py                     #     [KEEP] 已发布迁移 0003_run_context 的异常导入入口
│   │   └── business/                        #     [KEEP][强保护] __init__.py, agent.py, prompts/, db/versions/.gitkeep
│   ├── tests/                               #   [MODIFY] framework/, business/[强保护], support/, browser_service.py, check_restart.py, conftest.py
│   ├── scripts/                             #   [PROMOTE/ADD] template.py, release.py, build_artifact.py, package_skill.py, package_sources.py, listener.py, common.sh, tests/
│   ├── windows/                             #   [ADD] common.ps1, project.ps1, worker.ps1, process-job.cs, install/verify/build/start/stop/restart/clean.ps1, README.md, tests/
│   ├── install.sh / verify.sh / build.sh / start.sh / stop.sh / restart.sh / clean.sh   # [ADD]
│   ├── .env.example                         #   [ADD] 环境配置示例，实际配置只在本机或部署端创建
│   ├── template.json                        #   [MOVE] 唯一版本真源（原仓根 template.json 迁入）
│   ├── Dockerfile / .dockerignore / build.env.example / compose.yaml                    # [MOVE+MODIFY] 单后端镜像与单服务调试参考
│   ├── pyproject.toml / uv.lock / uv.toml / .python-version / .gitignore / .gitattributes # [KEEP/MODIFY]
│   └── AGENTS.md                            #   [ADD] 精简版局部技术契约（不含 SDD .scratch/ 流程）
│
├── frontend-module/                         # [交付物 B，可选] 白盒前端对话模块（挂载为 frontend/src/modules/agent/）
│   ├── core/                                #   [EXTRACT+MODIFY] 纯 TS/React 协议与状态层（无 UI/CSS/antd/markdown）
│   │   ├── transport.ts                     #     [ADD] 统一 HTTP 请求 + fetch 流式 SSE（baseUrl, getAuthHeaders, credentials）
│   │   ├── api.ts                           #     [MODIFY] chatApi 与 getAppInfo/getHealth 走注入 transport
│   │   ├── stream.ts                        #     [KEEP] live=1 实时预览合并与游标状态机
│   │   ├── provider.tsx                     #     [MODIFY] ChatProvider, ChatGate, resetChatIdentity
│   │   ├── context.ts                       #     [KEEP] Identity, Bindings, ToolRenderers
│   │   ├── types.ts                         #     [MODIFY] ChatTransportConfig, ChatOptions(支持子路径 home), 协议类型
│   │   ├── hooks/                           #     [MODIFY] useSession.ts(改用 transport.subscribe), useConversation.ts, useChatBinding.ts, paint.ts
│   │   └── index.ts                         #     core 唯一对外出口
│   ├── components/                          #   [EXTRACT+MODIFY] 白盒 UI 层（业务可自由修改）
│   │   ├── ChatPage.tsx / ChatDrawer.tsx / ChatPanel.tsx / ChatAccess.tsx
│   │   ├── Conversation.tsx / MessageList.tsx / Answer.tsx / MessageInput.tsx
│   │   ├── Navigation.tsx / Outline.tsx / RunDetails.tsx / ToolResult.tsx
│   │   └── Icon.tsx / Modal.tsx / useCopy.ts
│   ├── renderers/                           #   [ADD][强保护] 业务自定义 ToolRenderer 注册入口（默认空数组）
│   │   └── index.ts
│   ├── style.css                            #   [MODIFY] 移除全局 body/:root，收敛作用域，优先引用 --app-* 变量并带回退值
│   └── index.ts                             #   模块唯一出口（导出 core + components + renderers）
│
├── test-host/                               # [仅研发测试，永不交付] 模拟宿主前端与 Playwright 回归套件
│   ├── package.json / package-lock.json / tsconfig.json / .npmrc / .gitignore
│   ├── index.html                           #   Vite 页面入口
│   ├── vite.config.ts                       #   配置 /api/agent -> backend 代理（支持环境变量切换前缀）
│   ├── scripts/check-imports.mjs            #   校验 frontend-module/ 与 test-host/ 单向导入边界
│   ├── playwright.config.ts / playwright.contract.config.ts
│   ├── src/                                 #   完整页壳、嵌入宿主页（Cookie 与 Bearer Token 双鉴权切换）
│   └── tests/                               #   承接原 frontend/tests/framework/ 5 套测试 + /api/agent & Bearer SSE 用例
│
├── scripts/                                 # [仅模板仓维护，不交付]
│   ├── release_template.py                  #   原 release.py 的 template 子命令拆出（校验 backend/template.json）
│   └── tests/test_release_template.py
├── examples/                                # [KEEP][不交付] direct-tools/, nacos/
├── docs/                                    # [KEEP][不交付] 架构、ADR、术语、指南
├── .scratch/                                # [KEEP][不交付] 模板自身 SDD 规格与工单
├── AGENTS.md / README.md / .gitignore       # [MODIFY][不交付] 模板仓级 SDD 规则与总览
```

后端各层的文件职责见[开发指南](../../docs/business-agent.md#后端)。`app/framework/agentscope/skills/` 实现 Skill 加载与执行。实际 Skill 包和 `enabled.json` 在仓库外管理，按需通过 `AGENT_SKILLS_DIR` 指定，与运行工作区分开。

**移除的旧文件**：根 `frontend/`（拆入 `frontend-module/` 与 `test-host/`）、根 `.env.example`（由 `backend/.env.example` 取代）、根 `scripts/dev.py`（由 `backend/*.sh` 与 `backend/windows/*.ps1` 取代）、`backend/app/framework/api/site.py`（移除生产静态站托管）。

---

### 2. 核心模块与接口设计

#### 模块 A：三环境配置与路径模块（`backend/app/framework/config/`）

将环境校验、加载优先级、服务监听与路由前缀收敛为一个纯标准库深度模块 `environment.py`，供运行时 `settings.py`、离线构建脚本 `build_artifact.py` 与启停脚本共同调用（消除多处重复解析）。

- **模块文件**：
  - `backend/app/framework/config/paths.py`
  - `backend/app/framework/config/environment.py`（新增）
  - `backend/app/framework/config/settings.py`
- **对外接口**：
  - `paths.py`：
    - `APP = Path(__file__).resolve().parents[2]`
    - `ROOT = APP.parent`（从 `APP.parent.parent` 扁平化为 `APP.parent`，研发态即 `backend/`，交付态即 `agent/` 或 `.`）
    - `TEMPLATE_FILE = ROOT / "template.json"`、`APPLICATION_FILE = ROOT / "application.json"`、`BUSINESS_ROOT = APP / "business"`
    - 移除 `ENV_FILE` 与 `site_directory()`。
  - `environment.py`：
    - `ENVIRONMENTS = ("local", "test", "production")`
    - `read_example(root: Path) -> dict[str, str]` 校验 `.env.example` 为普通 UTF-8 文件，无重复键，每项紧邻中文说明，包含单位与敏感标记。凭据值必须为空，示例采用本地开发身份且不设置 `APP_ENV`。
    - `load_environment(root: Path, environ: MutableMapping[str, str] = os.environ) -> str` 从进程选择 `APP_ENV`，默认 `local`。若设置 `PYTHON_DOTENV_DISABLED=1` 或所选文件不存在，只使用进程环境和代码默认值。否则仅解析 `.env.<环境>`，拒绝冲突的环境声明，保留进程已设置的值（包括空串）。
    - `resolve_server_listener(environ: Mapping[str, str]) -> tuple[str, int]`：解析 `SERVER_HOST`（默认 `"127.0.0.1"`）与 `SERVER_PORT`（默认 `15002`，范围 `1..65535`）。
    - `resolve_api_prefix(environ: Mapping[str, str]) -> str`：解析 `AGENT_API_PREFIX`（默认 `"/api"`；去除首尾空白，须匹配 `^/[A-Za-z0-9/_-]*[A-Za-z0-9_-]$`，禁止尾斜杠、双斜杠或空前缀）。
  - `settings.py`：
    - 启动时调用 `load_environment(ROOT)`，导出 `APP_ENV`、`TEMPLATE`、`PROJECT`、`TEMPLATE_VERSION`、`api_prefix()`、`server_listener()`；保留现有 `auth_mode()`、`service_identity()`、`missing_settings()`、`resolve_window()`、`TimeoutSettings`、`NacosSettings`。
    - `auth_mode()` 默认采用 `required`，仅在 `local` 允许显式配置 `development`。

#### 模块 B：可配置前缀的 HTTP API 与访问控制（`backend/app/framework/api/` 与 `backend/app/serve.py`）

通过依赖注入将 `api_prefix` 收敛到单一装配接缝 `build_app()`，消除分散硬编码的 `"/api"`。

- **模块文件**：
  - `backend/app/framework/api/app.py`
  - `backend/app/framework/api/access.py`
  - `backend/app/framework/api/runs.py`、`sessions.py`、`events.py`
  - `backend/app/bootstrap.py`、`backend/app/serve.py`
- **对外接口**：
  - `runs.py`、`sessions.py`、`events.py`：全部路由改为无前缀路径（`/runs`、`/runs/{rid}`、`/runs/{rid}/retry`、`/runs/{rid}/stop`、`/sessions`、`/sessions/{sid}`、`/sessions/{sid}/events`）；`register_runs(app, policy, output_type_names=(), *, prefix="/api")` 接收装配前缀。
  - `RequestAccess(app, *, api_prefix: str = "/api")`：
    - 仅拦截 `path == api_prefix or path.startswith(api_prefix + "/")`；
    - 放行 `path == f"{api_prefix}/health"`；
    - `path == f"{api_prefix}/business"` 或 `path.startswith(f"{api_prefix}/business/")` 走 `_admit(request, assistant=False)`（应用准入）；
    - 其余前缀内路径走 `require_agent(request)`（Agent 准入 + `X-Chat-Viewer` 核验）。
  - `build_app(..., api_prefix: str = "/api")`：移除 `site` 参数及 `AgentSite` 挂载；在 `api_prefix` 下统一注册 `/health`、`/app`、runs/sessions/events 路由及可选的 `business.router`（挂载到 `f"{api_prefix}/business"`）。
  - `create_app(..., api_prefix: str | None = None)`：缺省调用 `resolve_api_prefix(os.environ)`。
  - `app/serve.py`：CLI `--host` 与 `--port` 默认值取自 `resolve_server_listener(os.environ)`，保留 `--show-model-requests` 与 `AgentServer` 单 worker SSE 优雅关闭行为。

#### 模块 C：子树挂载与双轨三方合并引擎（`backend/scripts/template.py`）

- **接口方案比较（Design-It-Twice）**：
  - **方案 1（推荐）——统一 `MountSpec` 映射 + 单次全树三方合并**：把后端与可选前端统一抽象为 `MountSpec(source_prefix, target_dir, protected_rel_paths)`，将挂载范围外的 `HEAD` 条目与全部受保护条目原样注入 `old_tree` 和 `new_tree`，只运行**一次** `git merge-recursive --no-renames`。
  - **方案 2（否决）——按挂载目录分两次执行子树合并**：两次合并之间若第二次失败或冲突，工作区会处于“后端已合并、前端半成品”的割裂状态，且难以统一管理 Git 未合并索引阶段。
  - **取舍**：方案 1 具备原子性与更高局部性，单仓双轨、单仓纯后端和独立仓（`--dir .`）复用完全相同的合并内核。

- **CLI 接口**：
  - `python <template>/backend/scripts/template.py init <name> <version> --from <repo> --tag <vX.Y.Z> [--dir agent] [--frontend-dir <path>]`
    - 校验 `<name>`（小写连字符）、`<version>`（`X.Y.Z`）、`<tag>`（`vX.Y.Z`）、目标目录不存在或为空（`--dir .` 时允许仅有 `.git`），路径不得逃逸仓库根且后端与前端目录不得互相包含。
    - 获取上游 `<tag>` 提交并校验 `commit:backend/template.json == {"repository": repo, "version": number}`。
    - 分别展开 `commit:backend/` → `<dir>/` 与（若指定）`commit:frontend-module/` → `<frontend-dir>/`，写入 `<dir>/application.json`。
  - `python <dir>/scripts/template.py add-frontend --frontend-dir <path>`
    - 要求工作区干净、`application.json["frontend_dir"]` 为 `null`、目标目录不存在或为空且不与 `backend_dir` 重叠。
    - 从 `application.json["baseline"]` 记录的同版本提交展开 `commit:frontend-module/` → `<frontend-dir>/`，更新 `application.json["frontend_dir"]`。
  - `python <dir>/scripts/template.py upgrade <vX.Y.Z>`
    - 要求干净工作区、非 `main`/`stable`/detached 分支、无未完成升级记录。
    - 从同目录 `application.json` 读取 `backend_dir`、`frontend_dir`、`template` 与 `baseline`；校验目标版本严格递增且为原基线后代。
    - 合并前只递归扫描后端 `app/business/`、`tests/business/` 和前端 `renderers/`，另检查各挂载根级的 `application.json` 与私有环境文件。快照包含未跟踪和被忽略的受保护文件，跳过挂载根下的虚拟环境与依赖目录。上游模板任意层级的私有环境文件仍拒绝合入。
    - 合并后校验受保护路径的字节级快照与暂存差异完全不变，且挂载目录外任意路径的 `git diff --raw <start>` 为空。
    - 将升级挂起状态写入 `git rev-parse --git-path template-upgrade.json`。
  - `python <dir>/scripts/template.py finish`
    - 校验分支、`HEAD`、无未解决冲突（`git ls-files -u` 为空）且 `<backend_dir>/template.json` 与目标版本一致；更新 `<backend_dir>/application.json` 的 `baseline`、`git add` 并删除挂起状态文件。
  - `python <dir>/scripts/template.py project-name`（辅助只读子命令，供双端启停脚本读取当前项目名用于 PID/日志路径，对齐 `mcp-service-template`）。

#### 模块 D：后端双轨交付与双端生命周期脚本

1. **源码部署包构建器（`backend/scripts/build_artifact.py`）**：
   - 接口：`python scripts/build_artifact.py <local|test|production>`
   - 行为：调用 `environment.read_example(ROOT)` 校验示例；按白名单收集运行必需文件（`app/`、`scripts/` 中运行与运维脚本、`windows/`、`*.sh`、`.env.example`、`template.json`、可选 `application.json`、`pyproject.toml`、`uv.lock`、`uv.toml`、`.python-version`、`AGENTS.md`、`.gitignore`），严格排除 `tests/`、`scripts/tests/`、`windows/tests/`、`.venv*`、`.runtime/`、`.agent-workspace/`、私有环境文件、`dist/`、`__pycache__`；写入 `BUILD_ENV` 与 `MANIFEST.sha256`，原子生成 `dist/<name>-<version>-<env>.tar.gz` 与 `.sha256`（统一 `.sh` 为 LF 行尾）。
2. **单服务容器镜像构建与发布（`backend/Dockerfile`、`backend/scripts/release.py`、`backend/scripts/package_skill.py`、`backend/scripts/package_sources.py`）**：
   - `backend/Dockerfile`：保留 `sources`、`dependencies`、`backend` 三个 stage（彻底移除 `web` 与 `frontend` stage）；`sources` 直接读取本目录 `build.env*`、`scripts/package_sources.py`、`uv.toml`；`backend` 阶段设置 `ENV APP_ENV=production`、`COPY app app`、`COPY *.json ./`（模板与应用清单），排除所有环境文件，`CMD [".venv/bin/python", "-m", "app.serve", "--host", "0.0.0.0", "--port", "8000"]`。
   - `backend/scripts/release.py`：
     - 接口：`python scripts/release.py <tag> --registry <reg> [--push] [--output <dir>]`
     - 支持仓级标签 `vX.Y.Z` 与服务前缀标签 `<prefix>/vX.Y.Z`（从最后一段解析 `vX.Y.Z` 并与 `application.json["version"]` 比对）。
     - 自动定位脚本所在挂载目录相对仓库根的 `backend_dir`，以 `git archive --format=tar <commit>:<backend_dir>`（`backend_dir == "."` 时为 `<commit>`）排除 `.env` 和 `.env.*` 后作为构建上下文，仅构建单镜像 `{registry}/{app_name}:{version}`（带 OCI 标签与 `io.agentos.image.role=backend`），支持远端校验、幂等推送与离线导出 `{output}/{app_name}-{version}.tar.gz`。
   - `backend/scripts/package_skill.py`：将原 `ROOT / "backend/uv.toml"` 改为 `ROOT / "uv.toml"`，`ROOT` 为挂载目录根。
   - `scripts/release_template.py`（模板仓根，不交付）：承接原 `release.py template <tag> --commit <rev>`，改为校验 `commit:backend/template.json`、`commit:docs/releases/notes/{tag}.md` 与 `commit:docs/feature-catalog.md`。
3. **双端 7 入口脚本（`backend/*.sh` 与 `backend/windows/*.ps1`）**：
   - 统一入口：`install [--refresh-lock]`、`verify`、`build [local|test|production]`、`start [local|test] [--show-model-requests]`、`stop`、`restart [local|test]`、`clean`。
   - 双端重复 `start` 时核对运行环境、绑定地址和健康检查 URL（含端口及 API 前缀）。信息一致时保留原进程，监听配置变化或旧记录缺少监听信息时提示使用 `restart`。
   - 对齐 `mcp-service-template` 机制：Linux 使用 `.venv/` + `.runtime/<name>.pid` + `flock` + `setsid` + `AGENT_TEMPLATE_MANAGED_ROOT` 进程环境变量身份核验；Windows 使用 `.venv-windows/` + `.runtime/windows/service.json` + `process-job.cs` 作业对象 + 健康探针（读 `resolve_api_prefix` 的 `{prefix}/health`）。
   - `start` 仅接受 `local` / `test`（拒绝 `production`），按 `APP_ENV` 读取 `resolve_server_listener` 启动 `python -m app.serve --host <host> --port <port>`；`verify` 执行 `uv lock --check --offline` 与 `pytest -q`（覆盖 `tests` 与 `scripts/tests`）。

#### 模块 E：白盒前端对话模块（`frontend-module/`）

- **接口方案比较（Design-It-Twice）**：
  - **方案 1（推荐）——单一 `ChatTransportConfig` + 深度 `transport.ts` 接缝**：在 `<ChatProvider>` 上统一接收 `baseUrl`、`getAuthHeaders`、`credentials`，内部由 `createTransport()` 统一提供 `request()` 与 `subscribe()`（`fetch` 流式 SSE），向 `chatApi()` 与 `useSession()` 隐藏所有鉴权头注入、SSE 帧解析与 HTTP 状态识别细节。
  - **方案 2（否决）——由调用方传入自定义 `fetch` 与 `EventSource` 实例**：会把 `X-Chat-Viewer` 拼接、鉴权头刷新、401/409 状态判别和游标拼接泄漏到宿主业务代码，接口浅且破坏局部性。
  - **取舍**：方案 1 保持极小接口面，宿主接入只需在根 Provider 配 3 个可选属性即可同时打通 Cookie 与 Bearer Token。

- **对外接口**：
  - `frontend-module/core/types.ts`：
    ```ts
    export interface ChatTransportConfig {
      baseUrl?: string; // 默认 "/api"；推荐宿主配 "/api/agent" 或 `${paths.apiBaseUrl}/agent`
      getAuthHeaders?: () => Record<string, string> | Promise<Record<string, string>>;
      credentials?: RequestCredentials; // 默认 "same-origin"
    }
    export interface ChatOptions extends ChatTransportConfig {
      home?: string; // 默认 "/"；支持子路径如 "/chat" 或 "/tools/chat"
      renderers?: readonly ToolRenderer[];
    }
    ```
  - `frontend-module/core/transport.ts`（新增深度模块）：
    - `createTransport(config?: ChatTransportConfig)` 返回：
      - `request<T>(path: string, init?: RequestInit): Promise<T>`：规范化 `baseUrl`（去除尾斜杠后拼接 `/${path}`），合并 `await getAuthHeaders()` 与调用方 `headers`（调用方显式头如 `X-Chat-Viewer` 不被覆盖），应用 `credentials`。
      - `subscribe(path: string, options: { headers?: Record<string, string>; lastEventId?: string; signal: AbortSignal; onEvent: (frame: SseFrame) => void; onAuthError: (error: ApiError) => void; onError: (error: unknown) => void }): void`：使用 `fetch(..., { method: "GET", headers: { Accept: "text/event-stream", ...authHeaders, ...options.headers, ...(lastEventId ? { "Last-Event-ID": lastEventId } : {}) }, credentials, signal })` 读取 `response.body.getReader()`；非 2xx 时解析错误体并通过 `onAuthError`（401 / 403 / 409 `viewer_changed` / `access_denied` / `access_unavailable`）或 `onError` 上报；2xx 流式解码 UTF-8，遵循 WHATWG SSE 规范解析 `event:`、`data:`（多行 `\n` 拼接）、`id:`（不含 `\0`）、忽略注释行（`: heartbeat`），空行派发帧；网络中断或流意外结束触发 `onError`。
  - `frontend-module/core/provider.tsx`：
    - `<ChatProvider baseUrl={...} getAuthHeaders={...} credentials={...} renderers={...}>{children}</ChatProvider>`：内部创建并记忆 `transport`；在首次 `open()` 调用 `getAppInfo(signal)`，随后将 `transport` 传入 `chatApi(transport, app, signal, reset)`。
  - `frontend-module/core/api.ts`：
    - `chatApi(transport, app, signal, reset)` 暴露的 `subscribe(sid, cursor, handlers)` 走同一个 `transport.subscribe`，自动附加 `X-Chat-Viewer: app.viewer_key` 与 `getAuthHeaders()`。
  - `frontend-module/components/ChatPage.tsx`：
    - `home` 支持任意子路径（如 `"/chat"` 或 `"/tools/chat"`），由统一纯函数 `resolveChatRoutes(home)` 推导会话路径前缀（`home === "/"` 时为 `"/chat"`，否则为去除尾斜杠的 `home`），确保 `sessionAtLocation()` 与 `navigate()` 在子路径部署下均能正确读写 `/.../chat/{sid}`。
  - `frontend-module/style.css`：
    - 删除 `body:has(.shell)` 与 `:root` 全局规则；全部样式限定在 `.agent-chat-root` / `.shell` / `.chat-panel` / `.chat-drawer` 等模块根作用域内；语义变量统一写为 `var(--app-color-text, #182e29)`、`var(--app-color-text-secondary, #566b62)`、`var(--app-color-border, #dfe6e0)`、`var(--app-color-primary, #176551)` 等回退形式。
  - `frontend-module/renderers/index.ts`：默认导出 `export const businessToolRenderers: readonly ToolRenderer[] = [];`（业务团队在此注册自定义卡片，升级时强保护）。

#### 模块 F：研发测试宿主与静态边界检查（`test-host/`）

- `test-host/vite.config.ts`：默认代理 `/api/agent` 到后端测试端口（支持通过 `AGENT_PROXY_PREFIX` 与 `AGENT_API_PREFIX` 同时覆盖“代理去前缀重写”与“代理透传前缀”两种网关模式）。
- `test-host/src/`：提供完整页测试入口（`ChatPage`）、嵌入宿主测试入口（`ChatDrawer` + `ChatPanel` + `useChatBinding` + `resetChatIdentity`），宿主入口支持 URL 参数切换 **Cookie 鉴权模式** 与 **Bearer Token 鉴权模式**（`getAuthHeaders` 返回 `Authorization: Bearer ...`）。
- `test-host/scripts/check-imports.mjs`：扫描 `../frontend-module/` 与 `test-host/src/`，强制规则：
  - `frontend-module/core/**` **禁止**依赖 `../components/**`、`../renderers/**`、`../style.css`、`antd`、`@ant-design/*`、`react-markdown`；
  - `frontend-module/components/**` 只能依赖同层 `components/**` 与 `../core`（或其公开子入口），不能反向耦合宿主；
  - `frontend-module/renderers/**` 只能依赖 `../core`（类型）；
  - 保留禁止引用 `examples/` 的约束。

### 3. 允许的依赖方向

```mermaid
flowchart LR
    subgraph Repo["agent-service-template (研发仓)"]
        TH["test-host/ (研发专用)"] --> FM_IDX["frontend-module/index.ts"]
        FM_IDX --> FM_COMP["frontend-module/components/"]
        FM_IDX --> FM_CORE["frontend-module/core/"]
        FM_IDX --> FM_REND["frontend-module/renderers/"]
        FM_COMP --> FM_CORE
        FM_REND --> FM_CORE

        BE_ENTRY["backend/app/{main,serve,migrate}.py"] --> BE_BOOT["backend/app/bootstrap.py"]
        BE_BOOT --> BE_FW["backend/app/framework/"]
        BE_BOOT --> BE_BIZ["backend/app/business/"]
        BE_BIZ --> BE_EXT["backend/app/extensions.py"]
        BE_FW_API["framework/api/"] --> BE_FW_CFG["framework/config/environment.py"]
        BE_SCRIPTS["backend/scripts/"] --> BE_FW_CFG
        ROOT_REL["scripts/release_template.py"] -.校验.-> BE_TPL["backend/template.json"]
    end
```

- 后端继续由 `backend/tests/framework/fast/test_imports.py` 强制分层矩阵：在 `DEPENDENCIES` 中补充 `"api": ("runtime", "extensions", "config")`（若 `api` 仅通过参数接收 `api_prefix`，甚至可保持 `"api": ("runtime", "extensions")` 不变——**优先采用参数注入，保持原有 `DEPENDENCIES["api"]` 不扩张**）。
- `backend/` 内所有 Python 代码、测试和脚本严格禁止读取 `ROOT.parent`（保证交付态脱离模板仓根后 100% 可运行）。

---

## 数据结构

### 1. 模板版本声明（`backend/template.json`，唯一真源）

保持兼容现有字段结构，仅位置迁入 `backend/`：

```json
{
  "repository": "https://github.com/<org>/agent-service-template.git",
  "version": "0.2.0"
}
```

### 2. 应用清单（`<backend_dir>/application.json`）

新增 `backend_dir` 与 `frontend_dir` 两个挂载字段（均为相对仓库根的 POSIX 路径，`"."` 表示仓根，`frontend_dir` 未挂载时为 `null`）：

```json
{
  "name": "equipment-agent",
  "version": "0.1.0",
  "template": "https://github.com/<org>/agent-service-template.git",
  "created_from": { "version": "0.2.0", "commit": "<40-hex-sha>" },
  "baseline": { "version": "0.2.0", "commit": "<40-hex-sha>" },
  "backend_dir": "agent",
  "frontend_dir": "frontend/src/modules/agent"
}
```

### 3. 升级挂起状态（`.git/template-upgrade.json`）

```json
{
  "branch": "upgrade/agent-0.3.0",
  "start": "<head-commit-sha>",
  "backend_dir": "agent",
  "frontend_dir": "frontend/src/modules/agent",
  "from": { "version": "0.2.0", "commit": "<base-sha>" },
  "target": { "version": "0.3.0", "commit": "<target-sha>" }
}
```

### 4. 后端环境配置示例（`backend/.env.example`）

示例包含 38 个活动键，每项上方说明用途、单位和敏感性，所有凭据留空。`APP_ENV` 由进程指定。下表给出本地示例与测试、生产部署建议，部署端按需提供配置。容器入口固定监听 `0.0.0.0:8000`。

| 分组 | 环境变量键 | 本地示例 | 测试建议 | 生产建议 | 敏感性 |
| --- | --- | --- | --- | --- | --- |
| 运行与网络 | `SERVER_HOST` | `127.0.0.1` | `127.0.0.1` | `0.0.0.0` | 非敏感 |
| | `SERVER_PORT` | `15002` | `15002` | `8000` | 非敏感 |
| | `AGENT_API_PREFIX` | `/api` | `/api` | `/api` | 非敏感 |
| 身份与安全 | `AGENT_AUTH_MODE` | `development` | `required` | `required` | 非敏感 |
| | `AGENT_PRINCIPAL_ID` / `AGENT_ID` | 空 | 空 | 空 | 非敏感 |
| 展示配置 | `AGENT_DISPLAY_NAME` / `AGENT_WELCOME` / `AGENT_SUGGESTIONS` | 空 | 空 | 空 | 非敏感 |
| 模型接入 | `OPENAI_BASE_URL` | `http://127.0.0.1:8001/v1` | 空 | 空 | 非敏感 |
| | `OPENAI_MODEL` | 空 | 空 | 空 | 非敏感 |
| | `OPENAI_API_KEY` | 空 | 空 | 空 | **敏感** |
| | `MODEL_GENERATION_PARAMS` / `MODEL_MAX_TOKENS_FIELD` | 空 | 空 | 空 | 非敏感 |
| 窗口与超时 | `MODEL_CONTEXT_WINDOW` | `1000000` | `1000000` | `1000000` | 非敏感 |
| | `MODEL_OUTPUT_RESERVE` / `MODEL_COMPRESSION_TRIGGER_RATIO` | 空 | 空 | 空 | 非敏感 |
| | `MODEL_CONNECT_TIMEOUT_SECONDS` (10) / `MODEL_FIRST_RESPONSE_TIMEOUT_SECONDS` (60) / `MODEL_STREAM_IDLE_TIMEOUT_SECONDS` (60) / `MCP_CALL_TIMEOUT_SECONDS` (20) / `RUN_TIMEOUT_SECONDS` (600) / `AGENT_ACCESS_TIMEOUT_SECONDS` (5) / `AGENT_ACCESS_RECHECK_SECONDS` (15) | 同左 | 同左 | 同左 | 非敏感 |
| 存储与扩展 | `POSTGRESQL_DATABASE_URL` | 空 | 空 | 空 | **敏感** |
| | `AGENT_WORKSPACE_DIR` | `.agent-workspace` | `.agent-workspace` | `.agent-workspace` | 非敏感 |
| | `AGENT_STATIC_MCP_FILE` / `AGENT_SKILLS_DIR` | 空 | 空 | 空 | 非敏感 |
| Nacos MCP | `NACOS_BASE_URL` / `NACOS_NAMESPACE_ID` / `NACOS_CONFIG_GROUP` (`DEFAULT_GROUP`) / `NACOS_AUTH_MODE` / `NACOS_MCP_POLICY_DATA_ID` / `NACOS_QUERY_TIMEOUT_SECONDS` (5) / `MCP_DISCOVERY_TIMEOUT_SECONDS` (15) | 同左 | 同左 | 同左 | 非敏感 |
| | `NACOS_USERNAME` / `NACOS_PASSWORD` / `MCP_SERVICE_AUTH_VALUE` | 空 | 空 | 空 | **敏感** |

*(说明：数据库表结构与 Alembic 迁移链无任何变化；原有 `BIND_ADDRESS`、`FRONTEND_PORT`、`BACKEND_PORT`、`FRONTEND_IMAGE`、`BACKEND_IMAGE` 属于 Compose 编排变量，不再混入应用 `.env.*`，仅留于 `backend/compose.yaml` 默认值与业务仓 `deploy/` 中。)*

---

## 关键流程

### 1. 业务单仓双轨子树升级流程（`template.py upgrade` & `finish`）

```mermaid
sequenceDiagram
    participant Dev as 业务开发者
    participant CLI as agent/scripts/template.py
    participant Git as 本地 Git 仓库
    participant Up as 上游模板仓库

    Dev->>CLI: upgrade v0.3.0
    CLI->>Git: 检查干净工作区、非 main/stable 分支、无 pending 状态
    CLI->>CLI: 读取 agent/application.json (backend_dir, frontend_dir, baseline)
    CLI->>Up: fetch --no-tags baseline & target 标签，校验祖先关系与 backend/template.json
    CLI->>CLI: 校验路径安全，对受保护目录拍字节快照 (business/, tests/business/, renderers/)
    CLI->>Git: 构造 old_tree 与 new_tree = outside ∪ protected ∪ mounted_upstream
    CLI->>Git: 保存 .git/template-upgrade.json，执行 git merge-recursive --no-renames
    CLI->>CLI: 后置校验：受保护快照零变化 ∧ 挂载目录外 git diff 为空
    alt 存在框架/组件冲突
        CLI-->>Dev: 提示仅在冲突文件处解决并暂存，随后运行 finish
        Dev->>Git: 人工裁决冲突并 git add
    else 无冲突
        CLI-->>Dev: 提示审阅差异、验证并运行 finish
    end
    Dev->>CLI: finish
    CLI->>Git: 校验分支/HEAD/无未解决冲突/template.json 匹配目标版本
    CLI->>Git: 更新 agent/application.json 的 baseline、git add 并清理 pending
```

**异常与防护**：
- 如果模板包含 `<backend_dir>/application.json`、后端 `.env` 或除 `.env.example` 以外的 `.env.*`，在写入前拒绝。旧基线已跟踪私有文件时应先按发布指南手工迁移。
- 若存在未跟踪本地文件阻挡上游新增路径，合并前报错退出，不污染工作区。
- 若合并后检测到受保护快照变化或挂载目录外存在变更，立刻报错中止并不允许 `finish`。

### 2. 前端 `fetch` 流式 SSE 鉴权、合并与撤权流程

```mermaid
sequenceDiagram
    participant Host as 宿主前端 (Bearer / Cookie)
    participant Prov as ChatProvider + transport
    participant Sess as useSession + createStream
    participant API as Agent Backend (/api/agent/*)

    Host->>Prov: <ChatProvider baseUrl="/api/agent" getAuthHeaders={...} />
    Prov->>API: GET /api/agent/app (+ Authorization / Cookie)
    API-->>Prov: 200 { viewer_key, branding, tools }
    Sess->>API: GET /api/agent/sessions/{sid} (+ Authorization + X-Chat-Viewer)
    API-->>Sess: 200 Session snapshot (cursor)
    Sess->>Prov: transport.subscribe(sessions/{sid}/events?after=cursor&live=1)
    Prov->>API: fetch GET (+ Accept: text/event-stream + Authorization + X-Chat-Viewer)
    alt 鉴权失败 (401 / 403 / 409 viewer_changed)
        API-->>Prov: HTTP 401/403/409 JSON { code, detail }
        Prov-->>Sess: onAuthError -> 立即 viewer.close(reason)，不进入重连循环
    else 200 text/event-stream
        loop ReadableStream 逐块读取与 SSE 帧解析
            API-->>Prov: stream.ready / answer.preview / answer.delta / tool.* / run.ended
            Prov-->>Sess: onEvent(frame) -> createStream.accept() -> painter 按帧渲染
            opt 运行中撤权
                API-->>Prov: event: access.closed { code: "access_revoked" }
                Prov-->>Sess: 回退订阅快照、展示提示并暂停输入区
            end
        end
        opt 网络断开或流意外 EOF
            Prov-->>Sess: onError -> 撤下未确认预览，退避后先 viewer.verify() 再拉快照重连
        end
    end
```

### 3. 后端三环境配置加载与双端启动流程

1. 开发者运行 `bash ./start.sh local`（Linux）或 `.\windows\start.ps1 local`（Windows）。
2. 脚本仅允许 `local | test`（传入 `production` 返回退出码 2），获取运行态互斥锁并核对已有 PID/Job 记录无冲突。
3. 设置 `APP_ENV=<env>`，通过虚拟环境 Python 调用 `environment.load_environment(ROOT)`、`auth_mode()` 与 `resolve_server_listener(os.environ)` 提前暴露配置错误并获取监听地址、端口与 `api_prefix`。
4. 后台拉起 `python -m app.serve --host <host> --port <port>`（Linux 经 `setsid` + `AGENT_TEMPLATE_MANAGED_ROOT=<ROOT>` 写 `.runtime/<name>.pid`；Windows 经作业对象写 `.runtime/windows/service.json`），等待进程存活与 `{api_prefix}/health` 就绪探针通过后返回。
5. `stop.sh` / `windows/stop.ps1` 先校验 PID 身份标记归属当前服务目录，再向进程组/作业对象发送优雅终止信号，触发 `AgentServer.shutdown()` 预排空 SSE 连接并完成 lifespan 清理。

---

## 测试设计

沿用[规格测试决策](spec.md#testing-decisions)中的 4 条最高测试接缝，建立完整的需求追溯矩阵（覆盖全部 16 条用户故事与 `MS01–MS10`）：

| 测试接缝 | 核心测试文件与运行方式 | 覆盖行为与内部约束 | 对应验收项 |
| --- | --- | --- | --- |
| **1. Git 生命周期与发布接缝** | `backend/scripts/tests/test_lifecycle.py`、`test_package_sources.py`、`package_skill_test.py`；根 `scripts/tests/test_release_template.py`（`pytest` 离线跑） | 在临时 Git 单仓（含相邻 `frontend/`、`backend/`、`algorithm/`）与独立仓（`--dir .`）实测 `init`、`add-frontend`、`upgrade`、`finish`：目录外零变更、受保护目录零改写、框架与前端组件无冲突修改保留、同区域冲突中止与恢复、单仓子目录 `release.py`（支持 `vX.Y.Z` 与 `agent/vX.Y.Z`）以及根 `release_template.py` 校验 `backend/template.json` | MS01、MS02、MS03、MS06、MS10 |
| **2. 后端 ASGI 与环境配置接缝** | `backend/tests/framework/fast/test_environment.py`（新增）、`test_imports.py`、`test_api_prefix.py`（新增）及原全量 `backend/tests/`（`uv run --locked pytest -q -n 4 --dist worksteal`） | 校验 `.env.example` 中文注释、单位和空凭据，验证进程优先、环境单选与无文件运行；`test`/`production` 禁止 `development` 身份；验证 `/api` 与 `/api/agent` 下全部路由（含 `business.router`）、`RequestAccess` 与移除 `AgentSite` 后的 404；验证 `ROOT = APP.parent` 与导入矩阵无越界 | MS01、MS04、MS07 |
| **3. 双端脚本与源码包接缝** | `backend/tests/framework/test_build_artifact.py`（新增）、`backend/windows/tests/*.Tests.ps1`（或 Python 子进程跨平台脚本测试） | 隔离目录执行 `build_artifact.py` 与 `windows/*.ps1`（及 WSL/Linux 可用时的 `*.sh`）：校验 `dist/<name>-<ver>-<env>.tar.gz` 白名单、`MANIFEST.sha256`、排除项、LF 行尾；校验 `install`/`verify`/`start`/`stop`/`restart`/`clean`、PID 守卫与拒绝 `start production` | MS05 |
| **4. 研发测试宿主与浏览器端到端接缝** | `test-host/scripts/check-imports.mjs`、`npm run build`、`npm run test:contract`、`npm run test:e2e`（承接 `contract`、`chat`、`embedded`、`reading`、`streaming` 5 套 Playwright 测试，对接去 `AgentSite` 的 `backend/tests/browser_service.py`） | 验证 `frontend-module/core/` 零 UI/CSS 依赖；验证样式无全局 `body`/`:root` 污染且兼容 `--app-*` 与无变量回退；验证 `/api/agent` 代理与子路径 `ChatPage`；分别在 Cookie 与 Bearer Token（`getAuthHeaders`）鉴权下跑通 `fetch` SSE 预览合并、游标恢复、401/409 立即关闭、身份切换清空、撤权帧与自定义 `ToolRenderer`；验证将模块放入 `app-service-platform` 同基线宿主可编译通过 | MS01、MS08、MS09 |

### 推荐实施顺序（供 `/to-tickets` 拆单参考）

为避免目录搬迁中途破坏离线测试与构建，建议在 `feat/modular-delivery-structure` 内按 6 张依赖递进工单实施：

1. **后端自包含与三环境配置地基**：迁移 `template.json`、`paths.py` 扁平化、新增 `environment.py` 与一份 `.env.example`、更新 `settings.py` / `conftest.py` / `pyproject.toml`。
2. **后端路由前缀解耦与站点清理**：支持 `AGENT_API_PREFIX`、`RequestAccess` 参数化、移除 `site.py` 与 `AGENT_SITE`、适配 `browser_service.py` 与后端测试。
3. **后端双轨交付与双端生命周期脚本**：新增 `build_artifact.py`、Linux 7 个 `*.sh`、`windows/*.ps1`、单后端 `Dockerfile` / `compose.yaml`、迁入并改造 `backend/scripts/{release.py,package_skill.py,package_sources.py}`、拆出根 `scripts/release_template.py`、新增 `backend/AGENTS.md`、移除 `scripts/dev.py`。
4. **子树挂载与双轨三方合并引擎**：改造 `backend/scripts/template.py`（`init`、`add-frontend`、`upgrade`、`finish`、`project-name`）并补齐单仓与独立仓生命周期测试。
5. **白盒前端模块抽取与 `fetch` 流式 SSE**：拆分 `frontend/` 为 `frontend-module/`（含 `core/transport.ts`、`components/`、`renderers/`、作用域 `style.css` 与子路径 `ChatPage`）与 `test-host/`（含 `check-imports.mjs`、`/api/agent` 代理、Cookie & Bearer 双鉴权测试与 5 套 Playwright 回归）。
6. **文档、样例与整体验收**：更新模板仓 `README.md`、`AGENTS.md`、`docs/` 指南与迁移说明，运行完整离线 Python 测试、双端脚本验证与浏览器 E2E 验收（含宿主兼容检查）。

---

## 待确认问题

无未决问题。以下两项已按实现和[工单 06 验收记录](issues/06-docs-host-compat-and-full-acceptance.md#首轮评审修复与专项复验)核对。

1. **单服务容器镜像命名**　`backend/scripts/release.py` 发布 `{registry}/{app_name}:{version}`，保留 `io.agentos.image.role=backend` 标签。
2. **双端验收**　Windows 原生运行 PowerShell 脚本，CentOS 10 WSL 直接运行 Linux 脚本，单后端镜像与 Compose 在 WSL Docker 中验证。

---

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-20 | 初版技术设计定稿，完成目录迁移、6 个核心模块接口、数据结构、关键时序与 4 条测试接缝设计 | 基于 [spec.md](spec.md)、[ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md) 与 [ADR 0022](../../docs/adr/0022-single-service-delivery-and-runtime-contract.md) 展开可独立实施的技术方案 |
| 2026-12-21 | 每个环境只读取一份可选私有配置，保留进程变量优先级 | 消除本机配置的重复后缀和多层覆盖，统一原生启动与容器配置来源 |
| 2026-12-21 | R01 对齐双端重复启动检查，R02 限定升级快照范围 | 防止监听配置变更后误报启动成功，避免递归枚举虚拟环境和前端依赖 |
