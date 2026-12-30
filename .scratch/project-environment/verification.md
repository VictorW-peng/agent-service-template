# Agent 项目环境开发验证记录

2026-12-29 · `feat/project-environment` · 基线 `4e9e579`，本轮自审后的代码 `dbb680b`。规格、设计、实施拆单分别在 `12ce467`、`94c0eaa`、`a41b953`。本记录用于开发交接。独立 Carbon high 评审由平台安排，工单保留原状态。

## 复验方法

以下路径相对 [backend](../../backend/)，仓根工具另注。在 Windows 使用现有 Python 3.13.9 服务环境，离线采用 `python -m pytest -p no:cacheprovider -q` 加表中模块或节点，禁用隐式环境文件读取，临时目录独立。按改动分批运行，结果有重叠，未相加。真实数据库由平台分配 PG 17.12 专库，测试进程通过 `AGENT_STARTUP_TEST_DB` 读取相应私有夹具，各用独立非超级用户。按下表逐个选择 `tests/framework/test_startup_postgres.py::test_<节点>`。需空库的用例不能对留有数据的库整组重跑。

| 工单与范围 | 方法和证据 |
| --- | --- |
| 01 · A4、A5、R2-4 | 初始化器 `project_init.startup_contract.load` 校验 100 项模板声明，调用 `configure` 和 `render` 后再用双方校验器读取，独立、桥接、轻量本地、轻量芯境分别有 82、85、87、95 项样例。`tests/framework/fast/test_environment.py`、`test_startup_commands.py` 覆盖单文件、空值、重复键和控制项、按条件业务必填、回环覆盖、无副作用检查。 |
| 02 · A4 | `tests/framework/test_store_migrations.py`、`test_storage_startup.py`、`test_preflight.py` 与短动作校验覆盖分字段、特殊字符、证书与五种 TLS、SQLite 限制、SDK 权限。`python tests/check_restart.py --window accepted` 在 `1fe5a9d` 对应工作树通过两次 SQLite 恢复。旧 STORE 测试连接未注入，相关可选用例跳过。 |
| 03、06 · A6、R2-4 | `d4e1e42` 前后小写 `service.ps1 prepare local -json` 从退出 2 修至退出 0。`scripts/windows/tests/RepeatedStart.Tests.ps1` 模拟受管进程通过。`tests/business/test_light_composition.py` 修复离线导出后 20 项通过。`test_foundation_access.py` 与 `tests/framework/test_preflight.py` 联同 01 的两模块共 122 项通过，另 1 项错误协议编码失败，修正后关联 7 项通过。覆盖开发三头与生产无头、认证、失效凭据和容器桥接。MCP、权限及集成组合修复前 114 项通过、2 项失败，修复生产夹具后关联 47 项通过。 |
| 04、05 · A2、A3、R2-1 至 R2-3 | `1ed6004`、`7efc800` 至 `dbb680b`。与协调仓的 LF SQL、目标和预留样例逐字节一致。首次专库实测核对 50 个元数据对象与三函数。实库节点、范围见下节。 |
| 07 · A1、A5、A7 | `scripts/tests/test_lifecycle.py` 的 `test_light_release_update_and_finish`、`test_light_upgrade_conflicts`、`test_upgrade_refuses_private_paths_and_ignored_obstructions_before_writing` 通过，覆盖两种挂载和定制保留。`git check-ignore` 命中私有环境、目标、证书和首管路径。`scripts/tests/test_container.py`、`test_release.py` 及仓根 `scripts/tests/test_release_template.py` 排除真实镜像后 34 项通过。`f2a5409` 增补误跟踪首管文件与密钥后，构建上下文、升级拒绝和独立源码包三项通过。 |
| 08 · A1–A3、R2-2、R2-3 | `scripts/tests/test_production_launch.py`、源码包离线调用和 `test_production_process_or_external_file_offline` 通过。`8d758e5` 实测生产纯进程、指定私有文件、缺失文件阻断，无联网或建库。PG 常驻路径见下节。 |
| 09 · A1–A4、A6、R2-1 至 R2-4 | `84a0e92` 对应工作树在 WSL Bash 做语法检查，`python3 -B -m unittest scripts.tests.test_compose_deploy` 的 4 项模拟 Docker 调用通过。Compose v5.7.1 使用 `--env-file /dev/null` 分别对开发叠加 `compose.prepare.yaml` 和生产编排执行 `config --quiet` 通过。后续开发地址改写测试 7 项通过。 |
| 10 · A1–A7 | `b513a8f` 文档及 ADR，检查相对路径、`git diff --check`、发布边界。新增引用的本地文件均存在。README 原有的 `backend/app/business/prompts/system.md` 引用缺失，属业务提示词旧链接，本次未改。未修改 v1 SQL 和已发布迁移目录。 |

