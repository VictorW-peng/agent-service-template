# 06: 模板文档更新、宿主兼容核验与全量集成验收

Status: done

Blocked by: 05: 双轨子树挂载与三方合并升级引擎

## What to build

在完成所有结构、脚本、前端与子树升级改造的集成版本上，更新模板仓库面向开发者与业务团队的入口文档、开发指南、发布与迁移指引，实测白盒前端对话模块接入符合 `app-service-platform` 依赖基线的宿主前端并通过编译检查，最后运行完整离线 Python 测试、双端生命周期脚本验证与浏览器 E2E 验收，逐项回填规格验收清单与证据记录，为正式评审与合并到 `main` 做好准备。

## 依据与交付接口

- **规格依据**：[用户故事 1–16](../spec.md#user-stories) · [实现决策 1–6](../spec.md#implementation-decisions) · [验收清单 MS01–MS10](../spec.md#验收清单) · [Further Notes](../spec.md#further-notes)
- **设计依据**：[测试设计](../design.md#测试设计) · [待确认问题](../design.md#待确认问题)
- **交付边界**：本单仅在 `agent-service-template` 内完成集成验证与文档更新，不修改 `mcp-service-template`、`app-service-platform` 或平台主仓 `ai-agent-platform`（平台主仓文档与子模块指针留待本分支合入 `main` 后另行同步）。

## Acceptance criteria

- [x] **文档与迁移说明同步**：更新模板仓库总览、根 `AGENTS.md`（更新新测试入口与目录说明）、业务开发指南（单仓挂载、宿主前端 4 处接入点、`/api/agent` 代理与 Bearer/Cookie 鉴权配置）、发布指南（三环境、双轨交付与单仓子目录发版）及旧版 `v0.1.x` 手工迁移指引，核对仓库内文档相对链接无断链。
- [x] **MS09（宿主前端接入构建）**：在隔离临时副本中将白盒前端对话模块放入符合 `app-service-platform` 依赖基线的宿主前端目录（配置 `baseUrl`、`getAuthHeaders` 与 `resetChatIdentity`），验证 TypeScript 类型检查与生产构建通过且不引入第二套前端工程。
- [x] **全量离线回归与双端验收**：在最终集成提交上执行完整离线 Python 测试（覆盖全部后端与脚本测试）、Windows 双端生命周期脚本实测（含 `install`/`verify`/`build`/`start`/`stop`/`restart`/`clean`）、测试宿主构建/契约测试/Playwright 浏览器全量回归；Linux Shell 与容器镜像专项按实际环境实测或按协作规范记录跳过/未执行原因。
- [x] **MS01–MS10 验收汇总**：对照规格验收清单逐项记录验证版本、命令、结果与跳过原因，确保每项验收均有可追溯证据，并将工单与规格状态保持准确以提交 `/sdd-review modular-delivery-structure`。

## 集成验收记录

集成分支 `codex/modular-delivery-structure`，起点 `9286aec`。本单仅在模板仓内修改源码和文档。下述挂载演练、宿主接入、Git 标签和验证服务均在隔离副本中完成。

- **MS01、MS04、MS07**　后端路径、配置和路由证据见 [01](01-backend-self-contained-and-three-env.md) 和 [02](02-configurable-api-prefix-and-site-removal.md)。环境文件以[单文件复验](#环境配置简化复验)为准。验证默认及自定义前缀、拒绝非法前缀、业务准入、身份复核、流式回放以及未挂载前端时的 404。前端导入检查见 [04](04-whitebox-frontend-module-and-fetch-sse.md)。
- **MS02、MS03**　[05](05-subtree-mounting-and-three-way-upgrade.md) 覆盖独立仓、双轨、补挂、冲突和拒绝路径。另以 `ef3b3b3` 的完整仓库导出建立本地测试上游，创建模拟标签 v0.2.0、v0.2.1。用 `init acceptance 1.0.0 --from <本地上游> --tag v0.2.0 --frontend-dir frontend/src/modules/agent` 挂载到含业务后端的单仓，改动脚本及组件首行，上游改末尾及业务样板。运行 `upgrade v0.2.1` 和 `finish`，最终仅变更服务入口、页面组件及两份清单。业务目录、相邻工程和私有配置字节不变。首次检出与提交的行尾策略不同，产生整文件冲突，保留双方改动并暂存后完成。统一 Git 行尾设置后自动合并通过。
- **MS05、MS06、MS10**　见 [03](03-dual-track-delivery-and-lifecycle-scripts.md) 的双端七入口、校验清单、Docker 镜像与离线 Skill 实测。另在上述业务仓 `agent/` 运行 Windows 七入口，构建 `acceptance-1.0.0-production.tar.gz`，启动及重启后 `/api/agent/health` 和 `/api/chat/health` 分别读到业务版本 1.0.0 与模板基线 0.2.1。CentOS 10 WSL 在 `3d2b3ed:backend` 运行 `bash install.sh` 和 `.venv/bin/python -m pytest -q scripts/tests/test_lifecycle.py tests/framework/test_build_artifact.py`，25 项通过。
- **MS08**　[04](04-whitebox-frontend-module-and-fetch-sse.md) 记录五套测试及代理重写专项。测试宿主以 SQLite 与确定性模型驱动真实 ASGI 服务，覆盖 Cookie 和 Bearer 鉴权下的完整页、侧栏及面板。
- **MS09**　在 `app-service-platform` 提交 `4fc2dfa` 的 `python-react-template/frontend` 归档副本用 `npm ci` 和 `npm install --save-exact react-markdown@10.1.0` 补齐唯一缺少的运行依赖，复制 `42023f2:frontend-module`（`6983f5f` 修复退避后重新复制复测，结果一致） 到 `src/modules/agent`。按 `/chat/*` 懒加载入口，使用宿主 API 路径、动态 `auth.getToken()`、`resetChatIdentity` 与业务渲染器。完整管理路由下 `npm run typecheck`、TypeScript 和 Vite 生产编译均通过，后置 JS 预算检查失败（1,389,812 B，原上限 1,300,000 B，接入前 1,240,713 B）。仅在副本移除系统管理路由后，以相同锁文件、原始预算复跑 `npm run typecheck` 和 `npm run build` 均通过（1,021,912 B）。两种场景均为同一宿主工程。保留完整管理页面的产品需要单独做包体评估。
- **开发自审和复测**　以 `main...b696419` 的差异自审，修复提交为 `0904b9e` 至 `b222022`。早期的挂载验证和集成回归发现订阅快照早于运行启动，合法回放的 `run.started` 先于 `stream.ready`。等到测试模型收到请求后再抓快照，校验完整就绪帧。另一次回环权限用例在 40 ms 限时内提前关闭，单独复测通过，未改动该用例。Playwright 首次回归有 1 项 Markdown 计时断言失败。在打开页面前接管时钟，受控慢渲染复测 3 次通过，阅读交互组 14 项通过。
- **Windows 与 Linux 复核**　对挂载目录更新就绪帧测试后设置 `PYTEST_ADDOPTS="-n 4 --dist worksteal --durations=15"` 运行 `windows/verify.ps1`，759 项及 384 个子测试通过，9 项条件跳过。更新 Win32 字段名后核对 7 个结构的大小与字段偏移未变，实际重新启动、探活与停止成功。WSL 在 `39547a5` 验证同端口其他服务返回 200 时启动失败且没有遗留 PID，然后重新启动、重复启动、切换前缀、重启和停机均符合预期。环境与打包测试 36 项通过。于 `b222022` 复跑 [03](03-dual-track-delivery-and-lifecycle-scripts.md) 单镜像 SQLite 真实验收通过。
- **重启专项**　在 `4209087` 的 `backend/` 设置 `AGENT_API_PREFIX=/api/agent`，运行 `uv run --locked python tests/check_restart.py --window accepted`，SQLite 两次重启通过。仅修改专项的运行环境，不涉及持久化行为，未扩展到其他时间窗口。
- **文档核验**　现行指南 469 个相对链接和 Markdown 标题锚点通过。另检查仓库 Markdown 文件路径，旧规格和验收记录失效的源码引用改指可追溯的版本，核对 Git 中对应文件均存在。只修改引用目标，原有验收结论保留。
- **最终离线回归**　在 `b222022` 导出的 `backend/` 运行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`，退出码 0。761 项及 384 个子测试通过，4 条警告，9 项条件跳过（7 项 PostgreSQL、1 项 Windows 创建符号链接权限不足、1 项独立镜像验收）。符号链接与镜像用例另在 Linux 验证。模板仓根发布套件 `uv run --locked pytest -q ../scripts/tests` 通过 6 项，复用 `3d2b3ed` 结果，仓根 `scripts/` 此后无改动。
- **最终浏览器回归**　在 `39547a5` 的测试宿主与前端模块运行 `npm ci --prefer-offline --no-audit --no-fund` 后依次运行 `npm run test:contract` 与 `npm run test:e2e`，两项都包含 `npm run build`。契约 43 项、端到端 41 项全通过。验证副本的 `.env.test.local` 特意含冲突环境名，联调服务未读取该文件。后续提交仅改后端发布脚本与 Windows 字段，未影响浏览器服务。测试宿主存在单块 JS 大于 500 kB 的构建提示。
- **未执行**　未指定 PostgreSQL 专项实例和真实模型，本次采用 SQLite 和确定性模型。未执行外部仓库写入、真实发布、平台主仓同步或正式评审。规格状态按仓库约定留待合入目标分支并完成文档同步后更新。

### 目录复核与补验

`2c1618c` 及其 Git 测试隔离修复补齐设计第 1 节中的业务迁移、业务测试和 Windows 脚本测试目录。保留 `app/db/errors.py` 供已发布的 `0003_run_context` 导入。

- [x] **MS01、MS02**　在本地临时 Git 上游为当前提交创建测试标签，分别执行 `init --dir .` 和 `init --frontend-dir frontend/src/modules/agent`。逐文件比对 Git 子树与应用清单，独立后端 217 个文件，双轨挂载 246 个文件。均未包含测试宿主、仓根文件和本机覆盖配置。
- [x] **MS01、MS04、MS05**　在 `backend/` 执行 `uv run --locked pytest -p no:cacheprovider -q tests/framework/fast/test_imports.py tests/framework/fast/test_environment.py tests/framework/test_build_artifact.py tests/framework/test_store_migrations.py scripts/tests/test_lifecycle.py ../scripts/tests/test_release_template.py`。首次组合执行受调用环境的 Git 配置影响，复用隔离夹具后 74 项测试、36 项子测试通过。Windows 测试在服务目录外启动，核对解释器环境与进程记录路径。
- [x] **测试宿主**　在 `test-host/` 运行 `npm run build` 通过，仍有单块 JS 大于 500 kB 的提示。用 Vite 的 `resolveConfig` 验证本机页面端口、代理目标、进程变量优先和越界端口拒绝。此次未改页面、协议或服务实现，未重复浏览器全量和镜像专项。

### 环境配置简化复验

版本 `f4816b1`，含 `c33d7c3` 的单文件迁移。以下命令从 `backend/` 运行，测试关闭字节码写入和 pytest 缓存。

- [x] **MS03、MS04**　`git ls-files ".env*"` 仅返回 `.env.example`，`git check-ignore .env.local .env.test .env.production` 覆盖全部私有文件。对比迁移前后的有效配置，38 个生效字段一致。环境由进程选择，未沿用已废弃的空字段。删除旧覆盖文件后，`uv run --locked python -m scripts.listener` 仍解析出本机监听地址、端口与健康检查路径。
- [x] **MS05、MS06**　源码包只收录环境示例，镜像构建上下文排除环境文件。验证构建拒绝示例缺键或凭据非空、私有文件不会污染构建，以及启动探测可以只使用进程变量。通过 `bash -n scripts/common.sh`，未重启实际服务。
- [x] **仓根检查**　`uv run --locked pytest -q -p no:cacheprovider ../scripts/tests/test_release_template.py` 通过 7 项，覆盖实际 Git 文件清单及发版流程。
- [x] **离线回归**　设置 `UV_OFFLINE=1` 和 `PYTHONDONTWRITEBYTECODE=1` 后运行 `uv run --locked pytest -p no:cacheprovider -q -n 4 --dist worksteal --durations=15 --tb=short`，768 项和 384 个子测试通过。4 条警告来自 Nacos SDK 使用已弃用的 Pydantic 配置。未启用 PostgreSQL 测试库和 Docker 镜像专项，分别跳过 7 项和 1 项。Windows 缺少符号链接创建权限，跳过 1 项。此次未改动前端或模型协议，未重跑浏览器及真实模型专项。

### 首轮评审修复与专项复验

代码版本 `946db66`，评审基线 `faa8306`。以下测试在 `backend/` 或该提交的独立后端副本中执行，未使用本机私有配置。

- [x] **R01 · Windows 重复启动**　`uv run --locked pytest -p no:cacheprovider -q tests/framework/test_build_artifact.py` 通过 17 项。回归脚本覆盖监听地址从通配地址变为回环地址、端口变化、前缀大小写变化、旧记录缺少监听信息和配置不变的重复启动。Windows PowerShell 5.1 和 PowerShell 7 均通过。
- [x] **R02 · 升级保护范围**　`uv run --locked pytest -p no:cacheprovider -q scripts/tests/test_lifecycle.py` 通过 13 项。新增用例在旧实现中复现了依赖目录误枚举。修复后 Git 仅递归枚举业务、业务测试与渲染器目录，单独核对挂载根级清单与私有文件，仍保护未跟踪和被忽略的业务文件，并拒绝上游嵌套私有文件。
- [x] **完整离线回归**　设置 `UV_OFFLINE=1`、`PYTHONDONTWRITEBYTECODE=1`、`PYTEST_ADDOPTS=-p no:cacheprovider`，运行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`，770 项和 384 个子测试通过，4 条 Nacos SDK 的 Pydantic 弃用警告。跳过 7 项需专用 PostgreSQL 实例的测试、1 项 Windows 无权限创建符号链接的测试及 1 项单独运行的 Docker 专项。另运行 `uv run --locked pytest -q ../scripts/tests`，7 项通过。
- [x] **MS05 · Windows**　隔离副本执行 `windows/install.ps1` 后，用进程变量配置回环地址、临时端口及 `/api/agent`，无环境文件时 `windows/start.ps1 local` 探活返回 200。重复启动保留 PID，分别修改端口或前缀后再启动均被拒绝并提示 `restart`，原服务仍可用。移除上述进程配置，仅用 `.env.local` 设置新端口和 `/api/chat`，执行 `windows/restart.ps1 local` 后 PID 更换、原端口关闭、新路径探活返回 200。执行 `windows/stop.ps1` 后进程记录清除、端口关闭。
- [x] **MS05 · Linux**　在 CentOS 10 WSL 解出 `git -c core.autocrlf=false archive 946db66:backend` 的源码。旧本地镜像缺少 APScheduler，改用本提交 Dockerfile 的 `dependencies` 阶段提供 Python 3.13.18 和运行依赖，135 个包的版本均与 `uv.lock` 匹配。在 WSL 中直接执行 `bash start.sh local`、`bash restart.sh local`、`bash stop.sh`。与 Windows 相同的无文件启动、重复启动、变更拒绝、切换至单文件配置、双路径探活和停机检查均通过。双端使用隔离的 SQLite 工作区。
- [x] **MS06 · 真实单后端镜像与 Compose**　在上述 LF 源码副本设置 `AGENT_DOCKER_WSL=1`、`RUN_IMAGE_RELEASE_TEST=1`、`RUN_FULL_IMAGE_RELEASE_TEST=sqlite`，不设置 `TEST_IMAGE_REGISTRY`。修正按模块执行时测试辅助模块的导入路径后，运行 `python -B -m unittest scripts.tests.test_release.ImageRelease.test_real_image_delivery`，1 项通过。首次构建遇到 Docker 代理拒绝连接，重新安装依赖时包索引超时。复用上次验收的本地 Python 基础镜像与匹配的构建缓存，未修改 Dockerfile 或代理设置。验证生产默认值、重复发布、镜像导出与重新加载、Compose 读取 `.env.local`、`/api/agent/health` 返回 200，以及重启后恢复 SQLite 会话并继续对话。未推送镜像，临时容器、网络、卷和镜像标签均已清理。
- [x] **R03 · 文档和宿主限制**　设计同步启停检查与升级扫描范围，移除未填写的元数据。前端与宿主接入未变，沿用上文 MS08、MS09 结果。完整管理路由的宿主 JS 总量 1,389,812 B 超过 1,300,000 B 预算，测试宿主仍有单块 JS 超过 500 kB 的提示。宿主拆包与预算调整不在本仓交付范围。本次未重跑浏览器或真实模型专项。

#### 修复自审

对比 `git diff faa8306...946db66`。Standards 轴未发现规范违例，记录 1 项可读性建议，后续调整 Windows 启动接口时可将连续的监听参数改为具名传递。Spec 轴未发现 R01、R02 遗漏或范围扩大。以上为开发自审，修复仍待设计方复验。

## Standards

对比 `git diff main...b696419`，基线为 `9286aec`。以下为开发自审，不替代正式评审。

- **用例编写约定。** README 和现行索引仍只写 unittest，但基线已存在 pytest 函数式用例，本次配置、前缀、构建、容器、升级和模板发布测试也用了函数式用例。已注明两种形式及统一的 pytest 收集方式，保留原有 unittest。
- **重启专项。** `check_restart.py` 继承自定义前缀后仍请求 `/api`，现将场景子进程固定到相同前缀。
- **重复校验。** 服务发布与挂载工具重复解析应用名和版本。复用挂载脚本的校验函数。
- **进程结构字段。** `windows/process-job.cs` 中 `a,b,c` 等占位字段不利于核对原生布局，按 Win32 字段命名。

## Spec

- **MS04**　浏览器联调直接起 Uvicorn，不经过 pytest 夹具，可能读取本机 `.env.test.local`。在 Playwright 服务进程显式关闭环境文件自动加载。
- **MS05**　Linux 启动脚本可能把占用端口的其他服务响应当成新进程就绪。用返回 200 的本地 HTTP 服务在修复前复现。
- **MS08**　收到 `stream.ready` 后立即掉线会反复从 1 秒重试。就绪通知本身不代表数据取得进展。
- **MS10 条件风险**　若旧布局已有 `stable` 分支，发布脚本无法在其提交下读取 `backend/template.json`。对本仓库运行 `git ls-remote --heads --tags origin stable 'refs/tags/v0.*'` 没有返回匹配引用。保留设计指定的单一声明路径，不增加未经证实的兼容分支。未对远端做写操作。

自审共记录 4 项规范问题和 4 项规格问题（含 1 项条件风险）。主要影响分别为重启专项受环境干扰，以及端口冲突时误报就绪。
