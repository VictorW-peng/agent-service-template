# 评审记录

## 评审摘要

- 当前轮次　2 / 3（无追加轮次）
- 本次操作　增量复审
- 评审结论　**正式评审通过**（适用版本：`codex/modular-delivery-structure` @ `43cc3f8`，代码版本 `946db66`）
- 未解决阻塞项　0 项（待复验 0 项）
- 非阻塞建议　0 项待处理（R01、R02、R03 均已修复并复验通过；完整管理路由宿主 JS 预算与测试宿主单块 JS 提示已留作外部宿主侧说明）
- 必要验收　10 / 10 项（MS01–MS10 均已覆盖；明确取消项 0 项；失败项 0 项；证据缺口 0 项）
- 下一步　结束评审。按仓库协作流程准备 PR 合入目标分支 `main`，合入后运行 `/doc-sync modular-delivery-structure` 收尾。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P2 改进建议 | 已通过 | 对比 `backend/windows/common.ps1` 的 `Start-OwnedService` 与 `backend/scripts/common.sh` 的 `start_service`：Linux 在同环境重复 `start` 时会校验 `AGENT_TEMPLATE_MANAGED_LISTENER`，端口或 `AGENT_API_PREFIX` 变更时提示改用 `restart`；Windows 当前仅校验 `projectName` 与 `environment`，配置变更后直接返回“already running”。 | 仅影响 Windows 开发者在修改端口或前缀后误用 `start` 时的提示体验，不影响功能正确性与 `restart` 语义。 | 可选：在 Windows 进程状态记录中增加监听地址/健康地址比对并补充脚本测试。 |
| R02 | P2 改进建议 | 已通过 | `backend/scripts/template.py` 的 `protected_snapshot()` 使用 `git ls-files -coz -- <mount>`（未排除 `.venv*` 等忽略目录），且 `MountSpec.private_environment()` 按路径任意分段匹配 `.env.*`。当业务挂载目录内已安装大型 `.venv/` / `.venv-windows/` 时会遍历并过滤其下全部文件，若第三方包偶然包含 `.env.*` 样例也会被纳入哈希快照。 | 仅影响大型本地环境下的升级耗时与快照匹配精度，合并期间 `.venv*` 不会被修改，不影响升级不变式与正确性。 | 可选：后续优化为仅扫描受保护目录、根级 `application.json` 与根级 `.env*`。 |
| R03 | P2 改进建议 | 已通过 | `spec.md` 第 119 行集成验收摘要仍标注 `b222022`（未反映后续 `2c1618c`、`c33d7c3`、`f4816b1`、`faa8306`）；`design.md` 顶部 `评审人` 与 `预计工时` 仍为 `待填`；工单 06 记录 `app-service-platform` 完整管理路由接入后 JS 总包体（1,389,812 B）超出原 1,300,000 B 预算，测试宿主存在单块 JS > 500 kB 提示。 | 文档版本号与实际验收记录存在小幅滞后；包体预算属于宿主侧按需拆包决策，不阻塞本模板改造。 | 补齐验收证据或执行 `/doc-sync` 时同步刷新 `spec.md` 摘要版本号即可。 |

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本
  - 目标分支：`main`
  - 共同祖先：`9286aec0dee329b9a275499f37bd67d52b63fb34`
  - 实施分支与提交：`codex/modular-delivery-structure` @ `faa8306ce73798318a6a8f7d918ebaa51d474c4e`（共 33 个提交，191 个文件变更，`+5584 / -2187`）
  - 工作区状态：`git status --short` 与 `git diff HEAD` 均为空（干净工作区，无未提交改动或未跟踪文件）
