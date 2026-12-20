# 模板与业务应用发布

所有示例从仓库根目录运行。脚本需要 Python 3.9 以上、Git；模板发布另需已登录且具备发布及设置默认分支权限的 GitHub CLI。镜像命令需要 Docker Engine、Buildx。Windows 可设置环境变量 `AGENT_DOCKER_WSL=1`，使用默认 WSL 发行版的 Docker 和登录状态。

## 部署与升级全流程导航

| 阶段 | 文档入口 | 适用场景 |
| --- | --- | --- |
| 1. 首次生产建库 | [首次部署准备](../first-deployment.md) | PostgreSQL 14+ 单账号建库、schema 与权限核验 |
| 2. 容器与流式部署 | [Compose 部署与检查](../../README.md#compose-部署与检查) | 前端 Nginx 代理同源 API 和 SSE，后端单实例单 worker |
| 3. 镜像构建与发布 | 本页 [发布应用](#发布应用) / [部署正式镜像](#部署正式镜像) | 同一业务版本的前后端镜像成对发布、升级和回退 |
| 4. 模板派生与升级 | 本页 [创建和升级业务应用](#创建和升级业务应用) | 新项目初始化、保护 `business/` 目录合并基线 |
| 5. 存量旧应用迁移 | [存量应用升级](existing-app.md) | 目录拆分版改造、独立业务 schema 迁入演练 |
| 6. 逐版发布说明 | [v0.1.0](notes/v0.1.0.md) · [发布说明模板](template.md) | 核对每版破坏性变更与升级提示 |

## 发布模板

1. 面向 `main` 提发布准备 PR。更新根目录 `template.json` 中的版本、已有功能清单。复制[发布说明模板](template.md)到 `notes/`（参考 [v0.1.0](notes/v0.1.0.md)），文件名与 Git tag 一致，例如 `v0.2.0.md`。每条一句，只保留适用条目；需要调整配置或部署方式时补充升级提示。
2. 验证选定提交。稳定版按主、次、修订号分别表示破坏性变化、兼容新增和兼容修复；在 `0.x` 阶段，有破坏性变化至少升次版本并写明迁移方法。
3. 运行 `python scripts/release.py template v0.1.0 --commit <已验证提交>`。脚本核对远端 main，依次发布 tag、GitHub Release、stable 分支并设置默认分支。失败时用原版本、原提交重跑。正式 tag 固定，后续修订使用新版本。

## 创建和升级业务应用

1. 在 GitHub 模板页点 **Use this template**，仅复制默认分支。克隆新仓库，运行 `python scripts/template.py init quality-agent 0.1.0`，提交生成的 `application.json`。初始化核对首次提交的文件树及当时复制的模板声明。先初始化，再开始业务定制。
2. 若脚本尚未保护业务目录，先按下节单独取得新版脚本。在干净的业务升级分支运行 `python scripts/template.py upgrade v0.2.0`。本机需要模板读取权限。工具在私有引用中获取标签，使用上一次完整采纳的模板作为合并基线。修改过同一区域的文件在工作区解决冲突，按处理结果使用 git add 或 git rm。
3. 检查业务定制，完成后端、前端及部署回归。在同一分支、同一次提交之前运行 `python scripts/template.py finish`，然后将适配代码及基线变更一起提交 PR。若要放弃，先保留有价值的修改，在专用升级分支恢复工作区及索引至开始提交，然后移除 `git rev-parse --git-path template-upgrade.json` 所示的本次状态文件。单独摘取修复时只记录来源。

### 首次升级到业务目录拆分版

先结束或放弃尚未完成的旧版升级。旧脚本会把业务样板一起合并。请在干净的升级分支按以下步骤取回脚本，示例中的仓库地址使用 `application.json` 的 `template`，标签替换为实际正式版。

```sh
git fetch --no-tags <模板仓库地址> refs/tags/v0.2.0
git diff HEAD FETCH_HEAD -- scripts/template.py
# 审查通过并确认已保留本地脚本定制后
git restore --source=FETCH_HEAD -- scripts/template.py
git add scripts/template.py
git commit -m "chore(upgrade): adopt business directory protection"
python scripts/template.py upgrade v0.2.0
```

单独采纳脚本时保留原基线。整版升级会列出排除的样板增删改，改名按删除和新增分别列出。保护范围包括 `backend/app/business/`（含迁移）、`frontend/src/business/`、`frontend/public/business/`、`backend/tests/business/` 和 `frontend/tests/business/`。检查升级报告所指的发布说明，逐版核对接口变化。共享依赖、锁文件、部署配置和 `examples/` 仍参与合并。

旧项目缺少入口时，可用 `git show refs/template-tags/v0.2.0:backend/app/business/__init__.py` 查看目标样板。若入口从 `.agent` 导出声明，同时核对同目录的 `agent.py` 和 `prompts/system.md`，手动加入缺失文件。同样查看 `frontend/src/business/App.tsx`。将提示词和本地工具注册迁至后端 `application` 定义，将展示配置和路由迁至前端默认导出的 `App`。已有会话或业务表的项目按[存量应用升级](existing-app.md)演练私有修订衔接、数据迁移和故障恢复。保持应用清单名、服务主体和 Agent 标识不变，验证历史链接、旧会话追问及业务功能后再运行 `finish`。

## 发布应用

镜像构建默认采用 `backend/uv.toml` 和 `frontend/.npmrc` 中的项目源。在构建机上可复制仓库根目录的 `build.env.example` 为 `build.env`，取消所需配置项的注释并填写可匿名读取的源地址。同名环境变量优先。详见[依赖下载源](../../README.md#依赖下载源)。

在 `application.json` 更新应用版本并提交。为该提交打业务 tag 并检出；打包命令要求当前提交与该 tag 相同，工作区干净。前后端包版本由包管理工具使用。发布镜像仓库应配置正式标签不可覆盖，防止并发发布者覆盖同名版本。先通过 Docker 登录目标仓库。

```sh
python scripts/release.py app v0.1.0 --registry registry.example.com/team --push --output ../delivery
```

命令构建 `registry.example.com/team/quality-agent-frontend:0.1.0` 和 `registry.example.com/team/quality-agent-backend:0.1.0`。`--push` 推送两份镜像，`--output` 将两份镜像导出为一个 `quality-agent-0.1.0.tar.gz`。可只选一个交付参数。

脚本核对两个构建目标的角色、版本、提交和模板基线。推送无法保证两个标签同时生效。若中途失败，保留本地镜像，在相同 tag 重跑，脚本会核验并复用已发布的镜像。两个标签都验证通过后再部署。重建产生不同内容时应发布新版本。

## 部署正式镜像

现场准备 Docker Engine、Compose、对应版本的 `compose.yaml` 和根目录 `.env`。从单镜像版升级时，原 `AGENT_IMAGE` 改为下列两项。原 `PORT` 可迁至 `FRONTEND_PORT` 保留网页访问地址，直连 API 用 `BACKEND_PORT`。

```dotenv
FRONTEND_IMAGE=registry.example.com/team/quality-agent-frontend:0.1.0
BACKEND_IMAGE=registry.example.com/team/quality-agent-backend:0.1.0
FRONTEND_PORT=15001
BACKEND_PORT=15002
```

1. 按[首次部署准备](../first-deployment.md)装配登录与授权策略，确认 `AGENT_AUTH_MODE=required` 并配置 PostgreSQL。保留原来的 Compose 项目名、工作卷和应用身份。
2. 联网执行 `docker compose pull`，离线执行 `docker load -i quality-agent-0.1.0.tar.gz`。核对两个镜像的版本和提交标签一致，角色分别为 `frontend` 和 `backend`。
3. 执行 `docker compose up --no-build --pull never -d --wait`。后端在启动时迁移数据。检查[两个入口及流式回答](../../README.md#compose-部署与检查)。
4. 回滚前核对数据库兼容性并保留备份。成对恢复上一版镜像和配置，再次检查网页、历史会话和 API。回到单镜像版时使用对应版本的 Compose 文件、`AGENT_IMAGE` 和 `PORT`，并移除多余的前端容器，保留持久卷。

从共享会话版升级时，先按[登录与历史升级](../first-deployment.md#登录与历史升级)备份并隔离旧入口。旧共享记录保留空归属。上线前用两位用户核对列表、链接和订阅隔离。回退到共享版本时也须保持入口隔离。

业务版本的升级说明应提醒 API 调用方携带可验证的登录或用户委托。仍使用旧 `messages` 请求的客户端需改传本轮 `input` 和可选 `session_id`，收到 202 后查询运行或订阅会话。默认本地工具集合为空，业务应用须显式注册工具并按当前用户授权。见[调用示例](../../README.md#http-api)。