## 专库实测

| 专库 | 节点与结果 |
| --- | --- |
| `agt_local` | `empty_database_is_never_claimed_by_inspection`、`no_adoption_of_unregistered_objects`、`interactive_approval` 通过。真实回环数据库配模拟 TTY，取消、确认、复跑通过。`route_proof_with_peer_and_loopback_alias[alias]` 实测代理异址的双连接同库证明和锁释放。 |
| `agt_preset` | `reserved_domain_and_owner_before_migration`、`before_ddl_binding_and_read_only_restart` 与 `external_checks_bound_identity_without_version` 通过。pg_database_owner 预建应用域、对端空域、未知对象、写回失败前无 DDL、绑定后免写和外管拒绝错误实例与库标识。最后一项在 `dbb680b` 对应工作树复验。 |
| `agt_proto` | `incremental_concurrent_recovery` 通过。模拟迁移中断与提交后写回失败，从 SDK 0004、框架 0009、轻量 0002 并发升级，只有一个写者。核对序列、历史、跨域依赖、属主、约束和陌生对象异常。 |
| `agt_auto` | `production_runtime_admission`、`bound_auto_restart_and_existing_admin` 通过。生产选项下默认只读拒绝空库，独立迁移、首管、外管检查。在禁止目标写入条件下两次 auto 后恢复默认 validate，首管文件已撤除时不重复读入。使用数据库启动入口，未运行生产服务。 |
| `agt_light` | `actual_login_and_history_without_model` 通过。TestClient 真实登录、成员与业务读取，缺模型 503，列表仍为空。 |
| `agt_ext` | `first_claim_and_extension` 通过。并发首次登记复用唯一标识，追加 reports 新域，保留原流并验证读写。 |
| `agt_peer` | `java_public_append` 用模拟 Flyway 历史验证 Java public 追加。`registered_peer_grants_and_routine_drift` 在 `dbb680b` 对应工作树通过，逐项注入并回滚表和列额外授权、函数属性、工具失败记录与约束漂移。 |
| `agt_crash` | `disconnected_migration_then_two_prepares` 通过。只终止本测试的写连接，确认整笔回滚、批准文件内容不变。随后两个独立准备进程仅创建一份登记、首管和审计。 |
| `agt_xj` | `xinjing_only_admin_concurrency` 通过。临时密钥和本机票据验证芯境单通道，审计失败回滚、并发开通、口令拒绝与票据登录。 |

## 平台反馈的联验

- 应用仓 `4f4d4b3` 与 Agent `7efc800` 完成 Python 双向追加和双方预建空域双序。应用仓 `3782c5d` 与 Agent `84a0e92` 完成 Java 双序 PG 和 HTTP。
- 初始化器 `b70c423`、应用仓 `3782c5d`、Agent `d4e1e42` 的 `/tools/` 轻量项目经 Windows 根入口完成缺依赖安装、准备、启动、登录 200、重复启动同 PID、检查、停止和停止状态复核。
- 以上为平台固定版本证据。最终自审增加了对端授权和函数检查，当前组合由平台独立复验。

## 自审和待验范围

