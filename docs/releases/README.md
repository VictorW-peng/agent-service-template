# 模板与业务应用发布

模板团队用一个 Git 标签发布后端和可选的前端对话模块。业务团队在自己的 Git 仓库内维护应用版本，按现场需要交付后端源码包或单个后端镜像。前端模块随宿主前端构建和部署。模板仓的 `test-host/` 仅用于研发和回归测试，不交付给业务。

## 部署与升级全流程导航

| 任务 | 入口 |
| --- | --- |
| 新建或接入已有业务仓 | [创建和升级业务应用](#创建和升级业务应用) · [接入宿主前端](../business-agent.md#开发业务前端) |
| 从旧版整仓布局迁入 | [v0.1.x 手工迁移](existing-app.md) · [私有数据库修订](existing-app.md#先在副本演练私有修订衔接) |
| 交付后端 | [三环境配置](#三环境配置) · [源码部署包](#源码部署包) · [单服务镜像](#单服务镜像) · [离线 Skill](../package-skill.md) |
| 首次上线或回退 | [登录与 PostgreSQL](../first-deployment.md) · [部署正式源码包](#部署正式源码包) · [部署正式镜像](#部署正式镜像) · [升级与回退](#升级与回退) · [流式输出部署与回退](../../README.md#流式输出部署与回退) |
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

在 Linux 的**业务后端服务根目录**执行，单仓通常是 `agent/`，独立仓是 `.`。准备 Git 和 Python 3.13。在 `application.json` 中更新业务版本，保留模板基线，提交并验证。给该提交打业务标签，例如 `agent/v1.0.0` 或 `v1.0.0`。下文以 `quality-agent` 的 `1.0.0` 版为例。

检出标签提交，保持**整个业务仓**干净。两种产物可从同一标签分别生成，输出目录相对当前目录，建议放在仓外，导出归档的文件系统须支持硬链接。脚本核对应用名、版本、挂载目录和模板基线，只取标签提交中的后端文件。提示词、迁移等运行资源应提交到 `app/`。私有配置、虚拟环境、工作区、测试与宿主前端不随源码交付。业务发布不改动模板标签或分支。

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

另需 uv，无需 Docker 或镜像仓库。

```sh
python scripts/release.py agent/v1.0.0 --artifact source --output ../../delivery
```

交付 `quality-agent-1.0.0-source.tar.gz`。包内含应用源码和资源、应用与模板清单、Python 版本、依赖锁及包源配置、`.env.example`、`service.sh` 及其 Linux 运行脚本、可选的 `deploy/source/agent.service.in` 单元模板。`release.json` 记录应用名、版本、业务提交和模板基线。包内不带解释器、wheels、Windows 脚本、测试或发布工具。

应用源码包和镜像统一通过 `scripts/release.py` 从业务标签生成。直接运行已有业务源码时，可以跳过制包，使用同一套[Linux 运行命令](#部署正式源码包)。

### 单服务镜像

另需 Docker Engine 和 Buildx。构建源依次取 `PIP_INDEX_URL`、服务根的 `build.env`、[uv.toml](../../backend/uv.toml) 默认源，使用不含凭据的地址。镜像模式可省略 `--artifact image`，须提供 `--registry`。以下命令只导出，不推送。

```sh
python scripts/release.py agent/v1.0.0 --artifact image --registry registry.example.com/team --output ../../delivery
```

| 选项 | 应交付给现场的内容 |
| --- | --- |
| `--output ../../delivery` | 输出目录的 `quality-agent-1.0.0.tar.gz` 和 `quality-agent-1.0.0-compose/` |
| `--push` | 推送 `registry.example.com/team/quality-agent:1.0.0`，另交付服务根下的 `dist/quality-agent-1.0.0-compose/` |
| 两者同时使用 | 推送镜像，并交付输出目录中的镜像包和编排目录 |

推送前登录目标仓库，建议禁止覆盖标签。重跑可复用相符的内容，同名版本冲突时先查明来源，变更内容另发新版本。编排目录包含同一标签的 `deploy.sh`、`compose.yaml` 和记录完整镜像引用、应用版本、提交与模板基线的 `release.env`。将目录整体交付，私有配置另备。已有本地镜像可独立用于[离线 Skill 制包](../package-skill.md)。

## 现场上线

收到源码包或镜像后，现场无需克隆仓库。按[首次部署准备](../first-deployment.md)落实业务鉴权、模型、PostgreSQL 和持久工作区。每版用独立目录，单实例、单 worker 运行。先在新目录安装或导入，再预检，失败时保留现役进程。切换有停机窗口，先暂停入口，等待活动运行结束。上线后完成[服务核对](../first-deployment.md#启动与核对)再开放流量。

## 部署正式源码包

Linux 直接运行和托管部署都用 `service.sh`。准备 Bash、Python 3.13、uv 和 flock，后台运行还需 setsid 和 curl。使用非特权账号，确保其能进入服务目录、读取代码与资源、执行 `.venv/bin/python` 并能写入 `.runtime/`。安装时还需有创建虚拟环境的权限。

已有业务源码时，进入已验证版本的服务目录。收到正式源码包时，解压到新目录并核对 `release.json`。在服务根目录运行后续命令。

```sh
tar -xzf quality-agent-1.0.0-source.tar.gz
cd quality-agent-1.0.0
bash service.sh install production
```

`install production` 仅安装锁定的运行依赖。断网时用 `bash service.sh install production --wheels /srv/wheels` 替换最后一条。使用正式环境前，先创建版本目录外的持久工作区，在生产配置中设置 `AGENT_WORKSPACE_DIR` 为该目录的绝对路径并授权运行账号读写。

### 直接启动

在服务根目录按[生产配置示例](../first-deployment.md#一个数据库一个应用账号)准备 `.env.production`，或通过进程环境注入同名配置。启动前可以单独运行 `bash service.sh check production`。`start production`、`restart production` 和 `run production` 都会自动预检。

```sh
bash service.sh start production
bash service.sh status
bash service.sh logs
```

`logs` 持续跟随后台日志，按 Ctrl+C 只退出查看。修改配置后执行 `bash service.sh restart production`，停服用 `bash service.sh stop`。若要直接在前台运行，改用 `bash service.sh run production`，按 Ctrl+C 停服。直接启动的实例由操作员管理，开机自启和故障恢复可选用下文的 systemd。

### 离线安装准备

离线目录需同时包含锁定的运行依赖和构建所需的工具。当前锁中有 4 个阿里云依赖只提供源码分发包，需保留原始压缩包及其锁定校验信息。请在与目标系统、架构和 Python 3.13 匹配的联网环境中解开同版源码包，在包根执行以下命令，再将整个 `wheels/` 目录安全传到现场。准备机需有 uv 和 pip。

```sh
uv export --locked --no-default-groups --no-emit-project -o requirements.txt
python3.13 -m pip download --no-deps --require-hashes -r requirements.txt -d wheels
python3.13 -m pip download --no-deps --only-binary :all: setuptools==80.9.0 -d wheels
```

现场安装仍按锁校验运行包，并使用目录内的 setuptools 在隔离环境中构建源码依赖。构建工具需来自可信源。更新依赖后应使用空缓存复验离线安装，并按需补齐构建工具。

### systemd 托管

需要开机自启和故障恢复时，为服务安装[单元模板](../../backend/deploy/source/agent.service.in)。先在目标版本目录完成 `install production`。模板示例用 `agent` 账号和 `/opt/quality-agent/current` 工作目录，按实际路径和账号修改。确保 systemd 环境的 `PATH` 能找到 uv 和 Python 3.13。管理员在 `/etc/quality-agent/production.env` 按 `EnvironmentFile` 格式填写正式配置和 `AGENT_WORKSPACE_DIR`，限制读取权限。模板禁用应用自行加载的 `.env.production`。

首次安装前检查同名服务，避免覆盖已有单元。以目标账号、实际版本目录和同一份配置预检，确认通过后停止原实例。将 `current` 指向目标版本，或直接将单元的 `WorkingDirectory` 设为目标版本目录。

```sh
sudo systemd-run --wait --pipe --collect --uid=agent \
  --working-directory="$(pwd -P)" --property=EnvironmentFile=/etc/quality-agent/production.env \
  /usr/bin/env PYTHON_DOTENV_DISABLED=1 /bin/bash service.sh check production
```

确认预检通过并完成目录切换后，首次安装单元并启用服务。

```sh
sudo install -m 0644 deploy/source/agent.service.in /etc/systemd/system/agent-quality-agent.service
sudoedit /etc/systemd/system/agent-quality-agent.service
sudo systemctl daemon-reload
sudo systemctl enable --now agent-quality-agent.service
```

单元托管 `bash service.sh run production`。systemd 在启动时等待健康接口返回正确的应用名、版本、就绪状态和模型配置状态。启动超过 90 秒仍未就绪，单元按失败处理并重试。用 `systemctl status agent-quality-agent.service` 和 `journalctl -u agent-quality-agent.service -f` 查看状态和日志。启停及重启用 `sudo systemctl start`、`stop`、`restart` 加单元名。

### 已有平台托管

完成 `install production` 后，平台在服务根目录以服务账号注入正式配置，设置 `AGENT_WORKSPACE_DIR` 指向独立持久目录。采用相同身份和环境分别执行以下命令。

| 阶段 | 命令 |
| --- | --- |
| 切换前预检 | `bash service.sh check production` |
| 托管前台进程 | `bash service.sh run production` |
| 上线后探活 | `APP_ENV=production .venv/bin/python -m app.serve --check-health --expected-name quality-agent --expected-version 1.0.0` |

由平台管理优雅停机、重启与日志。通过 `SERVER_HOST` 和 `SERVER_PORT` 设置实际监听地址，探活时沿用相同配置。

## 部署正式镜像

现场需 Linux、Bash、Docker Engine 和支持 `--wait`、`--pull never` 的 Docker Compose。无需 Python、业务源码或构建工具。进入交付的 `quality-agent-1.0.0-compose/`。服务根的 [compose.yaml](../../backend/compose.yaml) 仅供调试。

1. 核对 `release.env` 与发布记录。将私有配置放在编排目录的上一级 `.env.production`，或导出 `AGENT_ENV_FILE` 指向可读的绝对路径。该文件只读挂载到容器，不参与编排插值。生产编排固定 `APP_ENV=production`，将工作区卷挂到 `/service/workspace`。默认由宿主 `127.0.0.1:15002` 转发到容器 8000，调整时在部署终端导出 `BIND_ADDRESS`、`BACKEND_PORT`。
2. 在线登录仓库后执行 `bash deploy.sh prepare --pull`。断网时改用 `bash deploy.sh prepare --load ../quality-agent-1.0.0.tar.gz`。两者都会核对镜像全名、后端角色、应用名、版本、提交和模板基线。
3. 先执行 `bash deploy.sh check`，使用目标镜像和实际挂载运行一次性检查，不映射服务端口。通过后执行 `bash deploy.sh activate`。脚本按应用名固定项目，重建服务容器，不构建、不拉取。容器异常退出后自动重启，手动停止后保持停止。

在当前版本编排目录中保留相同的部署变量，清除终端中同名的 `RELEASE_*` 覆盖。日常操作显式传入 `-p` 和实际应用名，避免 `COMPOSE_PROJECT_NAME` 指向其他项目。按需执行以下命令，切勿删除工作区卷。

```sh
docker compose -p quality-agent --env-file release.env -f compose.yaml ps
docker compose -p quality-agent --env-file release.env -f compose.yaml logs --tail 100 app
docker compose -p quality-agent --env-file release.env -f compose.yaml stop app
docker compose -p quality-agent --env-file release.env -f compose.yaml start app
```

## 升级与回退

1. 升级前确认宿主接口和数据库兼容性，备份数据库、工作区和配置。保留上一版目录及镜像，记录当前服务目录、项目名和卷名。保持应用名、`AGENT_PRINCIPAL_ID`、`AGENT_ID` 与员工编号稳定。旧共享历史须先[隔离入口](../first-deployment.md#登录与历史升级)。
2. 新版本在独立目录预检通过后再切换。直接后台运行时，先在旧目录执行 `bash service.sh stop`，再到新目录执行 `bash service.sh start production`。systemd 托管时先停止原单元，切换工作目录后启动，修改过单元还要先执行 `sudo systemctl daemon-reload`。生产 Compose 在新版编排目录执行 `bash deploy.sh activate`。只修改配置时，预检通过后按托管方式执行 `bash service.sh restart production`、`sudo systemctl restart agent-quality-agent.service` 或 `bash deploy.sh activate`。
3. 切换后失败，保持入口关闭，记录失败阶段、目标版本及脱敏日志。停掉失败版本，避免新旧进程同时写库。兼容时恢复匹配的旧配置，进入保留的旧目录重新检查并上线，缺少旧镜像时先重新拉取或导入。不兼容时停写并成套恢复数据库、工作区、配置和匹配版本。脚本不会自动降级数据库。再次核对身份、历史和用户隔离后恢复流量。

业务发布说明须提醒调用方携带可验证的登录或用户委托。仍使用旧 `messages` 请求的客户端需改传本轮 `input` 和可选 `session_id`，收到 202 后查询运行或订阅会话。默认本地工具集合为空，业务应用须显式注册工具并按用户授权。见[调用示例](../../README.md#http-api)。
