# 后端脚本与 Linux 部署方案

初始调研及方案。第 1 节保留改造前的调用记录，代码链接指向调整后的实现。当前使用方式见[开发命令](../../backend/AGENTS.md#验证与启停)，最终决策见[设计](design.md)。

**建议保留一套后端源码、一个前台服务进程和两种生产交付物。** 开发者按操作系统选择开发入口。发布人员按业务标签选择源码包或镜像。现场人员只接收选定的产物、部署脚本和配置说明。普通 Linux 服务器默认采用 systemd，已有托管平台可直接运行同一前台命令。

## 1. 改造前的脚本和调用关系

仓库根目录负责模板发版。开发者看到的七个 Shell 脚本位于**后端服务根目录**，在模板仓是 `backend/`，在业务单仓通常是 `agent/`，在独立后端仓可以是 `.`。以下未写仓库前缀的路径均相对服务根目录。

### 1.1 源码开发与验证

| 操作 | Linux 现有命令 | Windows 现有命令 | 当前行为 |
| --- | --- | --- | --- |
| 安装 | `bash install.sh` | `.\windows\install.ps1` | Python 3.13、uv，安装锁定的全部依赖组，可使用另备的 `wheels/`。只有显式传入 `--refresh-lock` 才更新锁 |
| 启动 | `bash start.sh local` | `.\windows\start.ps1 local` | 后台运行，可选 `local` 或 `test`，默认 `local`。仅本地调试可加 `--show-model-requests` |
| 重启 | `bash restart.sh local` | `.\windows\restart.ps1 local` | 重新加载配置。两端都拒绝用开发脚本拉起生产服务 |
| 停止 | `bash stop.sh` | `.\windows\stop.ps1` | 先核对受管进程身份，再停止进程树 |
| 全量验证 | `bash verify.sh` | `.\windows\verify.ps1` | 检查锁文件并跑服务内的 pytest，不含仓根模板发版测试 |
| 源码打包 | `bash build.sh production` | `.\windows\build.ps1 production` | 从当前工作区生成源码归档到 `dist/`。默认 `production`，文件名和 `BUILD_ENV` 记录构建目标，运行环境另由 `APP_ENV` 选择 |
| 清理 | `bash clean.sh` | `.\windows\clean.ps1` | 只清构建输出与检查缓存，保留虚拟环境、私有配置、日志和工作区 |

安装、全量验证、打包和清理要求先停掉脚本管理的服务。日常只跑关联用例，无需为此调用全量验证。Windows 支持 PowerShell 5.1 和 7，已有[本机说明](../../backend/scripts/windows/README.md)。

| 内部实现 | 职责与需要保留的行为 |
| --- | --- |
| [scripts/linux/service.sh](../../backend/scripts/linux/service.sh) | Linux 使用 `.venv/`、`flock`、`setsid`、PID 与进程组，日志在 `.runtime/<应用名>.log` |
| [scripts/windows/project.ps1](../../backend/scripts/windows/project.ps1)、[common.ps1](../../backend/scripts/windows/common.ps1)、[worker.ps1](../../backend/scripts/windows/worker.ps1)、[process-job.cs](../../backend/scripts/windows/process-job.cs) | Windows 使用 `.venv-windows/`、进程身份记录与 Job Object，日志在 `.runtime/windows/`。当前不会注册 Windows 服务 |
| [scripts/listener.py](../../backend/scripts/listener.py)、[app/serve.py](../../backend/app/serve.py) | 解析监听地址、端口和带前缀的健康地址。最终由 `python -m app.serve` 前台运行单 worker，关闭时处理 SSE 订阅 |
| [app/migrate.py](../../backend/app/migrate.py) | 独立执行数据库迁移。正常启动已执行迁移与权限核对，部署不重复运行 |

### 1.2 模板、应用与配套工具

| 使用场景 | 现有入口 | 输入、产物或影响 |
| --- | --- | --- |
| 模板维护者发版 | 仓根 [scripts/release_template.py](../../scripts/release_template.py) | 读取指定提交的 `backend/template.json`、发布说明和功能清单，推模板标签、创建 GitHub Release、推进 `stable` 并设置默认分支。属于外部发布操作 |
| 创建与升级业务应用 | [scripts/template.py](../../backend/scripts/template.py) | 在业务仓执行 `init / add-frontend / upgrade / finish`。挂载后端和可选前端，保护业务目录及私有配置。`project-name` 也供启停使用 |
| 构建源码包 | [scripts/build_artifact.py](../../backend/scripts/build_artifact.py) | 双端 `build` 共用白名单。当前包带开发期脚本、Windows 进程管理及部分发布工具，却排除测试，解包后无法完成原有 `verify` |
| 本地容器联调 | [Dockerfile](../../backend/Dockerfile)、[.dockerignore](../../backend/.dockerignore)、[compose.yaml](../../backend/compose.yaml) | 直接用服务目录构建单后端镜像，仅装运行依赖。镜像默认 `production`，调试 Compose 默认改为 `local`，映射 `127.0.0.1:15002 → 8000` |
| 正式业务镜像 | [scripts/release.py](../../backend/scripts/release.py) | 要求干净工作树、HEAD 对应业务标签、应用清单和模板基线一致。取标签内后端子树，支持显式推送、离线导出或两者。当前模板仓没有业务 `application.json` |
| 构建源与离线 Skill | [scripts/package_sources.py](../../backend/scripts/package_sources.py)、[scripts/package_skill.py](../../backend/scripts/package_skill.py) | 前者解析镜像与 Skill 的包源。后者用本机已有后端镜像验证和打包 Skill，可指定 `--wheelhouse`，单独交付 |
| 前端研发与回归 | 仓根 [test-host/package.json](../../test-host/package.json)、[check-imports.mjs](../../test-host/scripts/check-imports.mjs) | `npm run dev / build / test:contract / test:e2e`。构建包含导入边界检查。测试宿主不进入业务交付，前端模块随宿主构建 |
| 文档与测试辅助 | [原型预览](../../docs/prototype/preview.py)、[浏览器测试后端](../../backend/tests/browser_service.py)、[脚本测试](../../backend/scripts/tests/)、[Windows 测试](../../backend/scripts/windows/tests/)、[模板测试](../../scripts/tests/) | 仅供对应开发和验证任务使用。容器探针、测试夹具、历史实验脚本不作为部署命令 |

## 2. 建议的目录和开发入口

以下目录按已确认的开发入口整理，服务根只保留两个开发脚本。

```text
仓库根目录/
├── scripts/release_template.py     模板发版，仅模板仓使用
├── test-host/                      联调、契约与浏览器回归
└── backend/                        可独立挂载的服务根目录
    ├── dev.ps1                     新增，Windows 本机开发
    ├── dev.sh                      新增，Linux 本机开发
    ├── scripts/
    │   ├── linux/                  Linux 开发命令实现
    │   ├── windows/                Windows 开发命令实现及测试
    │   ├── template.py             挂载和升级
    │   ├── release.py              业务版本发布，增加源码包选项
    │   ├── build_artifact.py       归档与内容检查
    │   └── package_skill.py        可选的离线 Skill 交付
    ├── Dockerfile                  单后端镜像构建
    ├── compose.yaml                本地联调
    └── deploy/                     新增，只放可交付的 Linux 部署文件
        ├── source/
        │   ├── deploy.sh
        │   └── agent.service.in    systemd 单元模板
        └── compose/
            ├── deploy.sh
            └── compose.yaml        仅引用已发布镜像
```

建议在服务根目录提供同名的 `dev.ps1` 和 `dev.sh`，无参数时显示帮助、配置位置和日志目录。它们只管理当前服务。模板前端仍在 `test-host/` 单独执行 `npm ci`、`npm run dev`，不要求纯后端业务仓安装 Node.js。

| 拟议操作 | Windows | Linux |
| --- | --- | --- |
| 安装开发依赖 | `.\dev.ps1 install` | `bash dev.sh install` |
| 本地启动 | `.\dev.ps1 start local` | `bash dev.sh start local` |
| 查看状态、日志 | `.\dev.ps1 status`、`.\dev.ps1 logs` | `bash dev.sh status`、`bash dev.sh logs` |
| 应用配置变更 | `.\dev.ps1 restart local` | `bash dev.sh restart local` |
| 跑关联测试 | `.\dev.ps1 test tests/framework/test_build_artifact.py` | `bash dev.sh test tests/framework/test_build_artifact.py` |
| 停止服务 | `.\dev.ps1 stop` | `bash dev.sh stop` |
| 归档本地工作区 | `.\dev.ps1 build` | `bash dev.sh build` |
| 停服后全量验证或清理 | `.\dev.ps1 verify`、`.\dev.ps1 clean` | `bash dev.sh verify`、`bash dev.sh clean` |

- `test` 将路径、节点或筛选条件传给本平台已安装的 pytest，避免在 Windows 上误用 Linux 的 `.venv`。`verify` 保留服务全量语义。仓根发版测试仍按[项目验证规则](../../README.md#完整离线测试)另跑。
- `status` 分别报告进程归属和 HTTP 健康状态，区分未启动、进程不匹配、存活但未就绪。读取启动记录中的监听信息，改配置后提示重启。`logs` 只读本服务日志。两者均不发停止信号，不清除记录。
- 保留各自的进程管理实现。补齐 Windows 重复启动时的探活，以及重启前的锁文件、鉴权和监听配置检查，避免无效配置先停掉可用进程。涉及同端口重新绑定的检查留在停服后。
- 服务根不保留原七对独立脚本。工作区归档使用 `bash dev.sh build` 或 `.\dev.ps1 build`，正式发布使用 Linux 发布命令。

## 3. Linux 构建与发布

建议保留仓根模板发版与业务应用发版两条独立命令。业务发布扩展现有 `scripts/release.py`，新增 `--artifact source|image`，省略该参数时发布镜像。两种产物可单独发布，也可针对同一业务标签分别执行。

```text
模板仓指定提交 ── release_template.py ── 模板标签、Release、stable
                                           │
                              template.py init / upgrade
                                           ↓
业务仓已验证标签 ── release.py ──┬── source ── 源码部署包 ── Linux / systemd
                               └── image  ── 镜像及部署文件 ── Docker Compose
```

以下是**拟议命令**。在已挂载的业务服务目录执行，示例只输出到仓外，不推送。

```bash
python scripts/release.py agent/v1.0.0 --artifact source --output /delivery/source
python scripts/release.py agent/v1.0.0 --artifact image --registry registry.example.com/team --output /delivery/image
```

1. **同一份发布输入。** 两条路径共用现有应用名、版本、挂载目录、模板基线、干净工作树与标签检查，支持仓级和服务级标签。从指定提交读取服务子树，排除本机私有文件和未跟踪资源。源码保留经校验的 `.env.example`。构建时核对业务提示词、迁移文件等必要资源在两种产物中都可用。
2. **源码包。** 复用 `build_artifact.py` 的归档逻辑，新增 Linux 部署清单，包含应用代码及资源、应用与模板清单、Python 版本、依赖声明、锁文件、包源配置、配置示例、部署脚本及 systemd 单元模板。正式包不带开发启停、测试、Windows 工具、发布工具、虚拟环境或工作区。新路径只在显式要求时生成额外的 SHA 校验文件。
3. **镜像。** 继续从标签子树直接构建 Dockerfile，不依赖源码部署包。指定 `--output` 时额外交付独立的 Compose 目录及明确的镜像全名。只有显式 `--push` 才推送。仅推送时仍需从同一标签取得部署文件，由业务仓纳入现场编排。
4. **版本追溯。** 源码包记录应用名、应用版本、业务提交与模板基线，镜像沿用现有标签元数据。现场据此核对目标版本。开发打包不要求 Git 标签，不触发远端发布。正式源码发布无需 Docker，镜像现场无需 Python 或 uv。

## 4. 两种生产部署

以业务应用 `quality-agent` 的 1.0.0 版为例，建议现场按下表接收文件。脚本随产物交付，从自身位置定位文件，两种方式均无需克隆 Git 仓库。

| 交付方式 | 现场收到的文件 | 在哪里执行 `deploy.sh` |
| --- | --- | --- |
| 源码 | `quality-agent-1.0.0-source.tar.gz`，含应用、依赖清单及 `deploy/source/` 下的部署文件 | 将部署脚本和 unit 模板放到归档内的应用根目录，解包后在该目录执行 |
| 在线镜像 | 同版本的 `compose.yaml`、`deploy.sh` 和镜像全名 | 固定的 Compose 部署目录 |
| 离线镜像 | 在线部署文件加 `quality-agent-1.0.0.tar.gz` 镜像归档 | 同一 Compose 部署目录，导入本机镜像 |

部署分为准备、检查、上线三步。前两步失败时，原服务继续运行。`activate` 重新确认目标版本及生效配置，失败返回非零状态。日常启停交给实际托管工具。以下命令为拟议接口。

| 阶段 | Linux 源码 | Docker Compose |
| --- | --- | --- |
| 准备 | 解包到新版本目录，执行 `bash deploy.sh prepare`，在目标目录创建独立虚拟环境，只安装锁定的运行依赖 | 选择 `bash deploy.sh prepare --pull` 或 `bash deploy.sh prepare --load <镜像归档>`，核对镜像名、角色和版本 |
| 上线前检查 | `bash deploy.sh check` 用目标解释器及正式配置检查，不切换版本 | `bash deploy.sh check` 检查编排并用已准备的目标镜像检查配置，不启动常驻服务 |
| 上线 | `bash deploy.sh activate` 在具备权限时安装或更新指定 unit，首次启用开机启动，切换版本并等待健康检查 | `bash deploy.sh activate` 用固定项目名执行 `docker compose up --no-build --pull never -d --wait app`。配置变更时重建容器 |
| 观察 | `systemctl status <应用名>`、`journalctl -u <应用名> -f` | 在部署目录执行 `docker compose ps`、`docker compose logs -f app` |
| 日常启停 | `systemctl restart <应用名>`，也支持 `start` 和 `stop` | `docker compose restart app`，也支持 `start` 和 `stop`，只用于现有容器 |

### 4.1 普通 Linux 服务器

- 建议布局为 `/opt/<应用名>/releases/<版本>/`、`/etc/<应用名>/`、`/var/lib/<应用名>/workspace/`。每个版本拥有独立的 `.venv`。配置和数据不随版本切换。首次部署准备专用运行账号、Python 3.13、uv、systemd 和可用包源。断网现场另备目标平台的运行依赖 wheels，默认包不含 Python 和 wheels。
- systemd 指向确定的版本目录，以非特权用户执行 `.venv/bin/python -m app.serve`。用进程环境指定 `APP_ENV=production` 和固定的工作区绝对路径。私有配置由服务管理器从受限文件注入。沿用前台单进程、正常终止信号和日志输出，由 systemd 处理异常退出恢复。已有平台可跳过 unit 安装，直接托管该命令。
- 不在生产调用开发用的 `start.sh`，避免 systemd 和开发 PID 管理同时控制服务。安装依赖、写系统目录与切换在线版本分开，`prepare` 和 `check` 不影响旧进程。

### 4.2 Docker Compose

- 保留现有 `backend/compose.yaml` 用于本地构建调试。另交付生产 `compose.yaml`，只引用明确版本的 `image`，不含 `build`，固定 `APP_ENV=production`，提供健康检查和重启策略。离线启动禁止拉取或现场构建。
- 使用稳定部署目录和项目名，复用已有工作区卷，保留 `/service/workspace`。应用私有配置由现场提供，和镜像名、宿主端口等 Compose 插值参数分开。默认沿用本机回环地址和 15002 端口，容器内监听 8000。网关、数据库、模型和宿主前端仍由业务侧维护。

### 4.3 两条路径共用的上线条件

1. 复用应用配置解析逻辑，建议增加 `python -m app.serve --check`，只验证生效配置和业务装配，不对外监听、不执行迁移、不调用真实模型。检查正式鉴权、模型必填项、PostgreSQL 配置及工作区权限。错误只报告缺项或阶段。当前[示例业务](../../backend/app/business/agent.py)没有配置 `BusinessApp.access`，[正式模式启动](../../backend/app/bootstrap.py)会拒绝它。缺少数据库配置时默认助手可能使用 SQLite，生产检查应提前拦截。
2. 切换前核对备份、数据库兼容性和旧版本信息。保持单实例、单 worker，避免两个版本同时写库。实际数据库连接、迁移和权限在启动阶段验证。部署失败保留日志和上一版本，不自动回滚数据库。
3. 按实际 API 前缀检查 `<前缀>/health`，核对应用名、版本和 `model_configured`，再检查 PostgreSQL 启动日志。健康接口不能证明模型可用。上线验收另测已授权用户的流式问答、重启后追问和历史隔离。
4. 兼容时重新激活旧版本和匹配配置。数据库不兼容时先停写，再按[部署与回退说明](../../docs/first-deployment.md)恢复匹配的数据、配置和服务。停服、清理和更新均不删除持久卷。

## 5. 迁移次序与验证建议

| 顺序 | 改动 | 重点验证 |
| --- | --- | --- |
| 1 | 统一双端开发入口，移除旧路径，更新使用说明 | 双端验证安装、选例、启停、重复启动、无效配置重启、进程身份不符和清理保护。扩充 [test_build_artifact.py](../../backend/tests/framework/test_build_artifact.py) 与 [RepeatedStart.Tests.ps1](../../backend/scripts/windows/tests/RepeatedStart.Tests.ps1) |
| 2 | 共用发布校验，分开本地工作区归档和正式 Linux 包 | 单仓及独立仓标签、版本冲突、未跟踪文件、业务资源、错误环境及镜像参数。复用 [test_release.py](../../backend/scripts/tests/test_release.py) 和 [test_lifecycle.py](../../backend/scripts/tests/test_lifecycle.py) |
| 3 | 增加生产预检和源码部署文件 | 在有 systemd 的 Linux 上验证空机准备、离线安装、配置错误不影响旧进程、开机启动、停机、升级及恢复。无 Docker 也可运行 |
| 4 | 交付生产 Compose 文件和操作脚本 | 扩展 [test_container.py](../../backend/scripts/tests/test_container.py)，分别验证在线拉取和离线导入、无源码启动、错误镜像拒绝、配置变更和卷复用。模板发版及业务挂载边界保持不变 |

方案沿用 [ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md) 的业务挂载边界和 [ADR 0022](../../docs/adr/0022-single-service-delivery-and-runtime-contract.md) 的双轨交付。建议补充确认的变化是模板提供可选的 Linux systemd 单元和单后端生产 Compose 示例。业务系统仍拥有产品编排、网关和环境配置。实施前需在规格中明确新增交付物与旧脚本的兼容范围。
