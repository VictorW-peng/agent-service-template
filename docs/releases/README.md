# 模板与业务应用发布

模板团队用一个 Git 标签发布后端和可选的前端对话模块。业务团队在自己的 Git 仓库内维护应用版本，按现场需要交付后端源码包或单个后端镜像。前端模块随宿主前端构建和部署。模板仓的 `test-host/` 仅用于研发和回归测试，不交付给业务。

## 部署与升级全流程导航

| 任务 | 入口 |
| --- | --- |
| 新建或接入已有业务仓 | [创建和升级业务应用](#创建和升级业务应用) · [接入宿主前端](../business-agent.md#开发业务前端) |
| 从旧版整仓布局迁入 | [v0.1.x 手工迁移](existing-app.md) · [私有数据库修订](existing-app.md#先在副本演练私有修订衔接) |
| 交付后端 | [三环境配置](#三环境配置) · [源码部署包](#源码部署包) · [单服务镜像](#单服务镜像) · [离线 Skill](../package-skill.md) |
| 首次上线或回退 | [登录与 PostgreSQL](../first-deployment.md) · [部署正式镜像](#部署正式镜像) · [流式输出部署与回退](../../README.md#流式输出部署与回退) |
| 维护模板 | [发布模板](#发布模板) · [v0.2.0](notes/v0.2.0.md) · [v0.1.0](notes/v0.1.0.md) · [发布说明模板](template.md) |

## 发布模板

仅模板维护者在**模板仓根目录**运行。需要 Python、Git 和已登录且具备发布、推送及设置默认分支权限的 GitHub CLI。

1. 面向 `main` 提发布准备 PR。更新 [backend/template.json](../../backend/template.json) 的版本和[已有功能清单](../feature-catalog.md)。按[模板](template.md)写 `docs/releases/notes/vX.Y.Z.md`，说明兼容性、被跳过的样板变化及迁移步骤。稳定版按主、次、修订号分别表示破坏性变化、兼容新增和兼容修复。`0.x` 阶段有破坏性变化至少升次版本。
2. 选定已验证且已进入远端 `main` 历史的提交。核对 `origin` 与模板声明的仓库一致。若已存在 `stable`，确认它包含 `backend/template.json`，新提交须在其基础上推进版本。
3. 以 `v0.2.0` 为例，执行 `python scripts/release_template.py v0.2.0 --commit <已验证提交>`。脚本读取该提交中的声明、发布说明和功能清单，依次发布标签、GitHub Release、`stable`，再将 `stable` 设为默认分支。中途失败时使用原版本、原提交重跑。已发布的标签固定，后续修订另发新版本。

## 创建和升级业务应用

在**业务 Git 仓库根目录**执行。准备 Python 3.13、Git 和模板仓读取权限。以下示例假设新版模板仓检出在相邻的 `../agent-service-template/`。将 `--tag` 替换为已发布的模板标签，`--from` 必须与该标签下 `backend/template.json` 中的 `repository` 完全一致。应用名使用小写字母、数字和单个连字符分隔的单词，应用版本独立编号。

```sh
python ../agent-service-template/backend/scripts/template.py init quality-agent 1.0.0 \
  --from https://github.com/VictorW-peng/agent-service-template --tag v0.2.0 \
  --dir agent --frontend-dir frontend/src/modules/agent
```

- 两个目录均使用相对仓根的路径和正斜杠，必须为空或不存在，且不能重叠。默认后端挂载目录为 `agent/`。独立空仓可在 `git init` 后使用 `--dir .`，此时仓根只能有 `.git`，省略 `--frontend-dir`。
- 提交挂载结果，包括 `agent/application.json`、`agent/template.json` 和 `agent/.env.example`。核对宿主仓的忽略规则，确保示例可提交，三个私有环境文件均被忽略。挂载、暂存和后续升级保持一致的 Git 行尾转换策略，避免整文件换行差异引发合并冲突。
- 纯 API 接入可先省略 `--frontend-dir`。以后在干净工作区执行 `python agent/scripts/template.py add-frontend --frontend-dir frontend/src/modules/agent`，按当前基线补挂，再提交模块与清单。挂载只提供源码，[路由、鉴权与代理](../business-agent.md#开发业务前端)由宿主接入。

### 从本地副本或内网镜像拉取

离线时，可在 `init`、`add-frontend` 和 `upgrade` 后加 `--fetch-from`，指定可信的本地 Git 仓库或内网镜像。相对路径以执行命令时所在的目录为准。该参数仅对本次拉取生效，省略时从权威仓库拉取，不能传空值。初始化仍用 `--from` 指定权威仓库，后续命令沿用 `application.json` 中的 `template`，不会把本地路径或镜像地址写入清单。

例如，先从本地副本初始化后端，提交后再按当前基线补挂前端。两个命令都需要对应的正式版标签 `vX.Y.Z`，标签中的模板声明必须与权威仓库和版本一致。

```sh
python ../agent-service-template/backend/scripts/template.py init quality-agent 1.0.0 \
  --from https://github.com/VictorW-peng/agent-service-template --tag v0.2.0 \
  --fetch-from ../agent-service-template
# 提交初始化结果，确认工作区干净后执行
python agent/scripts/template.py add-frontend --frontend-dir frontend/src/modules/agent \
  --fetch-from ../agent-service-template
```

升级时，镜像须同时包含当前基线和目标版本的正式标签及其提交历史。例如，在下节的升级分支执行 `python agent/scripts/template.py upgrade v0.3.0 --fetch-from https://git.example.com/team/agent-service-template.git`。后续 `finish` 只使用本地数据。

### 升级已挂载的子树

仅适用于新版布局。若旧基线跟踪了后端私有环境文件，先按[迁移旧配置](#迁移旧配置)手工迁移，不能直接运行旧版 `upgrade`。后续示例假定已有更新的 `v0.3.0` 标签，独立仓将 `agent/scripts/` 换成 `scripts/`。

1. 在工作区干净的专用分支（避开 `main`、`stable`）执行 `python agent/scripts/template.py upgrade v0.3.0`。脚本把模板标签取到 `refs/template-tags/`，校验已记录的基线提交及新标签的版本和祖先关系。以基线为共同起点，将模板差异合入已挂载的后端和可选前端。
2. 按输出查看逐版发布说明和排除的样板变化。后端 `app/business/`、`tests/business/` 和前端 `renderers/` 由业务维护。应用清单和私有环境文件也不参与三方合并。框架、界面组件、锁文件和 `.env.example` 会合并。遇到冲突，人工处理并用 `git add` 或 `git rm` 暂存结果。
3. 核对工作区和暂存区的 `agent/template.json` 均为目标声明，按需手工适配业务代码，验证离线测试、宿主构建、历史会话与部署。保持原分支和原提交，勿手改应用清单。**提交前**执行 `python agent/scripts/template.py finish`，脚本更新并暂存 `application.json` 的 `baseline`。检查差异后将整版变更一起提交 PR。只摘取单项修复时记录来源，保留当前基线。
4. 若需放弃未完成的升级，先另存有价值的修改，核实 `git rev-parse --git-path template-upgrade.json` 指向的本次状态和起始提交。仅撤销本次升级的工作区及索引变更，核对已恢复后再移除本次状态文件。

### 首次升级到业务目录拆分版

`v0.1.x` 整仓项目无法直接 `upgrade`。请按[手工迁移指南](existing-app.md)在空目录初始化新布局，迁入业务代码、配置和数据。不要单独替换升级脚本或改写旧清单来跳过迁移。

## 发布应用

以下命令从**后端服务根目录**运行，业务单仓通常是 `agent/`，独立仓是 `.`，模板研发时是 `backend/`。先在 `application.json` 中更新业务 `version` 并提交，保留模板基线。示例应用为 `quality-agent`，业务版本为 `1.0.0`。

### 三环境配置

后端只在 Git 中维护一份带注释的 [.env.example](../../backend/.env.example)，供本机开发复制。运行时只从进程变量 `APP_ENV` 选环境，未设置时选择 `local`。不要在环境文件里填写 `APP_ENV`。

| `APP_ENV` | 服务根目录的可选私有文件 | 身份认证 |
| --- | --- | --- |
| `local` | `.env.local` | 示例预设 `AGENT_AUTH_MODE=development`，只供本机单人调试 |
| `test` | `.env.test` | 仅允许 `AGENT_AUTH_MODE=required`（代码默认值），接入正式认证 |
| `production` | `.env.production` | 仅允许 `AGENT_AUTH_MODE=required`（代码默认值），接入正式认证 |

后端只读取选中的一个文件，同名进程变量优先。也可省略文件，全部由进程环境提供。三个私有文件都由 Git 忽略，不进入源码部署包或镜像。`test` 和 `production` 拒绝 `development`，业务应用须接入 [BusinessApp.access](../business-agent.md#接入已有登录和权限)。生产还需配置 [PostgreSQL](../first-deployment.md)。

原生服务默认监听 `127.0.0.1:15002`，可通过 `SERVER_HOST`、`SERVER_PORT` 调整。容器内统一监听 `0.0.0.0:8000`。`AGENT_API_PREFIX` 默认 `/api`。与业务后端共用网关时可改成 `/api/agent`，宿主的 `baseUrl` 和探针随之调整。网关按原路径转发，保留鉴权头或 Cookie，关闭 SSE 缓冲。页面、静态资源和会话深链由宿主处理。

### 迁移旧配置

1. 升级前将旧 `.env`、各环境的标准文件及同环境覆盖文件安全备份到仓库外。若旧基线已跟踪后端 `.env` 或除 `.env.example` 外的 `.env.*`，须手工迁移，不能直接运行旧版 `upgrade`。按[手工迁移指南](existing-app.md)用新版 `init` 初始化空目录，再迁入业务改动。
2. 在仓库外按环境分别整理。旧 `.env` 按用途拆分。如果旧版分两层加载，将 `.env.<环境>.local` 中的值合并到同环境的 `.env.<环境>`，同名键以覆盖文件为准，移除文件内的 `APP_ENV`。核对认证模式、监听地址和工作区。新版本不再加载旧覆盖文件。
3. 在新服务目录确认 `git ls-files -- .env.local .env.test .env.production` 没有输出，且 `git check-ignore .env.local .env.test .env.production` 列出全部三个路径。若仍有跟踪项，先从 Git 索引移除并核对忽略规则。
4. 将整理好的值交由平台注入，或写入对应环境的私有文件。切勿提交合并后的私有配置。

### 源码部署包

在含测试的干净源码树内停掉脚本管理的服务，准备 Python 3.13 和 uv。Linux 依次执行 `bash install.sh`、`bash verify.sh`、`bash build.sh production`。Windows 使用 `.\windows\install.ps1`、`.\windows\verify.ps1`、`.\windows\build.ps1 production`。完整命令见[后端说明](../../backend/AGENTS.md)。

构建器检查锁文件和 `.env.example`，从本地源码按白名单生成 `dist/quality-agent-1.0.0-production.tar.gz` 及归档校验文件。包内含 `app/` 中支持的源码与资源、脚本、锁文件、`.env.example` 和 `BUILD_ENV`，不含测试、虚拟环境、私有环境文件或工作区。发布前按[打包清单](../../backend/scripts/build_artifact.py)核对自定义资源是否收录。

交付归档和配套校验文件。在 Linux 现场的新目录内核验、解包，再从包根核对内容并安装依赖。任一步失败即停止。

```sh
set -e
sha256sum -c quality-agent-1.0.0-production.tar.gz.sha256
tar -xzf quality-agent-1.0.0-production.tar.gz
cd quality-agent-1.0.0
sha256sum -c MANIFEST.sha256
bash install.sh
```

安装需可用的包源，断网时事先将与目标平台匹配的完整锁定依赖放到解包目录的 `wheels/`。`BUILD_ENV` 仅记录构建目标。生产由部署平台在包根注入 `APP_ENV=production` 和现场配置，托管 `.venv/bin/python -m app.serve`，保持单实例单 worker。原生 `start`、`restart` 仅供 `local` 和 `test` 使用。

### 单服务镜像

准备 Docker Engine 和 Buildx。Windows 设置 `AGENT_DOCKER_WSL=1` 可让发布脚本使用默认 WSL 的 Docker 和登录状态。构建源依次取 `PIP_INDEX_URL`、服务根的 `build.env`、[uv.toml](../../backend/uv.toml) 默认源，使用不含凭据的地址。可从 `build.env.example` 复制配置。

为业务提交创建服务标签 `agent/v1.0.0` 或仓级标签 `v1.0.0`。标签末段去掉 `v` 后须与应用版本相同。检出该提交并保持**整个业务仓库**干净。脚本校验挂载目录、应用名、版本和模板声明，仅从标签提交归档后端子树作为构建上下文，`--dir .` 时归档仓根。推送前登录目标仓库，建议开启标签不可覆盖。

```sh
python scripts/release.py agent/v1.0.0 --registry registry.example.com/team --push --output ../../delivery
```

`--push` 推送 `registry.example.com/team/quality-agent:1.0.0`，`--output` 导出单镜像 `quality-agent-1.0.0.tar.gz`。两项至少选一项，输出路径相对当前目录，建议放在仓外。重跑时脚本核验并复用相符镜像，核对后端角色、版本、提交及模板基线。已有同名标签与本次内容冲突时停止，查清来源后按新版本发布。

## 部署正式镜像

现场由业务仓维护编排。可参考[单后端 Compose](../../backend/compose.yaml) 的 `app` 服务、健康检查和工作区卷。镜像默认使用 `production`，参考编排默认覆盖为 `local`，正式部署须明确选择环境。以 Linux 现场为例，在部署目录准备对应版本的 `compose.yaml`。参考编排的 `env_file` 可选，路径为 `.env.${APP_ENV:-local}`。按[首次部署准备](../first-deployment.md)在同目录的 `.env.production` 填写应用配置，或由编排直接注入容器。下列变量用于 Compose 插值。启动前确认 `app` 服务的 `environment` 保留 `APP_ENV` 和持久工作区路径。

```sh
set -e
export APP_ENV=production
export BACKEND_IMAGE=registry.example.com/team/quality-agent:1.0.0
export BACKEND_PORT=15002
docker compose pull app
docker compose up --no-build --pull never -d --wait app
```

离线时以 `docker load -i quality-agent-1.0.0.tar.gz` 代替 `pull`。更新现场配置后重新创建容器。容器内监听 `0.0.0.0:8000`，默认映射到 `127.0.0.1:15002`。核对镜像 `io.agentos.image.role=backend`、版本和提交，确认日志使用 PostgreSQL，再检查 `<前缀>/health`、宿主网页、流式回答和重启后追问。Skill 部署见[首次挂载](../package-skill.md#首次挂载)。

升级前备份数据库、持久工作区和配置，保留 Compose 项目名、卷、应用名和身份标识。回退前停写并核对数据库及宿主接口兼容性，再恢复上一版后端及配置。不兼容时按演练结果成套恢复。旧共享会话须[隔离入口](../first-deployment.md#登录与历史升级)，上线前用两位用户核对会话列表、链接和订阅隔离。

业务发布说明须提醒调用方携带可验证的登录或用户委托。仍使用旧 `messages` 请求的客户端需改传本轮 `input` 和可选 `session_id`，收到 202 后查询运行或订阅会话。默认本地工具集合为空，业务应用须显式注册工具并按用户授权。见[调用示例](../../README.md#http-api)。
