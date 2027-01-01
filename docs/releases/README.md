# 模板与业务应用发布

模板团队通过 Git 标签统一发布后端和可选的前端对话模块。业务团队在自己的 Git 仓库内维护应用版本，按现场需要交付后端源码部署包或单服务镜像；前端对话模块随宿主前端构建和发布。模板仓的 `test-host/` 仅用于模板研发与浏览器回归，不随业务挂载交付。

## 部署与升级全流程导航

| 任务 | 入口 |
| --- | --- |
| 新建或升级业务应用 | [创建和升级业务应用](#创建和升级业务应用) · [从本地副本或内网镜像拉取](#从本地副本或内网镜像拉取) · [接入宿主前端](../business-agent.md#开发业务前端) |
| 配置与交付后端 | [三环境配置](#三环境配置) · [源码部署包](#源码部署包) · [单服务镜像](#单服务镜像) · [离线 Skill](../package-skill.md) |
| 首次上线、升级与回退 | [首次部署准备](../first-deployment.md) · [部署正式源码包](#部署正式源码包) · [部署正式镜像](#部署正式镜像) · [升级与回退](#升级与回退) · [流式输出部署与回退](../../README.md#流式输出部署与回退) |
| 模板维护与版本记录 | [发布模板](#发布模板) · [v1.0.0（首版基线草案）](notes/v1.0.0.md) · [发布说明模板](template.md) |

## 发布模板

仅模板维护者在**模板仓根目录**运行，需准备 Python、Git 和已登录且具备推送、发版及修改默认分支权限的 GitHub CLI。

1. 面向 `main` 提交发布准备 PR：更新 [backend/template.json](../../backend/template.json) 版本与[已有功能清单](../feature-catalog.md)，并按[发布说明模板](template.md)编写 `docs/releases/notes/vX.Y.Z.md`，说明兼容性、被跳过的受保护目录样板变化及升级注意点。版本号按主、次、修订号分别表示破坏性变化、兼容新增和兼容修复。
2. 选定已通过验证且已进入远端 `main` 历史的提交，核对 `origin` 与模板声明一致；若已存在 `stable`，新提交须在其基础上推进版本。
3. 以 `v1.0.0` 为例，运行 `python scripts/release_template.py v1.0.0 --commit <已验证提交>`。脚本读取该提交中的声明、发布说明与功能清单，依次发布标签、GitHub Release、更新 `stable` 并将其设为默认分支。中途失败时使用原版本和原提交重跑；已发布标签不可覆盖，后续修正另发新版本。

## 创建和升级业务应用

在**业务 Git 仓库根目录**执行，需准备 Python 3.13、Git 和模板仓读取权限。以下示例假设模板仓检出在相邻目录 `../agent-service-template/`，`--tag` 替换为已发布的模板标签，`--from` 必须与该标签下 `backend/template.json` 的 `repository` 完全一致。应用名使用小写字母、数字和单个连字符分隔的单词，应用版本独立编号。

```sh
python ../agent-service-template/backend/scripts/template.py init quality-agent 1.0.0 \
  --from https://github.com/VictorW-peng/agent-service-template --tag v1.0.0 \
  --dir agent --frontend-dir frontend/src/modules/agent
```

- 挂载路径须为相对仓根的正斜杠路径、为空或不存在且互不重叠。后端默认挂载到 `agent/`；独立空仓可在 `git init` 后使用 `--dir .`（此时仓根仅能含 `.git`）并省略 `--frontend-dir`。
- 提交初始化结果（含 `agent/application.json`、`agent/template.json` 与 `agent/.env.example`），确认 `.gitignore` 保留示例并忽略私有环境文件、`.startup/` 与运行目录。整个仓库应保持一致的 Git 行尾转换策略，避免合并时产生整文件换行冲突。
- 纯 API 接入可先省略 `--frontend-dir`，后续在干净工作区执行 `python agent/scripts/template.py add-frontend --frontend-dir frontend/src/modules/agent` 按当前基线补挂。挂载仅提供白盒源码，[路由、鉴权与代理](../business-agent.md#开发业务前端)由宿主前端接入。

### 从本地副本或内网镜像拉取

断网或内网环境可在 `init`、`add-frontend` 和 `upgrade` 后附加 `--fetch-from`，指向可信的本地 Git 仓库或内网镜像（相对路径以当前执行目录为准）。该参数仅对当次拉取生效，不写入 `application.json`；初始化时仍须用 `--from` 填写权威仓库地址。

```sh
python ../agent-service-template/backend/scripts/template.py init quality-agent 1.0.0 \
  --from https://github.com/VictorW-peng/agent-service-template --tag v1.0.0 \
  --fetch-from ../agent-service-template
# 提交初始化结果，确认工作区干净后按同基线补挂前端
python agent/scripts/template.py add-frontend --frontend-dir frontend/src/modules/agent \
  --fetch-from ../agent-service-template
```

升级时，镜像仓须同时包含当前基线和目标版本的正式标签及提交历史（例如 `python agent/scripts/template.py upgrade v1.1.0 --fetch-from https://git.example.com/team/agent-service-template.git`）。后续 `finish` 只使用本地元数据。

### 升级已挂载的子树

以下示例以单仓 `agent/` 升级到 `v1.1.0` 为例，独立仓将 `agent/scripts/` 替换为 `scripts/`。

1. 在工作区干净的专用升级分支（避开 `main` 与 `stable`）执行 `python agent/scripts/template.py upgrade v1.1.0`。脚本将目标标签拉取到 `refs/template-tags/`，校验基线祖先关系，并以基线为共同起点对已挂载的后端和可选前端子树做三方合并。
2. 按输出的 `git show` 提示查阅目标标签说明。命令仅列出被排除的样板路径，跨版本升级须自行逐版阅读中间标签说明，并比较基线和目标标签的样板差异。
   - `app/business/` 默认受保护，例外是 [backend/startup.json](../../backend/startup.json) 中 `upgrade.light_managed` 列出的 19 个 `app/business/light/**` 文件。直接定制受管文件可能阻断升级。`light/ledger.py`、`light_extensions.py`、`tests/business/`、`frontend-module/renderers/`、应用清单与私有环境文件仍受保护。
   - 框架源码、界面组件、依赖锁和 `.env.example` 参与合并。有冲突时手工解决并用 `git add` 或 `git rm` 暂存。
3. 确认工作区与暂存区的 `agent/template.json` 均为目标版本，按需适配业务代码并完成离线测试、宿主构建与核心场景验证。**提交前**运行 `python agent/scripts/template.py finish` 更新并暂存 `application.json` 中的 `baseline`（勿手改清单），核对差异后整版提交 PR。
4. 若需放弃未完成的升级，先备份有价值的改动，查看 `git rev-parse --git-path template-upgrade.json` 记录的起始提交，仅撤销本次升级的工作区与暂存变更后再清理状态文件。

## 发布应用

在 Linux 的**业务后端服务根目录**（单仓通常为 `agent/`，独立仓为 `.`）执行，需准备 Git 和 Python 3.13。先在 `application.json` 更新业务版本并提交验证，再为该提交打业务标签（如 `agent/v1.0.0` 或 `v1.0.0`）。下文以 `quality-agent` `1.0.0` 为例。

发布前须检出目标标签且保持整个业务仓工作区干净。源码包和镜像可从同一标签分别生成，建议将输出目录放在仓外（归档文件系统须支持硬链接）。脚本只打包标签提交中的后端运行时源码和资源，自动排除私有配置、虚拟环境、工作区、测试及宿主前端。

### 三环境配置

后端通过 [startup.json](../../backend/startup.json)（v2）声明全部框架与业务输入项，[.env.example](../../backend/.env.example) 仅提供公开默认值和待填说明。`APP_ENV` 通过命令参数或进程环境指定（默认 `local`），两者冲突、空值或未知环境均会拒绝启动，且禁止在配置文件内声明 `APP_ENV`、`APP_ENV_FILE` 或一次性输入。

| 环境 | 默认配置来源 | 身份认证要求 |
| --- | --- | --- |
| `local` | 服务根目录 `.env.local` | 独立单人调试可用 `development`，其余用 `required` |
| `test` | 服务根目录 `.env.test` | 必须 `required` |
| `production` | 进程环境变量或 `APP_ENV_FILE` 指定的单个私有文件 | 必须 `required` |

优先级固定为**进程环境变量 > 配置文件 > 声明默认值**，显式空值按声明校验不自动回退默认值；指定 `APP_ENV_FILE` 时只读取该文件，不可读即中止。私有环境文件、`.startup/`、证书、一次性首管文件和同步记录均须被 `.gitignore` 忽略且严禁随产物交付。

原生服务默认监听 `127.0.0.1:15002`（可用 `SERVER_HOST`、`SERVER_PORT` 调整），容器内固定监听 `0.0.0.0:8000`。按[代理与鉴权](../business-agent.md#代理与鉴权)同步设置宿主 `baseUrl` 与探活路径，透传凭据、关闭 SSE 缓冲并隔离 `/mcp`。

- 桥接固定 `AGENT_API_PREFIX=/api`，将 `/api/agent/` 重写为 `/api/`，透传 `app_session_<id>_<env>`。仅非生产原生回环可用 HTTP，容器拒绝回环地址。
- 轻量固定 `AGENT_API_PREFIX=/api/agent`，原样转发助手 `/api/agent/` 和应用 `/api/`，包括 `/api/auth/*`、`/api/admin/*` 和轻量业务路由。允许匿名 `POST /api/auth/login`。
- 自定义模式按配置的助手前缀转发，默认 `/api`。

### 源码部署包

另需 `uv`，无需 Docker 或镜像仓库：

```sh
python scripts/release.py agent/v1.0.0 --artifact source --output ../../delivery
```

生成 `quality-agent-1.0.0-source.tar.gz`，包含应用源码与资源、清单、Python 版本、依赖锁与下载源配置、`.env.example`、`service.sh` 及其 Linux 脚本、可选 `deploy/source/agent.service.in` 以及记录版本和基线的 `release.json`（不含解释器、wheels、Windows 脚本、测试和发布工具）。若在目标机直接运行已验证的业务源码目录，也可跳过打包直接沿用下文的 Linux 运行命令。

### 单服务镜像

另需 Docker Engine 和 Buildx，须指定 `--registry`。构建包源依次读取 `PIP_INDEX_URL`、服务根 `build.env` 和 [uv.toml](../../backend/uv.toml) 默认源（地址不含凭据）。以下命令只导出离线镜像包与编排目录，不推送：

```sh
python scripts/release.py agent/v1.0.0 --artifact image --registry registry.example.com/team --output ../../delivery
```

| 选项 | 交付给现场的内容 |
| --- | --- |
| `--output ../../delivery` | 输出目录中的 `quality-agent-1.0.0.tar.gz` 与 `quality-agent-1.0.0-compose/` |
| `--push` | 推送镜像 `registry.example.com/team/quality-agent:1.0.0`，并交付服务根下的 `dist/quality-agent-1.0.0-compose/` |
| 两者同时使用 | 既推送镜像，也在输出目录导出镜像包和编排目录 |

推送前须先登录目标镜像仓库，建议禁止覆盖已有标签。编排目录包含同标签的 `deploy.sh`、`compose.yaml` 和记录镜像引用与基线的 `release.env`，交付时整体打包，私有配置单独准备。已有本地后端镜像也可直接用于[离线 Skill 制包](../package-skill.md)。

## 现场上线

现场无需克隆仓库。按[首次部署准备](../first-deployment.md)落实正式鉴权、模型、PostgreSQL 与持久工作区。每个版本使用独立目录，保持**单实例、单 worker** 运行；先在新目录完成安装／导入和预检，再在停机窗口内停旧启新，并通过[上线核验清单](../first-deployment.md#启动与核对)后再开放流量。

## 部署正式源码包

Linux 源码直跑和托管运行统一使用 `service.sh`，现场需准备 Bash、Python 3.13、`uv` 和 `flock`（后台运行另需 `setsid` 和 `curl`），并使用非特权运行账号（对服务目录可读、对 `.runtime/` 与持久工作区可写）。解压正式源码包并核对 `release.json` 后在包根目录执行：

```sh
tar -xzf quality-agent-1.0.0-source.tar.gz
cd quality-agent-1.0.0
bash service.sh install production
```

`install production` 仅按锁安装运行依赖；断网环境改用 `bash service.sh install production --wheels /srv/wheels`。正式运行前须在版本目录外创建持久工作区，通过 `AGENT_WORKSPACE_DIR` 传入绝对路径并授权运行账号读写。

### 直接启动

通过进程变量 `APP_ENV_FILE` 指向受控只读配置文件，或由部署平台直接注入环境变量。`start production`、`restart production` 和 `run production` 均会在启动前自动预检（也可先单独执行 `bash service.sh check production`）：

```sh
bash service.sh start production
bash service.sh status
bash service.sh logs
```

`logs` 持续跟随后台日志（Ctrl+C 仅退出查看）；修改配置后用 `bash service.sh restart production`，停服用 `bash service.sh stop`，前台调试或平台托管使用 `bash service.sh run production`。

### 离线安装准备

离线目录须同时包含锁定的运行依赖和源码依赖所需的构建工具（当前依赖锁中含 4 个仅提供 sdist 的阿里云包，须保留原始归档和哈希）。在与目标系统、架构和 Python 3.13 匹配的联网机解开同版源码包，在包根目录执行以下命令并将整个 `wheels/` 传至现场：

```sh
uv export --locked --no-default-groups --no-emit-project -o requirements.txt
python3.13 -m pip download --no-deps --require-hashes -r requirements.txt -d wheels
python3.13 -m pip download --no-deps --only-binary :all: setuptools==80.9.0 -d wheels
```

更新依赖后应以空缓存复验离线安装，按需同步补齐构建工具。

### systemd 托管

需要开机自启和自动拉起时，基于[单元模板](../../backend/deploy/source/agent.service.in)配置 systemd 托管 `bash service.sh run production`。先在目标版本目录完成 `install production`，按实际账号与目录修改模板（确保 systemd `PATH` 包含 `uv` 与 Python 3.13），并将生产配置写入限权文件（如 `/etc/quality-agent/production.env`）通过 `APP_ENV_FILE` 传入。

安装前先以目标账号和实际配置执行预检，确认通过后停止旧实例、切换目录并启用服务：

```sh
sudo systemd-run --wait --pipe --collect --uid=agent \
  --working-directory="$(pwd -P)" --setenv=APP_ENV_FILE=/etc/quality-agent/production.env \
  /bin/bash service.sh check production
sudo install -m 0644 deploy/source/agent.service.in /etc/systemd/system/agent-quality-agent.service
sudoedit /etc/systemd/system/agent-quality-agent.service
sudo systemctl daemon-reload
sudo systemctl enable --now agent-quality-agent.service
```

单元启动时等待健康接口返回预期应用名、版本与就绪状态（超过 90 秒按失败重试），日常通过 `systemctl status`、`journalctl -u ... -f` 及 `start`/`stop`/`restart` 管理。

### 已有平台托管

完成 `install production` 后，由部署平台在服务根目录以服务账号注入正式配置和 `AGENT_WORKSPACE_DIR`，依次接入以下三个阶段：

| 阶段 | 命令 |
| --- | --- |
| 切换前预检 | `bash service.sh check production` |
| 托管前台进程 | `bash service.sh run production` |
| 上线后探活 | `APP_ENV=production .venv/bin/python -m app.serve --check-health --expected-name quality-agent --expected-version 1.0.0` |

### 部署正式镜像

现场需准备 Linux、Bash、Docker Engine 和支持 `--wait`、`--pull never` 的 Docker Compose，无需 Python 或业务源码。进入交付的 `quality-agent-1.0.0-compose/`（服务根的 [compose.yaml](../../backend/compose.yaml) 仅供开发调试）：

1. 核对 `release.env`，将 `AGENT_TARGET_DIR` 指向绝对路径的数据库目标批准目录（默认编排目录上一级的 `.startup/targets/`）。通过进程变量或受控绝对路径的 `APP_ENV_FILE` 传入配置；需要自定义证书时通过 `AGENT_CERT_DIR` 只读挂到 `/run/certificates`。工作区卷挂到 `/service/workspace`，宿主默认监听 `127.0.0.1:15002`（可用 `BIND_ADDRESS`、`BACKEND_PORT` 调整）。
2. 执行 `bash deploy.sh prepare --pull`（断网改用 `bash deploy.sh prepare --load ../quality-agent-1.0.0.tar.gz`）导入并校验镜像，随后执行 `bash deploy.sh check` 预检配置。
3. 按[首次部署准备](../first-deployment.md)完成数据库目标核准。默认 `validate` 模式下执行 `bash deploy.sh db-migrate`（显式 `auto` 时可用 `bash deploy.sh db-prepare`），这两个一次性前台任务使用可写目标目录；轻量应用另通过 `FIRST_ADMIN_FILE` 执行 `bash deploy.sh admin-init` 并在完成后撤除文件。
4. 执行 `bash deploy.sh activate` 启动常驻容器（目标目录自动切为只读挂载）。日常直接调用 Compose 查看状态或日志时，需保持相同的项目名、`AGENT_TARGET_DIR` 及附加文件参数（如 `-f compose.file.yaml`、`-f compose.certificates.yaml`）：

```sh
docker compose -p quality-agent --env-file release.env -f compose.yaml ps
docker compose -p quality-agent --env-file release.env -f compose.yaml logs --tail 100 app
docker compose -p quality-agent --env-file release.env -f compose.yaml stop app
docker compose -p quality-agent --env-file release.env -f compose.yaml start app
```

## 升级与回退

1. **升级前准备**：核对宿主前端协议和数据库兼容性，备份数据库、持久工作区与配置，保留上一版程序目录或镜像。保持应用名、`AGENT_PRINCIPAL_ID`、`AGENT_ID` 与用户编号映射稳定，数据库变更前对照[已有环境升级](../first-deployment.md#已有环境升级)检查修订区间与锁风险。
2. **预检与切换**：新版本在独立目录通过预检（并按需完成数据库迁移）后再切换：
   - 直接后台运行：先在旧目录 `bash service.sh stop`，再到新目录 `bash service.sh start production`。
   - systemd 托管：停旧单元、切换目录（改动单元文件后执行 `systemctl daemon-reload`）再启动。
   - 生产 Compose：在新版编排目录执行 `bash deploy.sh activate`。
   - 仅改配置时：预检通过后按托管方式执行 `restart production`、`systemctl restart` 或 `deploy.sh activate`。
3. **故障回退**：切换失败时保持入口关闭，停掉新版本进程并记录失败阶段与脱敏日志，严禁新旧版本同时写库。若数据库向前兼容，恢复旧配置并在旧目录预检上线；若不兼容，须成套恢复同时间点的数据库、工作区、配置与旧版本（脚本不会自动降级数据库），完成[上线核验](../first-deployment.md#启动与核对)后再开放流量。
