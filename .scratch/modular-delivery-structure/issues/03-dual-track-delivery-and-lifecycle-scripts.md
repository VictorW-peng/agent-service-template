# 03: 后端双轨交付、双端生命周期脚本与模板发布拆分

Status: done

Blocked by: 01: 后端自包含根目录与三环境配置契约, 02: 后端可配置 API 前缀与静态站托管清理

## What to build

补齐后端自包含的完整运行与交付体系：既提供与 `mcp-service-template` / `app-service-platform` 同构的 Linux 与 Windows 双端 7 个生命周期脚本及标准源码部署包构建，又保留单后端容器镜像构建、单服务应用镜像发布与离线 Skill 打包能力；将模板仓库发布脚本独立保留在仓根不随业务交付，并在后端提供精简版局部技术契约文档，消除业务单仓的 SDD 规则冲突。

## 依据与交付接口

- **规格依据**：[用户故事 12、13、14、15、16](../spec.md#user-stories) · [实现决策 1、3、4、6](../spec.md#implementation-decisions) · [验收清单 MS05、MS06、MS10](../spec.md#验收清单)
- **设计依据**：[模块 D：后端双轨交付与双端生命周期脚本](../design.md#模块-d后端双轨交付与双端生命周期脚本) · [关键流程 · 3 后端三环境配置加载与双端启动流程](../design.md#3-后端三环境配置加载与双端启动流程) · [测试设计 · 接缝 1 & 3](../design.md#测试设计)
- **向上下游交付**：向 05 交付完整定型的自包含后端子树（含全部运维/构建/发布脚本、双端入口、单后端容器定义、单服务调试编排、局部 `AGENTS.md` 与 `project-name` 身份读取入口），以及移除旧版混合前后端开发启动脚本后的清晰仓根边界。

## Acceptance criteria

- [x] **MS05 · 标准源码部署包构建**：构建入口校验`.env.example`与锁文件后按白名单生成 `dist/<名称>-<版本>-<环境>.tar.gz` 与校验文件，内含环境标记与逐文件哈希清单；严格排除测试目录、虚拟环境、运行态、工作区、私有环境文件与缓存，且 Shell 脚本统一为 LF 行尾。
- [x] **MS05 · 双端生命周期脚本与进程守卫**：提供 Linux 与 Windows 同名的 `install`、`verify`、`build`、`start`、`stop`、`restart`、`clean` 入口并移除旧混合启动脚本；`start` 仅允许 `local` 与 `test`（拒绝 `production`）、支持本地模型请求调试开关并按生效 API 前缀探活；`stop`/`restart` 校验进程身份归属且不误杀非托管进程；`clean` 在存在活动进程记录时拒绝执行并保留配置、虚拟环境与日志。
- [x] **MS06 · 单服务容器镜像与离线 Skill 打包**：后端容器构建定义移除前端构建阶段并默认生产环境；单服务应用发布脚本仅构建/校验/推送/导出单后端镜像，兼容仓级 `vX.Y.Z` 与服务前缀 `<前缀>/vX.Y.Z` 标签且仅归档后端挂载子树作为构建上下文；离线 Skill 打包脚本在自包含后端目录内可直接读取本目录包源配置运行。
- [x] **MS10 · 模板发布拆分与业务单仓 SDD 防冲突**：仓根独立模板发布脚本基于后端唯一模板声明校验版本、发布说明、功能清单与 `stable` 推进逻辑并通过自动化测试；后端目录内提供精简版局部 `AGENTS.md`，仅含目录边界、三环境配置与本地验证/启停命令，不含模板级 `.scratch/` 或 SDD 流程声明。

## 验收记录

实现见 `e14c345`、`69b0123`，集成至 `1d699e4`，`418c251` 修正无效锁文件测试对解析器报错顺序的依赖。以下验证仅使用本地测试仓库与隔离目录。

- **MS05 源码包**　在 `418c251` 的 Windows 工作树执行 `windows/build.ps1 test`，核对归档内 126 个文件、逐项清单和归档校验均通过。WSL 执行 `bash build.sh production` 通过。两端均通过 `tests/framework/test_build_artifact.py` 的打包白名单、行尾、配置破坏、非法锁文件、非托管进程及清理保护用例。
- **MS05 Windows**　在 PowerShell 7 调用 `windows/install.ps1`、`windows/start.ps1 local --show-model-requests`、`windows/restart.ps1 local`、`windows/stop.ps1` 和 `windows/clean.ps1`。重启后 PID 改变，探活从 `/api/agent/health` 切换到 `/api/chat/health`，均返回 ok。活动时拒绝清理，停机后保留日志和虚拟环境。首次 `windows/verify.ps1` 在发布脚本合入前收集，706 项、381 个子测试通过，7 项 PostgreSQL 跳过。合入后补测脚本和容器契约，锁文件修订后复跑 3 个受影响用例均通过。
- **MS05 Linux**　在 CentOS 10 WSL 解出 `1d699e4:backend`，用 Python 3.13.11、uv 0.9.26 执行 `bash install.sh`、`bash build.sh production`、`bash start.sh local --show-model-requests`、`bash restart.sh local`、`bash stop.sh`、`bash clean.sh`。两次探活均通过，拒绝生产启动和运行中清理。首次 verify 的 3 个报错文本断言和 1 个回环连接复用断言失败。在 `418c251` 重新安装，设置 `NO_PROXY` 和 `no_proxy` 为 `127.0.0.1,localhost`，`PYTEST_ADDOPTS="-n 2 --dist worksteal" bash verify.sh` 通过 749 项、384 个子测试，跳过 7 项 PostgreSQL 和 1 项独立 Docker 验收，另有 2 条警告。
- **MS06**　在 `1d699e4` 后端副本通过 WSL Docker 运行 `RUN_IMAGE_RELEASE_TEST=1 RUN_FULL_IMAGE_RELEASE_TEST=sqlite python3 -B -m unittest scripts.tests.test_release.ImageRelease.test_real_image_delivery`。子目录单镜像、生产默认值、离线导出加载、Compose 探活和重启恢复通过。用 `docker build --target backend --provenance=false -t local/mds-e507f9b:skill .` 构建后，`SKILL_TEST_IMAGE=local/mds-e507f9b:skill python3 -B -m unittest discover -s scripts/tests -p 'skill_*.py'` 通过 7 项，跳过未指定获准索引的可选在线下载用例。未推送真实镜像。
- **MS10**　在 `69b0123` 的后端运行 `uv run --locked --no-sync python -B -m pytest -p no:cacheprovider -q scripts/tests ../scripts/tests/test_release_template.py --tb=short`，44 项及 3 个子测试通过。Windows 创建符号链接权限不足与独立镜像专项各跳过 1 项。覆盖仓级及服务标签、发布重试、版本与发布说明校验、stable 推进。远端使用本地仓库与测试替身，未创建真实标签或 Release。检查 `backend/AGENTS.md` 仅约束服务目录。