- 检查范围与证据
  - **需求与设计对照**：通读 [spec.md](spec.md)、[design.md](design.md)、[ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md)、[ADR 0022](../../docs/adr/0022-single-service-delivery-and-runtime-contract.md) 及工单 [01](issues/01-backend-self-contained-and-three-env.md)–[06](issues/06-docs-host-compat-and-full-acceptance.md)。已核实 `c33d7c3`/`f4816b1`（单文件私有配置 + 唯一 `.env.example`）与 `faa8306`（移除 `examples/clock.py`、明确仓外管理本地 Skill）均已同步更新规格、设计、ADR 与用户指南，未见未授权偏离。
  - **核心路径与代码质量核查**：
    - 模块 A（配置与路径）：核对 `backend/app/framework/config/{paths.py,environment.py,settings.py}`、`backend/.env.example`、`backend/tests/conftest.py`、`backend/app/serve.py`、`backend/app/bootstrap.py`。`ROOT = APP.parent`、`backend/template.json` 单一真源、38 个必填配置键及中文用途/单位/敏感性/空凭据校验、进程优先单文件加载、`test`/`production` 禁止 `development` 身份均符合设计与安全边界。
    - 模块 B（路由前缀与站点清理）：核对 `backend/app/framework/api/{app.py,access.py,runs.py}` 与 `backend/tests/{browser_service.py,check_restart.py}`。`api_prefix` 通过装配参数统一注入，`DEPENDENCIES["api"]` 未扩张，`site.py` 与 `AGENT_SITE` 已彻底移除，`{api_prefix}/business` 正确区分应用准入与 Agent 准入。
    - 模块 C（子树挂载与双轨三方合并）：核对 `backend/scripts/template.py` 与 `backend/scripts/tests/test_lifecycle.py`。单次 `git merge-recursive --no-renames` 原子合并内核、路径穿越/重叠/大小写/符号链接/junction/旧版 `v0.1.x` 防护、升级前后受保护目录字节级快照与挂载外 `git diff --raw` 校验均完备。
    - 模块 D（双轨交付与双端脚本）：核对 `backend/scripts/{build_artifact.py,release.py,package_skill.py,package_sources.py,listener.py,common.sh}`、`backend/{Dockerfile,.dockerignore,compose.yaml,AGENTS.md,*.sh}`、`backend/windows/{common.ps1,project.ps1,start.ps1,clean.ps1,worker.ps1}` 与仓根 `scripts/release_template.py`。源码包白名单、LF 行尾与 `MANIFEST.sha256` 完整；单后端容器与 `git archive` 排除 `.env*` 正确；双端 7 入口、进程身份守卫与拒绝 `start production` 落地一致；`backend/AGENTS.md` 不含 `.scratch/` 或 SDD 流程规则。
    - 模块 E & F（白盒前端模块与测试宿主）：核对 `frontend-module/{index.ts,style.css,core/{index.ts,transport.ts,api.ts,provider.tsx,types.ts,hooks/useSession.ts},components/{ChatPage.tsx,ChatDrawer.tsx,ChatPanel.tsx,ChatAccess.tsx},renderers/index.ts}` 与 `test-host/{vite.config.ts,playwright.config.ts,scripts/check-imports.mjs,src/Host.tsx}`。`fetch` 流式 SSE 完整实现跨块 UTF-8/CRLF 解析、401/403/409 即时熔断、退避保留修复与 `X-Chat-Viewer` 透传；静态导入检查强制 `core/` 零 UI/CSS/DOM/外部库依赖；样式已移除全局 `body`/`:root` 并以 `.agent-chat-root` 收敛且支持 `--app-*` 回退。
  - **本轮评审实测核验（基于 `faa8306`）**：
    - 在 `backend/` 运行 `uv run --locked pytest -p no:cacheprovider -q tests/framework/fast/test_imports.py tests/framework/fast/test_environment.py tests/framework/test_build_artifact.py ../scripts/tests/test_release_template.py`：退出码 0，51 项与 30 个子测试通过。
    - 扫描全仓 53 份 Markdown 文档（根 `*.md`、`docs/**/*.md`、`backend/*.md`、`backend/windows/*.md`、`.scratch/modular-delivery-structure/**/*.md`）相对路径链接：0 处断链。
    - 全仓 `git grep` 检查旧引用（`AGENT_SITE`、`scripts/dev.py`、`FRONTEND_IMAGE`、`.env.local.local`、`.env.test.local`、`examples/clock`）：除仓根布局防回退测试断言外无残留。
  - **验收证据匹配与缺口**：
    - `MS01`、`MS02`、`MS03`、`MS04`、`MS07`、`MS08`、`MS09`、`MS10`：已有与当前实现版本一致的完整通过记录（`MS08`/`MS09` 所涉前端模块、测试宿主与浏览器服务在 `6983f5f`/`39547a5` 后无协议与页面改动，原有契约 43 项、端到端 41 项与宿主接入编译记录持续有效；`MS02`/`MS03`/`MS04` 在 `2c1618c`–`f4816b1` 完成双轨挂载逐文件比对与单文件迁移复验；`MS01`/`MS10` 经本轮在 `faa8306` 复核通过）。
    - **缺口 1（向 `main` 提 PR 强制离线全量要求）**：最新完整离线回归记录停留在 `f4816b1`（768 passed, 384 subtests），后续 `faa8306` 修改了测试文件 `backend/tests/framework/fast/test_imports.py` 并删除 `examples/clock.py`（非纯文档提交），尚缺覆盖拟提交版本 `faa8306` 的完整离线 Python 回归记录（`uv run --locked pytest -q -n 4 --dist worksteal --durations=15` 与 `uv run --locked pytest -q ../scripts/tests`）。
    - **缺口 2（MS05 双端实机启停复验）**：`c33d7c3` 修改了 `backend/scripts/common.sh` 与 `backend/windows/project.ps1`（移除强制 `.env.<env>` 文件存在检查），`f4816b1` 复验仅做了 `bash -n scripts/common.sh` 语法检查与 `listener.py` 探测，尚未在单文件改造后的版本上实机复测 Windows/Linux 的 `start`、`restart`、`stop`（旧记录停留在 `39547a5` / `b222022`）。
    - **缺口 3（MS06 单后端容器镜像与 Compose 复验）**：`c33d7c3` 修改了 `backend/Dockerfile`、`backend/compose.yaml`、`backend/scripts/release.py` 与 `backend/scripts/tests/test_release.py`（镜像不再复制 `.env.*`、`git archive` 排除 `.env*`、Compose `env_file` 改为 `.env.${APP_ENV:-local}`），但真实 Docker 构建与 Compose 探活/重启实测（`RUN_IMAGE_RELEASE_TEST=1 RUN_FULL_IMAGE_RELEASE_TEST=sqlite`）仅停留在改造前的 `b222022`，在 `f4816b1` 跳过未重跑。
