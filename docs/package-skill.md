# 制作和部署 Skill 离线包

在准备机的后端服务根目录（模板仓 `backend/`、业务单仓默认 `agent/`，独立仓可为 `.`）运行 [package_skill.py](../backend/scripts/package_skill.py)。准备 Python 3.11 或更高版本、Docker CLI、可访问的本机 Docker 引擎，以及与现场一致的本地 Linux 后端镜像。下文以 `agent-service-template-backend:local` 为例，替换为实际镜像名。Windows 上使用 WSL Docker 时，在同一个 WSL 环境运行命令。

## 准备源目录

每次只处理一个已审核的 Skill。源目录根部的 `SKILL.md` 用 UTF-8 保存，文件头声明名称和单行用途，正文写操作步骤。名称不带路径、空白或设备名。例如 `src/diagnosis/SKILL.md` 可写成

```markdown
---
name: diagnosis
description: 核对报警原因
---
先确认报警代码，再对照 references/limits.md 查阅阈值。
```

需要时另放 `references/` 下的资料、`assets/` 下的二进制模板和 `scripts/` 下的受信 Python 脚本。带参脚本如 `scripts/offset.py` 应配套 `scripts/offset.schema.json`，根类型为 `object`，设 `additionalProperties: false`，引用限本地。Draft 7 及更早版本会忽略 `$ref` 的同级约束，因此禁止在这些方言的根节点放 `$ref`。可将引用写在具体属性上。无参数声明时只允许空对象。制包检查语法和参数声明，不执行业务脚本。

源目录只放交付文件，不要放凭据、虚拟环境、工作区、硬链接、符号链接、重解析点或套接字。命令会排除旧 `vendor/`、旧清单、隐藏文件、常见凭据文件及缓存，不能识别任意文件中的密钥。脚本和依赖按后端代码发布权限审核。

## 选择依赖来源

仅有说明或脚本只用后端已有库时，无需 `requirements.txt`。制作时禁用容器网络。

```sh
python scripts/package_skill.py ./src/diagnosis --image agent-service-template-backend:local --output ./delivery/diagnosis
```

额外依赖写在该 Skill 的 `requirements.txt`，每行一个普通 Python 依赖声明，建议固定版本，如 `openpyxl==3.1.5`。禁止额外源选项、直接 URL、外部文件、可编辑安装和本机路径。

- 断网准备时，用 `--wheelhouse` 指向只放目标 wheel 的目录，包含直接和传递依赖。该目录以只读方式挂载，容器无网络，pip 不查询索引。
- 联网准备时省略 `--wheelhouse`。沿用镜像构建的批准源，依次读取环境变量 `PIP_INDEX_URL`、后端服务根目录的 `build.env`、[backend/uv.toml](../backend/uv.toml) 默认源。源地址禁止包含凭据。

传递依赖也必须按名称和版本从所选来源解析，禁止直接引用 URL 或文件。联网时，索引、元数据、wheel 和每次重定向都必须与批准源使用相同的协议、主机和端口。若索引将文件放在其他域名上（例如 `pypi.org` 使用 `files.pythonhosted.org`），请使用获准的同源镜像，或先按流程备齐 wheel 再用 `--wheelhouse`。

```sh
python scripts/package_skill.py ./src/metrology --image agent-service-template-backend:local --wheelhouse ./wheels --output ./delivery/metrology/r2
```

输出必须是新的目录，与源目录互不包含。命令不拉取镜像。使用镜像基础 Python 的 pip 安装 wheel 到空 `vendor/`，由后端 `.venv/bin/python` 校验目标系统、架构、Python 主次版本、ABI 和依赖集合。所有检查通过后才发布完整目录，生成 `skill-package.json`。整包搬运，保留旧版供回退。不要复制准备机虚拟环境或修改现场虚拟环境。每个包各自保存依赖，不同包和版本中的相同库会重复占用磁盘。

**升级前检查交付清单。** 有额外依赖时，格式 1 清单中的 `files` 记录 `vendor/` 下每个文件的相对路径和字节数。执行前会对照制包时的记录检查现场副本。缺少 `files` 的旧依赖包需用新版目标镜像重新制作，回退用的版本也要提前重制。没有额外依赖的包无需为此重制。

## 首次挂载

