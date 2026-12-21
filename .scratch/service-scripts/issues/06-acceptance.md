# 06 集成说明与 Linux 双轨实机验收

Status: done

**负责人**　acceptance 实施代理

**What to build**　提供可直接采用的开发、发布、部署和恢复说明并记录实机证据。

**Blocked by**　01、04、05

**接口和验证**　见[设计](../design.md)的测试设计章节及[规格验收清单](../spec.md#验收清单)。实现限本工单，实机集成证据归 06。

- [x] SS01–06 核对集成版本和文档，补齐未覆盖场景
- [x] SS07 实机源码部署与恢复
- [x] SS08 实机 Compose 在线和离线部署与恢复
- [x] SS09 两条路径分别核对正式访问、持久化和用户隔离

## 验证记录

- 文档核对通过。对照双端开发入口、发布脚本、两套部署脚本和健康探针，核对命令、交付路径、运行权限、配置及回退步骤。已检查本次改动文档的本地链接、章节锚点和 `git diff --check`。此记录仅覆盖文档，集成与实机验收另记。

### 2026-12-21 首轮集成验证

以下为临时环境授权前的记录。SS07–09 的最终结果见[Linux 实机验收](#linux-实机验收)。

- **SS01–03 开发、进程和测试。** 模板 0.2.0 的隔离副本，Windows PowerShell 5.1、Python 3.13.9 离线安装并核对 142 个包。在 CentOS 10 WSL 的 Docker 环境使用构建依赖阶段的 Python 3.13.18 和 uv 0.9.26，调用宿主的 ps 和 curl。两端分别执行开发入口的 install、start、重复 start、status、logs、错误端口 restart、修改 API 前缀后 restart、stop、clean。实际 SQLite 后端在重复启动和错误重启时保持原 PID 和健康响应，成功重启后 PID 和健康地址改变，停服后状态码为 3。Windows 在运行时选跑单节点通过。Linux 通过开发入口选跑生命周期和打包模块，20 项通过，跳过 2 项 Windows 专用测试。Windows 单独运行挂载升级和模板发版用例，29 项通过。全量发现范围、进程保护和 Windows 专项见[工单 01](01-dev.md)。
- **SS04–05 同版交付。** 取集成提交 `725d75b` 的后端构造独立业务仓，装配仅供测试的双用户访问策略。Windows 控制端使用 Git、uv 和 Python，Docker 在 Linux 运行。未跟踪文件阻止发布，提交后从同一业务标签 `agent/v1.0.0` 分别导出 `qa-ss-bc362b2` 1.0.0 源码包和单镜像及编排文件。未推送。镜像成功打包无依赖示例 Skill。版本拒绝、嵌套挂载与仅推送分支见[工单 03](03-release.md)和[工单 05](05-compose.md)。
- **SS06 预检。** 在断网 Linux 容器中解开正式源码包，直接使用构建阶段 uv 缓存安装，135 个运行依赖兼容。预检通过，重复 prepare 和错误目标版本均被拒绝。实际 Compose 部署目录从离线归档重新导入镜像，通过生产 check，随后移除数据库配置，activate 返回非零并指出数据库配置无效，未启动常驻服务。使用占位配置验证预检，不连接模型或数据库。负例和进程保护分别见[工单 02](02-preflight.md)、[工单 04](04-systemd.md)及[工单 05](05-compose.md)。
- **SS07 未完成。** 已通过上述源码包准备、预检、systemd 单元静态验证和命令替身用例。未在系统中注册真实单元，未用独立 wheels 目录或实测开机启动、进程异常恢复、上线及升级回退。临时环境及主机变更尚无授权。
- **SS08 未完成。** WSL 上 Docker 29.9.3、Compose 5.7.1。Docker 代理无法连接，复用已有构建缓存中的 Python 3.13.18 基础镜像。项目真实镜像 SQLite 专项通过 1 项，验证重复导出、加载、调试编排探活和重启。生产编排完成离线准备和预检，尚无获准的镜像仓库和生产验收数据库供在线拉取、真实上线、卷复用、配置重建和版本回退验收。
- **SS09 未完成。** 调试编排模拟模型的流式问答和 SQLite 重启续问已通过。尚未取得两条部署路径实测所需的 PostgreSQL 和正式访问测试环境，未验证生产存储日志、正式用户隔离和双端会话恢复。调试编排的结果仅作为回归证据。

### 2026-12-21 自审后复验

对 `main...453e32f` 分别进行规范和规格自审。修复已合入 `4a14b4d`。以下记录属于开发自审，正式评审待进行。

- Windows 关联测试 34 项和 5 个子测试通过。WSL CentOS 10 使用命令替身验证 Compose 4 项、源码部署 10 项通过。Linux 容器内另跑 `test_dev_restart_preserves_service_until_preflight_succeeds` 通过。
- 集成时另发现 Compose 一次性预检会消耗管道的后续输入。将其标准输入指向 `/dev/null` 后，使用真实 Compose 验证生产预检完成后管道中的下一条命令能执行。
- 在修复版本上以 `RUN_IMAGE_RELEASE_TEST=1`、`RUN_FULL_IMAGE_RELEASE_TEST=sqlite`、`AGENT_DOCKER_WSL=1` 重跑 `scripts.tests.test_release.ImageRelease.test_real_image_delivery`，1 项通过。覆盖真实镜像导出、离线导入、调试编排健康检查、模拟模型问答和重启续问。SS07–09 的未验范围不变。

## Standards

- `backend/AGENTS.md` 要求重启前检查鉴权模式。双端原先允许 `local --show-model-requests` 在正式鉴权下先停服再报错。现已将组合校验前移，补测保留旧进程。
- `docs/contributing.md` 要求功能变更同步清单。已补充 `docs/feature-catalog.md` 的开发、发布和部署能力。
- 两项维护建议均已采纳。源码与镜像共用运行资源筛选规则，启动配置用具名对象代替六项位置元组。

## Spec

- 规格要求重启前核对鉴权模式。双端在拒绝不兼容的调试参数前可能停止健康进程，已修复。
- 规格要求生产预检核对 PostgreSQL 配置。原先接受端口 0 或 99999，已限制为 1–65535。
- 规格要求报告阶段和可操作原因。源码部署原先丢弃应用预检错误，现仅转发应用已脱敏的诊断行，保留其他错误的通用提示。

规范轴 4 项（含 2 项维护建议），规格轴 3 项。两轴影响最大的问题均为重启可能中断健康服务，各项均已处理。

## Linux 实机验收

2026-12-21 获准在现有 WSL2 CentOS Stream 10 临时部署。基线 `3886856`，Linux Git 2.52.0、Python 3.13.18、uv 0.9.26、systemd 257、PostgreSQL 16.15、Docker 29.9.3 和 Compose 5.7.1。未重启宿主机。使用独立业务仓 `ss-live-8902a61`，在生产模式装配双用户测试访问策略，模型为本机模拟的 OpenAI 流式接口。未调用外部模型或实际业务登录系统。

在 Linux 使用 `python3.13 scripts/release.py` 从业务标签 `agent/v1.0.0`、`agent/v1.1.0` 各生成源码包、镜像归档和生产编排目录。两个版本数据库兼容。升级前用 pg_dump 备份相应测试库，回退时重新启用保留的旧版及配置，未做数据库降级。两条路径分别使用独立数据库、独立非管理员角色和工作区。

### SS07 源码

- 初次实测因锁内 4 个包没有 wheel 而失败。[修复及回归](04-systemd.md#2026-12-21-实机补验)后，按[交付说明](../../../docs/releases/README.md#部署正式源码包)在匹配平台用 pip 从本地包源复核离线目录。共 131 个运行 wheel、4 个源码分发包和 1 个 setuptools 构建工具。两版分别使用新目录和空 uv 缓存执行 `bash deploy.sh prepare --wheels <目录>`。首版 `uv pip check` 通过，135 个运行依赖兼容。
- 未注册单元时，以非特权身份执行 `app.serve --check`、前台启动、`--check-health` 和正常停止。正式托管通过 `bash deploy.sh check --user nobody` 和 `activate`。本次临时使用 nobody，systemd 提示该特殊账号不适合正式部署，生产应使用专用非特权账号。临时解压的 Python 通过现场配置指定其动态库目录。
- `systemctl is-enabled` 为 enabled，默认启动目标 multi-user.target 的依赖和 wants 链接均包含该服务。`systemd --system --test --unit=multi-user.target` 列出该单元的 start 任务。开机自启验证覆盖实际注册和启动计划，未执行冷启动。
- 强制终止主进程后，`Restart=on-failure` 触发自动恢复，PID 从 4525 变为 4782，`NRestarts=1`。另以 systemctl 停启并从 journalctl 核对正常关闭。新版本准备及检查保留原 PID。移除数据库配置后再上线返回非零，明确报告配置无效，旧进程仍健康。恢复配置后完成 1.0.0 → 1.1.0 → 1.0.0，逐版检查健康响应、原会话和持久工作区标记。

### SS08 Compose

- 用 `--push` 将 1.0.0 推送至仅监听 WSL 回环地址的临时 Registry 2.8.3。删除本地版本标签后，在仅有 `compose.yaml`、`release.env`、`deploy.sh` 的编排目录执行 `prepare --pull`，收到拉取成功响应。预检后目标库尚无应用 schema。停止仓库后执行 `activate`，服务就绪。无外部推送。
- 手工停服后容器保持退出，启动后历史仍可读。变更显示名称后重新上线，容器 ID 改变，`/app` 返回新值。只读配置挂载和固定工作区卷符合预期。另在容器内向主进程发送 TERM，`unless-stopped` 使其自动重启，`RestartCount=1`，恢复健康。
- 将旧镜像临时标为 1.1.0，`check` 识别标签元数据不匹配且未换容器。去掉错误标签，在镜像仓库持续停机的条件下执行 `prepare --load` 导入 1.1.0。预检后移除数据库配置，`activate` 非零退出且旧容器仍健康。恢复配置后上线 1.1.0，再用保留的编排目录、镜像和原配置回退至 1.0.0。上线无源码、无需构建或拉取。每次切换均验证了同一卷中的标记和会话。

### SS09 两条路径的 HTTP 和存储

| 实测 | systemd | Compose |
| --- | --- | --- |
| 健康端点 | `127.0.0.1:25343/qa/native/health` | `127.0.0.1:25344/qa/compose/health` |
| 应用版本 | 1.0.0 → 1.1.0 → 1.0.0 | 1.0.0 → 1.1.0 → 1.0.0 |
| PostgreSQL | qa_native，启动日志与实际连接匹配 | qa_compose，启动日志与实际连接匹配 |
| SSE 首轮和续问 | 通过，主进程异常恢复后续问 | 通过，Compose 重启后续问 |
| 匿名访问及跨用户读取 | 401 和 404，第二用户列表为空 | 401 和 404，第二用户列表为空 |

两端均核对健康响应 `status=ok`、应用名、版本和 `model_configured=true`。启动日志出现 `Agent storage: PostgreSQL`，各库 agentscope 有 15 张表，agent_app 有 5 张表，两张迁移版本表各一行。

在 `production` 和 `required` 下，Alice 以测试委托身份提交 `POST /runs` 得到 202，订阅会话 SSE，核对回答增量、结束事件和最终运行结果。重启后读取原会话，再用同一会话追问，检查模型收到首轮回答且新运行引用原运行。每次升级、回退后重新读取两轮回答。Bob 的列表均为空，直接访问 Alice 的会话、运行和事件均返回 404。两条路径合计收到 4 次模拟模型调用。

### 清理

已停用并移除测试单元、配置、工作区、Compose 容器、网络、卷、临时镜像标签、数据库、模型替身和本地镜像仓库，移除 WSL 临时依赖与测试目录。复查单元为 not-found，测试端口无监听，既有 Docker 镜像保留。未清除共享构建缓存或系统日志。

## 合入前验证

2026-12-22，在 Windows、Python 3.13.9、`11c333c` 的 `backend/` 下使用已安装的 `.venv`。执行 `uv lock --check --offline` 通过。以下命令通过 `--no-sync` 复用本地依赖，关闭 pytest 缓存和字节码写入。收尾提交只更新规格、设计与验证记录。

- [x] `uv run --locked --no-sync pytest -q -n 4 --dist worksteal --durations=15 --basetemp="$env:TEMP\full" --tb=short`，828 项和 384 个子测试通过。首次将临时目录置于仓库深层路径时，14 项上下文与 Skill 用例失败。在系统临时目录下使用独立短路径后，先单独复验这 14 项通过，再完整复跑通过。两次之间没有修改代码。
- [x] `uv run --locked --no-sync pytest -q ../scripts/tests --tb=short`，仓根 7 项通过。
- 条件跳过 23 项，包括仅 Linux 的部署脚本 14 项、需要 PostgreSQL 的 7 项、真实镜像 1 项、Windows 无符号链接创建权限 1 项。4 条警告均来自 Nacos 依赖对 Pydantic 类配置的弃用提示。
- Linux 部署、PostgreSQL 及真实镜像复用上文专项验收。自 `3886856` 起生产应用、部署模板、镜像构建和正式发布入口均未改变。后续双端开发脚本验证见[工单 01](01-dev.md#验证记录)。
- [x] 用户确认验收通过。[正式评审](../review.md)第 1 轮通过。R01 已在规格和设计中同步，明确移除旧开发入口，保留本地工作区归档。此次不涉及页面或交互原型。
