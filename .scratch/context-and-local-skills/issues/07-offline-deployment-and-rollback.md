# 07: 离线部署与整包回退

Status: done

Blocked by: 02 Skill 离线制包、06 受信脚本执行与交付回执

## 交付目标

部署人员把准备机交付的完整包挂载到离线现场。两份 Skill 可使用同一依赖的不同版本。新增、替换、停用和整包回退均不重启后端，已经开始的运行仍使用原版本。

## 分工与接口

本单实施者把 02 的真实制包产物与 06 的实际执行入口连通，负责现场部署说明、镜像兼容性核对和整包交付验证。复用 05 约定的只读父目录挂载和独立可写工作区，保留默认 Compose 配置及成对镜像发布方式。

用同一运行的主说明、资料、脚本与依赖四个版本标记检查切换一致性。与 08 并行，现场交付不依赖双库恢复环境。

**规格依据**　[用户故事 21、25–27、34–38](../spec.md#user-stories) · [决策 5](../spec.md#5-本地-skill-的启用更新和读取) · [决策 6](../spec.md#6-受信脚本与执行边界) · [决策 7](../spec.md#7-额外依赖随-skill-离线交付) · [验收清单](../spec.md#验收清单)

**设计依据**　[5.2 固定一套文件](../design.md#52-固定一套文件) · [7.3 Python 脚本协议和结果](../design.md#73-python-脚本协议和结果) · [8.1 准备机上的统一命令](../design.md#81-准备机上的统一命令) · [8.2 部署和回退](../design.md#82-部署和回退) · [9 按用户可观察结果验收](../design.md#9-按用户可观察结果验收)

## 验收

本单负责 C05、E02、E03、E04、E05、I06 的最终验收记录。E05 必须同时包含准备机失败和现场失败证据，不能只引用 02 的成功制包样本。

- [x] **E02 离线运行。** 按现场部署说明检查 Compose 配置，使用既有目标后端镜像、配套前端和可控模型端点。禁用软件下载后经 HTTP 实际执行带依赖脚本，核对宿主机可维护、容器只读、工作区可写，无现场安装、后端虚拟环境变化或新增执行服务。
- [x] **E03 依赖共存。** 两份包携带同一库的不同版本，交替执行并核对实际版本。移除一包私有依赖时不能从另一包或后端借用，普通助手和其他业务工具仍能工作。
- [x] **C05 切换中运行。** 暂停旧运行于主说明已读、资源和脚本尚未用到的时刻。切换清单后恢复，核对四个标记始终属于旧版本，新运行均为新版本。停用或删除后新运行不再提供该包。
- [x] **E04 更新与回退。** 通过宿主机完整目录和原子清单替换完成新增、启用、替换、停用、回退。核对镜像、容器身份及重启次数未变，回退后旧说明、模板、脚本和依赖一起恢复。
- [x] **E05 失败定位。** 复用或重现 02 缺少目标依赖的失败，另测现场缺文件、缺传递依赖、架构或 ABI 不符、缺系统库。核对错误可定位、不在线修补、不误报成功。文档说明何时重新制包、何时需要更新运行环境。
- [x] **I06 部署兼容。** 核对模板生成应用包含命令和说明，默认无 Skill 仍能启动，现场可使用 docker-compose.yaml。说明首次增加挂载与后续热更新的差异、受信发布权限、重复依赖和运行副本的磁盘代价。既有构建与发布不包含现场内容。

## 验证记录

实施者 `codex/cls07`，版本 `e4ca5c1`。合入集成分支 `eeaf246`，与 `56c1438` 的应用源码、Dockerfile、compose.yaml 和发布入口无差异。[现场说明](../../../docs/package-skill.md#首次挂载)与 [Compose 专项](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/scripts/tests/skill_deployment.py)一同交付。

- **I06、E03**　先在 Windows 仓库根目录运行 `python -B -m unittest discover -s scripts/tests -p "test_*.py" -q`，10 项通过，1 项跳过。WSL 缺 Git，模板生命周期改在 Windows 验证。改动后在 `backend/` 复用已锁定环境、设置 `PYTHONDONTWRITEBYTECODE=1`，运行 `uv run --locked pytest -p no:cacheprovider -q tests/framework/test_skill_scripts.py::test_bad_deployment_distinguishes_dependencies_and_target_before_start ../scripts/tests/test_lifecycle.py ../scripts/tests/test_package_sources.py`，11 项和 7 个子测试通过，1 项镜像发布测试条件跳过，另有 Nacos 依赖弃用警告。生成应用可用制包 CLI，含挂载命令，`git check-ignore` 命中清单和私有库。对照 `.dockerignore` 的构建白名单和发布脚本的 `git archive`，根目录现场文件不进入构建或发布。另经 HTTP 验证包损坏时同一运行仍可调用本地业务函数，随后普通对话成功。
- **目标镜像**　WSL CentOS10，Docker Compose v5.7.1，使用本地配套 `cls07-web:local` 和 `cls07-backend:local`。构建代理不可用，按 BuildKit 已缓存的基础镜像引用展开 Dockerfile 的 FROM，管道送入 `docker build --network=host --target backend -t cls07-backend:local -f - .`，未更改仓库镜像配置。后端 Linux x86_64，Python 3.13.18，ABI `cpython-313-x86_64-linux-gnu`。
- **E05 准备机**　从仓库根目录运行 `SKILL_TEST_IMAGE=cls07-backend:local python3 -B -m unittest discover -s scripts/tests -p skill_delivery.py -v`。断网制包等 5 项通过，缺目标 wheel 时命令非零退出、指出依赖准备失败，未残留半成品，旧包和清单保留。联网源下载 1 项未开启，沿用 [02 的批准源验证](02-offline-skill-package.md#验证记录)。
- **I06、E02**　在同一路径运行 `SKILL_TEST_IMAGE=cls07-backend:local SKILL_TEST_WEB=cls07-web:local python3 -B -m unittest discover -s scripts/tests -p skill_deployment.py -v`，1 项通过。先用默认 Compose 和空 Skill 完成对话，再将文档中的 YAML 合入完整 `docker-compose.yaml`，用隔离网络、`PIP_NO_INDEX=1`、临时 SQLite 卷和容器内可控模型端点验证。首次改测试网络后 app 无法解析 web，测试改为先移除默认容器再启动隔离部署。现场 `config --quiet` 和 `up -d --no-build --pull never --wait` 成功，只有 app 和 web。经 web 代理调用 `/api/runs`、SSE 和运行详情。工作区可写，容器写入 Skill 目录被拒绝，宿主机可替换清单。无现场安装，`docker diff` 未见后端虚拟环境变化。
- **C05、E03、E04**　用实际 `scripts/package_skill.py --wheelhouse` 制作并搬移完整包。启用 metrology 1.0 后增加 diagnosis。旧运行读到 body-1.0 后暂停，宿主机原子替换清单指向 metrology 2.0，恢复后仍读到 guide-1.0 和 template-1.0/script-1.0/dependency-1.0。新运行的全部标记变为 2.0。交替调用两包，meter 调用随包 idna 测试库分别得到 2.0、1.0、2.0。停用后无 Skill 工具，回退后所有标记恢复 1.0，移走该目录后新运行也不再提供。全程对照两容器 ID、镜像 ID、启动时间和重启次数，热更新前后相同。
- **E03、E05 现场**　缺少 meter 文件或移走传递依赖 idna 和元数据时均为 `invalid_package`。另一包仍能执行，后端已有 idna 也不被借用。修改架构、ABI 分别得到 `incompatible_target`。受信测试脚本加载不存在的动态库得到 `execution_failed`，通用报错不推断具体缺失项。各项均核对模型错误提示、HTTP 工具错误状态与对应运行 ID 的日志。未在线修补，未误报脚本成功。
- 未开启发布专项和外部仓库推送，未使用真实数据库、真实模型，不做线上发布。临时容器、卷、网络和测试目录已清理。