- 结论与依据　代码实现、架构边界与文档同步均符合规格、设计与 ADR 0021/0022，无 P0/P1 阻塞缺陷，仅保留 3 项非阻塞建议（R01–R03）。因拟提交版本 `faa8306` 尚缺全量离线回归记录，且单文件配置改造后受影响的 MS05 实机启停与 MS06 真实单后端镜像/Compose 专项尚未复验，判定为 **代码评审通过，验收待完成**。

<!-- 后续按时间追加。实施方按编号写修复版本、验证结果和待复验状态。设计方写复验结果和结论。证据核对与人工决策保留当前轮次，记录适用版本、决定及范围。 -->

### 首轮修复交接

实施分支 `codex/modular-delivery-structure`，代码 `946db66`，验收文档 `43cc3f8`。相对 `faa8306` 有代码变更，请同时复验修复和证据。命令、环境及跳过原因见[工单 06](issues/06-docs-host-compat-and-full-acceptance.md#首轮评审修复与专项复验)。

| 编号 | 状态 | 修复版本与实施验证 |
|---|---|---|
| R01 | 待复验 | `946db66` 保存绑定地址与健康检查 URL，监听信息变化或缺失时提示重启。脚本与打包组 17 项通过，Windows 与 CentOS 10 WSL 实机验证重复启动保留 PID、端口或前缀变化被拒绝、重启生效、停机释放端口。 |
| R02 | 待复验 | `946db66` 仅递归枚举受保护的业务目录，挂载根级清单和私有文件独立检查，上游嵌套私有文件仍拒绝。生命周期组 13 项通过，新增测试在旧实现复现依赖目录误枚举。 |
| R03 | 待复验 | `946db66` 移除设计占位项并同步规则，`43cc3f8` 更新规格摘要及工单 06。保留完整管理路由的宿主包体超预算和测试宿主大分块提示，未修改外部宿主或放宽预算。 |

- [x] 完整离线回归通过 770 项和 384 个子测试，9 项条件跳过、4 条警告。仓根脚本另通过 7 项。
- [x] MS05 双端均完成进程变量启动与切换到单个 `.env.local` 的重启测试，切换前后健康检查均返回 200。
- [x] MS06 使用本地缓存的基础镜像和锁定依赖，真实单后端构建、导出加载、Compose 探活及 SQLite 会话重启恢复通过。未推送镜像。

### 第 2 轮 · 增量复审

- 比较基准与交付版本
  - 原比较基准：`main`（共同祖先 `9286aec0dee329b9a275499f37bd67d52b63fb34`）
  - 上轮评审版本：`faa8306`
  - 本轮交付版本：`codex/modular-delivery-structure` @ `43cc3f891a3919b6d4510dc720ae959c0bdbab17`（代码提交 `946db66`，验收文档提交 `43cc3f8`；相对 `faa8306` 变更 11 个文件，`+136 / -30`；工作区除本评审记录外干净）
- 检查范围与证据
  - **增量代码审查（`git diff faa8306 HEAD`）**：
    - `R01`（`backend/windows/common.ps1`、`backend/windows/project.ps1`、`backend/windows/README.md`、`backend/windows/tests/RepeatedStart.Tests.ps1`、`backend/tests/framework/test_build_artifact.py`）：Windows `Start-OwnedService` 记录与校验 `listener = "$BindHost $HealthUrl"`，与 Linux `AGENT_TEMPLATE_MANAGED_LISTENER` 格式与大小写敏感语义一致；旧记录缺字段或监听地址/端口/前缀变更时拒绝重复启动并提示 `restart`；未见回归风险。标为**已通过**。
    - `R02`（`backend/scripts/template.py`、`backend/scripts/tests/test_lifecycle.py`）：`protected_snapshot()` 仅对受保护业务目录（`app/business`、`tests/business`、`renderers`）调用 `git ls-files -coz`，挂载根级 `application.json` 与私有环境文件经 `Path(mount.target_dir).iterdir()` 独立扫描（不遍历 `.venv*` / `node_modules/`）；同时 `validate_entry()` 仍对上游模板任意路径分段拒绝私有环境文件，安全防护未降级。新增回归用例覆盖隔离目录与大小写变体。标为**已通过**。
    - `R03`（`spec.md`、`design.md`、`issues/06-docs-host-compat-and-full-acceptance.md`）及 `backend/scripts/tests/test_release.py`（修复按模块运行 `unittest` 时的 `scripts.tests.compose_env` 导入路径）：设计占位项已清理、规格验收摘要已同步至 `946db66`、宿主管控路由包体说明保留。标为**已通过**。
  - **本轮复审实测验证（基于 `43cc3f8`）**：
    - 在 `backend/` 运行 `uv run --locked pytest -p no:cacheprovider -q scripts/tests/test_lifecycle.py scripts/tests/test_release.py tests/framework/test_build_artifact.py ../scripts/tests/test_release_template.py`：退出码 0，43 passed，1 skipped（`test_release.py:177` 独立 Docker 专项）。
    - 在 PowerShell 7 运行 `backend/windows/tests/RepeatedStart.Tests.ps1` 与 `backend/windows/tests/Project.Tests.ps1`，以及 `uv run --locked python -B -m unittest scripts.tests.test_release.ImageRelease.test_monorepo_exports_only_tagged_service_and_resumes_push`：全部通过。
    - 运行 `git diff --check faa8306 HEAD` 与 10 份更新 Markdown 文件相对链接检查：0 异常、0 断链。
  - **首轮 3 项证据缺口核验（对照工单 06 `首轮评审修复与专项复验`）**：
    1. 拟提交代码版本 `946db66` 完整离线回归：`uv run --locked pytest -q -n 4 --dist worksteal --durations=15` 通过 770 项与 384 个子测试（9 项条件跳过说明完整）+ `../scripts/tests` 通过 7 项（`43cc3f8` 仅改文档，代码与 `946db66` 一致）——**已补齐**。
    2. MS05 双端实机启停复验：Windows 与 CentOS 10 WSL 均完成无环境文件进程注入启动、重复启动保留 PID、修改端口或前缀被拒绝、切换单份 `.env.local` 重启生效及停机释放端口——**已补齐**。
    3. MS06 真实单后端镜像与 Compose 复验：在 `946db66` LF 源码副本运行 `RUN_IMAGE_RELEASE_TEST=1 RUN_FULL_IMAGE_RELEASE_TEST=sqlite`，验证生产默认、导出加载、Compose 读取 `.env.local`、`/api/agent/health` 返回 200 及 SQLite 会话重启恢复——**已补齐**。
- 结论与依据　增量修复（R01–R03）未引入回归且全部复验通过；首轮 3 项验收证据缺口已按覆盖最新代码版本 `946db66` 补齐；MS01–MS10 全部 10 项必要验收均有可追溯通过记录，无未解决阻塞项。判定为 **正式评审通过**，结束评审。