按配置、认证、数据库写入、交付四条路径复核。已修复派生样例误拒、空值回退、声明错误编码、旧测试依赖、外管标识漏查、目标预检重排、对端 ACL 及首管文件进入构建上下文。已知取舍为单账号具备改表能力，外管跳过内置版本核验。业务角色和首管并不因数据库权限自动获得授权。

- [ ] A1、A2、A3、A6 的真实 Docker 构建、每层和离线镜像扫描、容器及 systemd 冷重启与只读挂载。当前只有源码包、模拟部署、配置解析、故障注入和应用启动入口证据。
- [ ] A2、A3、A4 的第三类预建域属主、完整旧协议实库、跨服务依赖异常、异机内网、同名异库、克隆和证书服务器握手。只使用已分配的九个库。
- [ ] A4–A7 的 Linux 原生双端实机、PID 复用、授权历史重启、完整根工程与再克隆矩阵。WSL 现有 Python 3.12，未安装另一个运行环境。
- [ ] 平台独立评审与当前组合联验。真实模型、生产环境和发布未执行。后续完整离线回归见下文 R11。

## R11 · 第二轮代码评审后的完整离线回归

2026-12-29，Windows，适用版本 `feat/project-environment` 的 `df15655`。第二轮[评审原文](review.md)已记录代码评审通过、验收待完成。本次仅补证，未修改实现和测试。**完整离线回归未通过**，不作为 PR 门禁通过证据。