使用[生产 Compose](releases/README.md#部署正式镜像)时，在交付的 `compose.yaml` 中合入下方字段，保留已有工作区卷和私有配置挂载。将示例的 `./skills` 换成版本目录外的绝对路径，升级时复用。首次挂载按交付脚本执行 `check` 和 `activate`。

以下命令针对业务自行维护的编排。`./skills` 位于仓库外的部署目录，和现场的 `docker-compose.yaml` 同级。容器通过 `/service/skills` 读取这份目录。模板仓的 `backend/app/framework/agentscope/skills/` 只存放框架代码。

无 Skill 时不用创建目录。现场按[首次部署](first-deployment.md)准备工作区、数据库和模型，导入[目标后端镜像](releases/README.md#部署正式镜像)。保持原 Compose 项目名和卷名。若基于[本地调试编排](../backend/compose.yaml)自行配置，正式环境在执行 Compose 的终端保留 `APP_ENV=production` 和 `BACKEND_IMAGE`，核对 `.env.production` 或编排注入的凭据。将完整配置保存为 `docker-compose.yaml`，把以下字段合入原 `app` 服务，保留已有的 `APP_ENV`、镜像、端口、`env_file`、健康检查和顶层卷声明。

```yaml
services:
  app:
    environment:
      AGENT_WORKSPACE_DIR: /service/workspace
      AGENT_SKILLS_DIR: /service/skills
    volumes:
      - agent-workspace:/service/workspace
      - type: bind
        source: ./skills
        target: /service/skills
        read_only: true
        bind:
          create_host_path: false
```

在配置文件旁创建 `skills/`，只允许具备后端代码发布权限的人员写入。只读挂载整个父目录，单独挂载清单文件会影响原子替换后的可见性。工作区卷保持可写。禁止将现场清单、私有依赖和交付物提交到应用仓库或复制进镜像源码目录。

将准备机交付的 `metrology/r2/` 整目录复制到 `skills/metrology/r2/`，核对该目录下的 `SKILL.md`、资料、脚本、`requirements.txt`、`vendor/` 和 `skill-package.json`。在宿主机写入 `skills/enabled.json`，例如

```json
{
  "skills": [
    {"name": "metrology", "release": "r2", "allow_scripts": true, "operation": "query"}
  ]
}
```

`name` 与主说明声明一致。不填 `release` 时直接使用 `skills/<name>/`。名称和版本各占单层目录，不含路径、空白或点段。名称不区分大小写判重。未列入清单的包不会启用。省略 `allow_scripts` 时只允许阅读，设为布尔值 `true` 后仍须由业务应用[注册操作规则](business-agent.md#声明本地和远程工具)，并通过脚本授权。仅在整包脚本都只读时使用示例的包级 `query`。混合包可用 `scripts` 为每个脚本分别指定 `operation` 和可选的 `result`，单项声明优先。脚本和依赖共享后端容器，未经审查的代码不得启用。

首次增加挂载需要更新容器配置。确认无活动运行后，在部署目录执行

```sh
docker compose -f docker-compose.yaml config --quiet
docker compose -f docker-compose.yaml up -d --no-build --pull never --wait
```

## 更新与整包回退

1. 先把新版完整复制到未选中的新目录，例如 `skills/metrology/r3/`。保留 `r2/`。避免在已启用版本上逐个替换文件。
2. 在同一目录准备 `skills/enabled.next.json`，保留其他条目。新增时加入新名称，升级时把 `release` 改为 `r3`，停用时移除该项。全部停用写 `{"skills":[]}`。校验后一次替换，例如在 Linux 宿主机执行

   ```sh
   python3 -m json.tool skills/enabled.next.json >/dev/null && mv -f skills/enabled.next.json skills/enabled.json
   ```

3. 无需重建镜像或重启服务。发起新运行，核对说明、模板、脚本及实际依赖版本。已取得旧版副本的运行继续使用旧版。回退时将 `release` 改回 `r2` 并同样替换清单。仅在确认无需回退后删除未启用版本。切换应用镜像时另核对现场包兼容性。

后端使用现有 Python 在子进程执行，现场无需安装依赖或增加执行服务。除了各版本的重复依赖，每个并发运行都会临时复制启用的完整包。按最大包组合与并发数实测磁盘余量和启动时间。

## 失败和复验

先检查 `docker compose -f docker-compose.yaml logs app`。清单无效时检查 JSON 和条目，单项缺失或名称不符时核对目录与主说明。脚本失败按运行 ID 和调用 ID 定位，核对工具状态，不能只凭对话结束判定成功。

- `invalid_package` 表示依赖或清单不完整。核对随包清单、声明和直接、传递依赖的实际文件。即使后端或另一份包中已有同名库也应重新交付整包。
- `incompatible_target` 时核对 Linux 架构、Python 主次版本和 ABI。目标选错时用正确镜像重新制包。`execution_failed` 是执行失败的通用记录。在匹配的测试环境复现脚本导入，确认动态库缺失后再更新镜像。

- 缺 wheel 或版本冲突时，在匹配的 Linux 环境补齐兼容 wheel，另选新目录重做。缺失随包文件时重新交付完整包。现场不联网修补。
- 基础 Python 缺 pip、解释器或 ABI 不匹配时，检查准备机目标镜像。更换解释器或缺少原生扩展所需系统库时，先更新运行镜像，再重新制包验证。当前后端使用 Python 3.13。
- 发布前在目标环境单独运行经审核、无副作用的测试入口，核对模板、原生扩展和传递依赖。来源限制使用镜像基础 Python 的 pip 内部接口，更换镜像或 pip 后需重跑下列专项。默认在断网容器里用两个本地端口验证跨源请求被拦截。仅在允许访问批准源时另设 `SKILL_TEST_INDEX=1`，以实际下载并验证工作簿依赖。

```sh
SKILL_TEST_IMAGE=agent-service-template-backend:local python -B -m unittest discover -s scripts/tests -p skill_delivery.py -v
```

在准备机或获准的本地 Linux Docker 环境从后端服务源码根目录运行下列部署专项（需要 Compose 和已导入的后端镜像）。测试先验证默认启动，再合入上面的挂载示例，用内部网络、临时 SQLite 卷和可控模型验证脚本执行、更新、回退和失败提示，结束时移除本次容器及卷。测试不连接正式数据库或模型。

```sh
SKILL_TEST_IMAGE=agent-service-template-backend:local \
  python3 -B -m unittest discover -s scripts/tests -p skill_deployment.py -v
```