在 [backend](../../backend/) 使用现有 CPython 3.13.9 锁环境，设置 `UV_OFFLINE=1`、`PYTHONUTF8=1`、`PYTHONDONTWRITEBYTECODE=1` 和 `PYTHON_DOTENV_DISABLED=1`，隔离临时目录与 pytest 缓存。未传入外部凭据或专项开关，未连接真实数据库、访问外部模型或拉取镜像。按 [README 完整离线测试](../../README.md#完整离线测试)顺序执行两组。

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `uv lock --check --offline` | 0 | 锁检查通过，解析 144 个包。 |
| `uv run --locked pytest -q -n 4 --dist worksteal --durations=15` | 1 | 1873 通过、33 失败、2 个准备错误、46 跳过、5 个警告，另有 529 个子测试通过，550.17 秒。 |
| `uv run --locked pytest -q ../scripts/tests` | 0 | 11 通过、0 跳过，23.02 秒。 |

第一组跳过 PostgreSQL 启动专库 24 项、其他 PostgreSQL 14 项、Linux 安装与部署 6 项、Windows 缺符号链接权限 1 项和 Docker 1 项。警告为 Nacos 的 Pydantic 配置弃用提示 4 次和 JWT 验证测试的密钥长度提示 1 次。

### 失败定位

只重跑首轮失败或准备错误的节点，不将复跑通过数加到首轮统计。在 `backend/` 使用 `uv run --locked pytest -q -n 0 --basetemp=../.r9526` 加下述 27 个原失败节点，另用独立短目录 `../.u9526` 同法重跑其余 8 个节点。临时目录均为本次专用的新目录。

- 27 项在短路径单进程下全部通过，耗时 117.62 秒。涉及 `test_complete_budget` 1 项、`test_context_provenance` 8 项、`test_context_readback` 3 项、`test_knowledge_delivery` 1 项、`test_knowledge_history` 2 项、`test_knowledge_required` 3 项、`test_knowledge_structured` 1 项、`test_local_skills` 1 项、`test_skill_scripts` 7 项。原长路径单进程抽查 3 项仍失败，追踪到 SDK 回复状态为 error。预算用例在 AgentScope 创建会话技能目录的 `.equipping-*` 深层路径时出现 `WinError 3`。四进程使用 `--basetemp=../.codex-temp/r11s` 仍有额外工作进程子目录，27 项仍失败。短路径复跑只说明这些节点可在该条件下通过。
- 其余 8 项短路径单进程仍为 6 失败、2 个准备错误，耗时 22.98 秒。以下三组均待处理。
  - [服务夹具](../../backend/tests/framework/test_service.py)复制了模板元数据和配置代码，缺少 `startup.json`，导致加载器报 `Invalid startup.json v2`。前台运行、启动日志、启动失败日志、监听配置 4 项失败，健康检查和重启预检 2 项在准备阶段失败。
  - [业务数据库测试](../../backend/tests/framework/test_business_database.py)的 `test_java_public_and_history_require_matching_owners` 使用仅有 `execute` 的连接替身，[对端授权检查](../../backend/app/framework/db/privileges.py)第 80 行调用 `conn.scalar` 时触发 `AttributeError`。
  - [导入规则](../../backend/tests/framework/fast/test_imports.py)的 `ImportPolicy::test_repository` 报告两处越界引用，分别为 `app/framework/api/app.py:8` 引用 `app.framework.config.settings` 和 `app/serve.py:63` 引用 `app.framework.config.startup.config_error`。

### 同版本平台联验

父仓 `49ffbcb` 的 `docs/workflows/project-environment.md` 第八节记录了初始化器 `d9211b1` 与 Agent `df15655` 的独立、轻量、桥接三种组合共九组三环境配置加载通过，并只读核对 PG 17.12 专库终态。空库没有登记或业务对象，恢复库的 v2 归属匹配且三条修订流就绪。恢复操作见本仓 R02，本次没有连接专库。其余跨仓组合和专项验收沿用原范围，未在本次补验。

## R11 稳定失败修复和短路径全量复验

2026-12-29，`feat/project-environment`，从 `047abe2` 继续。以下全量结果适用 `97db061`，后续 R09 的代码改动另列。保留前次失败记录和第二轮评审原文。

- `d457c8a` 让安装服务夹具按分发布局复制 `startup.json`，并隔离宿主 pytest 导入应用时写入的本地默认值，避免覆盖受测服务的 test 身份模式与私有文件。Java 连接替身按 schema 和对象名核对两次权限查询。正常授权通过，业务表、历史表额外授权和原有四类归属不符均返回 `permission`。未修改数据库权限规则。
- `97db061` 由装配层传入开发健康身份头，生产无身份头。配置加载失败时保留原异常并附上声明内的脱敏键名，预检入口不再导入框架配置模块。导入规则、原有断言和鉴权限制均保留。
- 先在 Windows 单进程复跑上节 8 个稳定失败节点。补齐声明后首跑 5 项通过，3 项因继承 local 默认值而失败。隔离夹具环境后以 `uv run --locked pytest -q -n 0 --basetemp=../.b8f84` 加原 8 个节点复跑，全部通过，1 个警告，160.59 秒。涵盖 6 个服务入口、Java 归属与授权、仓库导入边界。

在 [backend](../../backend/) 使用现有 CPython 3.13.9 锁环境，`UV_OFFLINE=1`、`PYTHONUTF8=1`、`PYTHON_DOTENV_DISABLED=1`、`PYTHONDONTWRITEBYTECODE=1`，临时输出与 pytest 缓存独立。以下命令顺序执行，分别使用全新短目录，未传入外部凭据或专项开关。

| 命令 | 退出码 | 结果 |
| --- | --- | --- |
| `uv lock --check --offline` | 0 | 解析 144 个包。 |
| `uv run --locked pytest -q -n 0 --durations=15 --basetemp=../.c8f84` | 0 | 默认收集业务、框架和服务脚本，1908 通过，另 529 个子测试通过，46 跳过，2 个警告，1854.91 秒。 |
| `uv run --locked pytest -q ../scripts/tests --basetemp=../.d8f84` | 0 | 仓根结构和发布脚本 11 通过，0 跳过，18.33 秒。 |

46 项跳过包括 24 项启动专库、14 项其他 PostgreSQL、6 项 Linux、1 项 Windows 符号链接权限和 1 项 Docker。警告分别为 Nacos 的 Pydantic 配置弃用和 JWT 验证测试的密钥长度提示。Windows 深层会话技能目录的长度限制仍在，本次未复跑长路径或四进程，未改变工作区策略。复现时为每次 `--basetemp` 另选不存在的专用短目录，避免 pytest 清空已有内容。

平台另反馈，`97db061` 在轻量、Python 桥接两个专库的 HTTP 登录、健康身份头、未登录 401、授权后缺模型 503 及错误环境名、路径的预检脱敏已通过。该证据由平台提供，本次实施方未连接专库。R11 的跨仓验收仍由平台核对。

## R09 证书校验错误分类复验

平台在 `97db061` 实库发现错误 CA、测试证书缺少 Authority Key Identifier 时，`db-inspect` 和 `db-prepare` 将证书验证失败误报为迁移历史异常。实施方使用离线引擎替身复现两条命令，分别注入直接异常和 SQLAlchemy 包装的 `ssl.SSLCertVerificationError`，修复前 4 个反例均返回 `history`，5 项对照通过。

`5be0b27` 仅将上述类型归为 `target`，保留协议版本 1、阻断状态和检查阶段，提示核对证书链、主机名和 `DATABASE_SSL_ROOT_CERT`。回归验证不输出私有路径或迁移建议，不写绑定文件，释放引擎。普通连接失败、权限不足、非证书 SSL 错误及仅文本提到证书异常的运行错误均保留原分类。未改动 TLS 配置、目标批准或授权逻辑。

同一离线环境执行 `uv run --locked pytest -q -n 0 --basetemp=../.f8f84 tests/framework/fast/test_startup_commands.py tests/framework/test_store_migrations.py tests/framework/test_storage_startup.py tests/framework/fast/test_imports.py::ImportPolicy::test_repository`。退出码 0，77 项与 23 个子测试通过，1 个 PostgreSQL 子测试跳过，1 个 Nacos 警告，141.18 秒。此提交仅复验关联模块，未重跑完整离线套件，证书实库复核与其他 R09 专项仍由平台安排。

## 第三轮评审后的平台补证

依据平台仓 `fa5ef74` 的 `docs/workflows/project-environment.md` 第八节「分阶段实测」末五项。以下结果由平台实测，本仓本次仅核对记录。[第三轮评审](review.md)结论为代码评审通过、验收待完成，适用版本 `c4bcaef`，对应运行代码 `5be0b27`。

### R09 从 Git 导出版本复测 TLS

第三轮评审时可见的是与证书修复代码核对过的测试副本。平台随后直接从 Git 导出 Agent `c4bcaef`，在原先由 Java 率先登记、强制 TLS 的本机 PostgreSQL 17.12 专库独立复测。使用错误 CA 分别执行 `db-inspect`、`db-validate`、`db-prepare`，三次均返回 `status=blocked` 和 `code=target`，提示核对 `DATABASE_SSL_ROOT_CERT`，未输出测试证书路径、堆栈或迁移建议。恢复受信 CA 后 `verify-full` 通过，库内标识和原绑定文件内容均未改变。复测使用本次临时证书，未修改系统信任或调用外部服务。

### R10、R11 五组开发项目联验

固定初始化器 `374aa5e`、应用模板 `7ddcabd`、Agent `c4bcaef`。重新生成五组 React 项目，分别搭配 Java、Python、Java + Agent、Python + Agent、轻量 Agent，共 12 个组件。

| 范围 | 平台实测结果 |
| --- | --- |
| 生成与 Git | 12 个组件的三环境文件均已生成，`PROJECT_ID` 和 `APP_NAME` 与项目及角色一致。私有文件被忽略，环境文件中仅 `.env.example` 进入索引和历史。测试与生产配置未带入本地密码或令牌，前端无数据库密码项。 |
| WSL 配置合并 | 五组的开发、准备、生产及分角色外部文件 Compose 配置均可合并。未构建或运行这五组业务镜像。 |
| Windows 首启与浏览器 | 使用本机依赖缓存，预置目标批准和首管文件。Windows PowerShell 5.1 在各项目根执行 `dev.ps1 start local -json`，五组各用一个 PostgreSQL 17.12 空库完成首启，`check`、`status` 通过。真实服务经 `/tools/` 的 HTTP 和 Chromium 登录均成功，普通应用可访问台账。三个带 Agent 的组合均能查看助手状态，缺模型时页面禁止发送，已授权请求返回 503 和 `model_not_configured`。运行中再次启动均复用原 PID。未调用外部模型或外部身份服务。 |
| Windows 停服后再启动 | 五组停服后执行 `dev.ps1 start -json`，默认选择 `local`，未再次传入 `FIRST_ADMIN_FILE`。原管理员可经 HTTP 登录并查询本人信息。绑定文件内容及修改时间不变。逐库核对 v2 项目归属、实际库名、登录、各域及绑定标识一致，修订流就绪。再次停止后全部服务为 `stopped`，项目 Git 工作树干净。 |

### 尚待验收的范围

- **R08**　真实镜像构建与逐层秘密扫描、容器和 systemd 的生产只读挂载及显式 `auto` 冷重启仍待验。Windows 本机进程停启未模拟操作系统重启。
- **R09**　上述复测仅补强制 TLS 专库证据。`datdba` 预建域、v1 旧协议拒绝、跨服务依赖冲突、异常首管、异机及同名异库和克隆的其余场景仍待验。
- **R10**　Linux Python 3.13 的 `service.sh` 实机生命周期、PID 复用防护和带授权历史的进程重启仍待验。
- **R11**　五组 Windows 开发联验覆盖上述路径，三仓其余组合与收尾仍待完成。短路径单进程全量通过 1908 项及 529 个子测试、跳过 46 项、另仓根 11 项通过的结果仅属于 `97db061`。`5be0b27` 的实施方定向回归为 77 项及 23 个子测试通过、1 个 PostgreSQL 子测试跳过。拟合入代码仍需按仓规补齐完整离线回归，Windows 长路径与多进程限制未复测。

## 本机开发验收

2026-12-30，用户确认本轮按业务开发可用范围结束。工单的勾选项记录有实测依据的结果，原始测试设计保留用于追溯。本次未覆盖的场景不作通过结论。

初始化器 `374aa5e`、应用模板 `7ddcabd`、Agent `c4bcaef` 生成五种网页组合。在 Windows 上使用独立 PostgreSQL 17.12 专库，五组均通过首次启动、浏览器登录、重复启动复用进程和停服后重启。三组带 Agent 的工程验证了缺模型时禁止发送。

WSL 使用同一初始化器和应用模板，Agent 换为只补文档的 `c14f0cf`。五组工程通过源码启动、HTTP 登录及重复启动。停服后根命令误报端口冲突的问题另在初始化器 `6075619` 修复，回归使用回环 HTTP 探针，未重跑五组全流程。

`c4bcaef` 的实库证书正反例见前文。合入前 `2ed6dbd` 的 Windows 短路径四进程后端离线测试通过 1934 项和 529 个子项，跳过 46 项。`5c170e2` 后端内容相同，仓根发布测试 13 项通过。合入版本 `100439f` 与 `5c170e2` 仅文档不同。独立模板在 Windows 通过后端与测试宿主启停及代理检查。用户另在本机确认可以正常对话，详见[联调记录](../template-dev-host/review.md)。该反馈只覆盖基本收发。

平台原始记录见[跨仓组合](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/workflows/project-environment.md#三仓集成复验)、[WSL 源码运行](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/workflows/project-environment.md#本机-linux-复验)和[模板入口](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/workflows/project-environment.md#独立模板更新与-agent-联调)。

## 后续专项

- [ ] R08　补验其他交付形式的镜像各层、离线包、托管重启与目标机部署。已验证范围限于 WSL 轻量组合的 Agent 镜像、只读绑定及用户级 systemd。
- [ ] R09　其他预建属主、异机同名库、内网交互核准及路由切换等实库矩阵仍不完整。
- [ ] R10　生成工程的 WSL 原生启停已有证据。模板根命令与原生 Node 的 Linux 完整联调及带历史恢复另验。
- [ ] R11　合入前离线回归和五组合运行按各自版本记录，未以最终三仓版本重跑全矩阵。基本对话不覆盖复杂工具调用、授权和跨会话恢复。
