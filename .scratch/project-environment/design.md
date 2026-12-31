# 业务 Agent 应用的项目环境与单账号启动设计

规格：[spec.md](spec.md) · 平台已通过设计和[十张工单](issues/)。实施负责人为 Agent 模板仓，平台负责接口协调、隔离实库、组合联验与独立正式评审。

## 模块与接口

下列源码路径相对 [backend](../../backend/)。保留原生服务、Web 生命周期、独立迁移和部署入口，调用者共用配置与数据库模块。模板不导入其他仓、父目录或初始化器。测试时单独比对协调稿。

| 规格 | 现状与调整 | 接口和依赖方向 |
| --- | --- | --- |
| D1、D2 | 现有 v1 输入少于运行白名单，样例检查绑定固定开发组合。改用同级 `startup.json` v2，`template.json` 仍提供版本 | `app/framework/config/environment.py` 用标准库读取声明、校验样例和加载配置。供 `settings.py`、`config/startup.py`、`scripts/listener.py` 及打包调用。打包读取标签树中声明与样例，不导入业务应用 |
| D2、D5 | `app/startup.py`、`app/serve.py`、`app/bootstrap.py`、独立 `app/migrate.py` 及 `app/bootstrap_admin.py` 的预检分散 | 在导入业务与绑定设置前选择环境。短动作共用 `configuration`、`check_application`，生产保留 `check_production` 与实际启动校验。服务脚本只传选择器、动作及监听信息 |
| D2–D4 | 当前 URL 影响存储选择且存在第二登录 | `app/framework/db/connection.py` 由分字段生成 SQLAlchemy URL 和 asyncpg 参数。`db/startup.py` 的 `runtime_database` 与 `managed_database` 统一选择、核准和打开数据库。SDK 复用传入的已核验引擎，关闭自建表、自迁移，不另开默认连接 |
| D3、D4 | 已有目录清点、版本计划、权限检查、双连接证明和锁 | `db/target.py` 负责批准、实测与安全写回，`inspection.py` 协调 `catalog.py`、`privileges.py` 的只读核验，`upgrade.py` 单独执行已批增量。保留 `locks.py` 锁顺序与会话核对。首管事务独立重验 |
| D5 | 现有登录、桥接、缺模型与 SDK 运行行为已覆盖多数场景 | `app/business/light/settings.py` 对齐键名，`foundation_client.py` 保留桥接限制。`app/framework/api/app.py` 的健康处理程序只附加响应头。`service.ps1`、`service.sh` 及各平台控制器保留状态和日志接口 |
| D1、D6 | 挂载、源码包、镜像及部署目录存在不同筛选规则，生产依赖双身份交接 | `scripts/template.py`、`scripts/release.py` 与仓根模板发布检查对齐公开文件集。开发与生产 Compose 及 systemd 只调用常规动作。部署工具不解析私有配置内容 |

## 数据结构

### S1　配置声明和运行输入

基于[约束与示例](../../../project-initializer/docs/startup/contract.md)，template/profile 均为 agent，actions 保留现有短动作与生命周期，identity 仅非环境锚点，保留业务根和轻量逐文件清单。将现有模型、运行预算、知识、集成、MCP、Nacos 等配置纳入声明，按能力约束必填范围。框架与业务键在合并时校验冲突、来源、条件、类型、默认值、空值、重命名和派生规则。公开样例只呈现当前组合安全 local 默认和注释待填项。密钥、一次性输入及进程选择器无公开取值。未声明项不得通过文件改变进程控制行为。导出业务声明的辅助脚本沿用同一组键。

| 用途 | 输入与示例 |
| --- | --- |
| 标识与监听 | `PROJECT_ID=quality-hub`，`APP_NAME=quality-hub-agent`，`AGENT_ID=quality-hub-agent`，`SERVER_HOST`、`SERVER_PORT` 取本服务。保留应用清单的发布身份和 SDK 会话归属规则，禁止用新名称重算已有会话身份 |
| 组合 | 轻量启用正式鉴权、独立 `/api/agent` 与登录 `/api`。网页来源逗号分隔，公开子路径 `/tools/` 对应 `AUTH_COOKIE_PATH=/tools/api`。桥接关闭轻量，前缀 `/api`，桥接令牌独立，Cookie 如 `app_session_quality-hub-backend_local`。生产和非回环强制受信 HTTPS，容器显式提供可达 HTTPS |
| 存储 | `DATABASE_TYPE` 依组合确定，选择 PostgreSQL 时要求分字段连接。开发建议 127.0.0.1、5432 和 quality_hub_local。目标默认 `.startup/targets/local.json`，其他环境各自独立。模式依次为 auto、validate、validate。SQLite 只由独立本机单进程显式选择，原工作区文件及损坏保护不变 |
| 控制 | `APP_ENV` 命令或进程，`APP_ENV_FILE` 进程专用。普通字段三端按 process、environment_private、当前环境声明默认。首管仅 admin_tty 或 admin_file，`FIRST_ADMIN_FILE` 只随开通动作传入，不进入业务导出、常驻进程、镜像或运行文件 |

### S2　目标与数据库登记

按[应用模板仓参考](../../../app-project-templates/.scratch/project-environment/protocol-v2/README.md)独立维护 `app/framework/db/protocol_v2/`。保留 v1 原件，不从 v1 安装或升级。固定参考 SQL 为 UTF-8 无 BOM、LF，逐字核对。复制目标样例、正反例和 shape，另维护本仓完整 `structure.json` 与 DBA 审阅说明。使用专用空库运行受审 SQL，按现有 inventory 在 pg_catalog 搜索路径下校审列、默认、约束、索引、函数参数、返回值、调用者权限、路径及函数体，与 shape 交叉检查。SDK、框架、轻量的历史结构沿用冻结定义，扩展读取自己域的受审清单。运行时禁止从待接管库生成预期。

目标采用严格 UTF-8 JSON、普通非链接文件、至多 64 KiB。拒绝重复键、多余字段和类型转换。`format` 为整数 1，`project_id`、`environment`、`instance_id`、`database_name` 精确匹配，写库要求 `dedicated=true`。`database_id` 首次省略，绑定后为规范小写 UUID。`approved_routes` 非空、无重复，完整比对 host、port、server_addr、server_port、database_oid。端口与 OID 仅接受范围内整数。

- `domains` 只能列实际选定的 Agent 域。可选 `approved_empty_schemas` 默认空，仅由受控批准指定对端合法预留名，如 `["app"]`。拒绝重复、自身域、系统域、元数据、历史域或非法名。未登记的域检查空清单和属主，不能用于建表或授权。对端一经登记，转为完整核验。默认 public 的空域例外不覆盖任何对象。仅预建另一方时，由其先登记。
- 库单例 `format_version=2`，库和每个域的 `application_role` 等于实际登录、有效用户及连接用户名。应用账号可管理本库对象，拒绝实例管理权限和意外授权。元数据含四表、唯一登录域约束、三个 SECURITY INVOKER 函数，校验实际所有者、对象和 ACL。预建应用 schema 可为应用登录、当前库所有者或 pg_database_owner 持有，工具历史、元数据及业务对象仍须归应用登录。查 CONNECT、缺域时库 CREATE、建表前 schema USAGE 和 CREATE、实际表和序列所需业务权限，不自动 GRANT。
- `approve_domain('agentscope','agent','agentscope','alembic')` 示范四参。每个 Agent 域仅同名流和本域 alembic_version，`begin_stream` 的对象 JSON 不含工具历史，约束和触发器带父表。检查实际基线、版本、清单和依赖后才 `finish_stream`。唯一登录域为 application 或 light_app。Java 应用使用实际主域和 java_framework_history、java_business_history 的 flyway_schema_history，Python 使用 app 的 alembic_version、alembic_business_version。对端 framework、business 按实际登记核实流、历史表、版本行、成功状态、受管对象、权限和属主。不能仅凭表存在放行。
- `requires_framework` 为 SQL NULL 或非空 JSON 数组文本，逐项核对 schema_name、stream_id、revisions。先查现状再查完整目标组合，拒绝未登记依赖、循环、重复、冲突和原版本改写。业务修订只能写自己的域，未参与升级的域仍受约束。

## 关键流程

### P1　命令、IDE 和离线检查

命令未选环境时取进程，均无时开发默认 local。先检查双方选择一致、非空且严格小写，再把结果传给子进程。显式外部文件不可读立即失败。生产部署无指定文件仅进程注入和声明默认，开发仅当前服务的单个环境文件。按[环境用例](../../../project-initializer/docs/startup/env.cases.json)解析原始 UTF-8 字节，按键是否存在决定优先级，保留显式空值，按声明拒绝不允许的空值。禁止 shell、dotenv、Compose 重解析。应用只绑定一次，脚本不重新赋空值。错误只报告声明键和修复办法。

短动作由 `app.startup` 统一输出[结果 v1](../../../project-initializer/docs/startup/result.schema.json)。保留安装收据和 SDK 修订检查。check 不写文件、不联网、不迁移，缺安装、必要输入或协议不符分别报告，JSON 模式不等交互。退出码遵循 D5。db-inspect 或 db-prepare 需要下一步时可 pending，prepare 无法继续时必须非零。独立变更无需模型调用或已有首管。生产启动仍查模型、业务策略、正式认证、实际工作区及版本身份。

### P2　连接与核准

通过 SQLAlchemy URL.create 传递原始字段，端口严格检查。asyncpg 的 disable、prefer、require 按所选语义处理，verify-ca 和 verify-full 显式加载 `DATABASE_SSL_ROOT_CERT` 至验证上下文，后者校验主机名，错误无降级。不在日志或 SDK 参数诊断中暴露连接字符串。业务、SDK 与迁移复用相同连接设置。

prepare 先执行只读快照，核对项目、实例、登录、路由、实测库和 OID。无批准时仅 local/test 交互终端显示证据并等精确 yes，取消或证据不符不写。使用已核验实例名或实测 `server_addr:server_port`，仅保存本次核准路由。部署、无终端或证据不足时要求受控文件。过期批准不得自动补路由。test 只读确认后可保存无 ID 的批准，空库仍返回待独立迁移的阻塞。

### P3　准备、升级与恢复

| 动作 | 行为 |
| --- | --- |
| db-inspect、db-validate | 只读事务。探查可报告待确认或待升级，校验要求绑定及完整版本，不写目标、历史或成员 |
| db-migrate | 必须明确调用并有批准。validate 下也可执行，disabled 禁止。未绑定须具备写回条件 |
| prepare、db-prepare | 按模式准备。首次批准和首管开通由 prepare 协调。validate 不写库结构，已有登记经重验可在受控 prepare 恢复绑定 |
| start、run、托管重启 | 需要已绑定目标。auto 每次持锁准备、复验后开放请求，validate 只读核验，disabled 仍验目标、连通、所需业务权限及首管条件并明确版本未验 |

1. auto 或独立变更从同一引擎取得两个物理连接，核对各自端点和登录，保留随机锁双向可见性证明。先取整库锁 `(1095782476, 1)`，再取内部锁，有限等待。持锁核对物理会话、原批准与最新库内计划。已被同目标并发绑定时只接受一致结果，冲突则停止。
2. 缺少库标识时，在任何 DDL 前核查目录、链接、实际受控文件权限和同目录创建、刷盘及原子替换能力，不能仅查权限位。交互首次批准先安全落盘，复核内容未变。已绑定路径不创建探针文件，不更新目录。预检失败返回可写准备指引。
3. 在锁内事务复查 S2。首次持锁方才生成 UUID 并安装 v2，追加方复用。按计划登记、迁移、核验结构和历史，再提交。已到目标版本不写入。禁止改写 v1 或旧修订，遇异常保留现场。提交后保持库锁，由应用连接只读复核，再次检查锁和批准，按需原子写回。提交后写回中断可重走 prepare，已登记归属与批准一致才恢复，不分配新标识。断连或锁丢失阻断就绪。
4. 外管模式要求明确绑定，禁止内置迁移和隐式建表，检查实际身份、业务访问及登录。任何模式均不得把应用账号拥有表视作生产违规。DBA 说明中区分软件只读策略和真实账号权限，列出变更区间、锁、备份、隔离流量、恢复及重新核准步骤。

### P4　身份、模型与进程

轻量开通在独立事务按库锁、首管锁 `(1095782476, 2)` 顺序重验，仅空成员时由指定人员提供隐藏输入或受控 JSON，字段 username、display_name、password 及按需 xinjing_subject。已开通不读文件，异常不覆盖，保留芯境单通道和唯一绑定。桥接保持应用、助手和工具分层授权。缺模型时获准历史与登录可用，发送和重试先授权再 503，不能留下运行或消息。生产缺项预检失败。

现有前缀下的 health 响应正文、状态码、应用名和版本语义不变。local/test 增加三头，取项目、所选环境和模板 ID。平台根工具识别 IDE，组件只管理自己记录的实例。保留 Linux 与 Windows 既有 PID、状态、日志位置，核对 PID、启动时间及进程身份后才停止，只有可证明失效才清记录，探针本身不授权。

### P5　交付隔离与部署

- 根及挂载目录忽略私有配置、目标、同步和运行状态。挂载与升级只合并公开文件，保留 business_inputs、业务修订、定制及轻量逐文件例外。验证模板和项目化样例与声明匹配。标签归档、源码包和 Docker 上下文分别拒绝私有内容及链接，避免私有 build.env 进入中间层。源码打包校验使用标签中的声明，镜像与源码携带 v2 SQL、结构与 DBA 资料。模板发布及离线 Skill 交付做相同泄漏检查。
- 删除 `deploy/compose/auto.py`、`deploy/source/launch.py`、`app/framework/db/handoff.py` 和专用 auto 单元及其清单、凭据、套接字依赖。常规 systemd 服务运行生产入口。生产 `deploy.sh prepare` 仍只装载或拉取并核对镜像，check 不写库，另提供数据库准备与明确迁移入口，activate 前预检并确保已绑定。显式 auto 由服务读配置决定，禁止 shell 搜索配置或根据文件存在切换模式。
- Compose 禁止隐式裸 .env，显式禁用默认环境文件解析。基础编排透传声明允许的进程键，外部文件按需只读挂载并将容器路径传给 APP_ENV_FILE，不传入其他服务配置。常驻只读挂载目标目录，前台使用 `compose.prepare.yaml` 仅改变同一目录写权限。芯境和根证书按需只读挂载，首管输入仅给前台开通。开发容器只在读取文件时对未被进程覆盖的回环数据库主机使用 host.docker.internal，内网、服务名和远端保持原值，转换后重新核准。生产不转换。

## 测试设计

验收以[规格中的七组复选项](spec.md#testing-decisions)为准。先对用户可观察行为写失败用例，再实现并选对应模块复验。仅批准文件写回中断、断连和锁丢失等故障在内部注入。记录代码版本、命令、实际结果与未执行原因，禁止把模拟证据算作端到端通过。

| 故事 | 设计 | 验证入口与关键断言 |
| --- | --- | --- |
| 1–3、12 | S1、P1 | `tests/framework/fast/test_environment.py`、`test_startup_commands.py`，双端原生命令与 IDE 配置，初始化器校验器仅在验证进程加载。检查模板、项目化结果、三环境、同值与空值、非法输入、脱敏、离线零写入 |
| 3、4、8、14 | P2、P4 | `tests/framework/test_storage_startup.py`、SDK 重启、生产预检。检查显式 SQLite、TLS、特殊字符、错证书、缺项无回退 |
| 4–11 | S2、P2、P3 | `tests/framework/test_startup_postgres.py` 及专用 PG 夹具。结合协调稿 cases、正反目标、实际目录和历史快照验证双序、拒绝前零 DDL、绑定恢复、并发、同版、外管和独立变更。平台以两仓固定版本验证真实 Java/Python 双序 |
| 5、12–15 | P4 | 轻量应用、桥接、缺模型和真实首登回归，HTTP 探针、`scripts/tests/test_lifecycle.py` 与 Windows 脚本测试，核对 PID、端口、日志和无关进程未受影响 |
| 2、7、11、16 | P5 | `scripts/tests/test_release.py`、`test_production_launch.py`、`test_compose_deploy.py`、`test_container.py` 及仓根发布测试。隔离标签、假密钥逐层扫描、外部文件与纯注入、只读重启和真实增量核验 |
| 1、4、12、15 | S1、P4、P5 | 临时 Git 仓、平铺和追加、业务声明保护、忽略与打包排除。平台记录根启动、重克隆同步、IDE 匹配、四类 Git 状态和发布子路径 |

### 实施工单

以下依赖指可用的实现接口与关联验证。实库或组合专项待补时，先推进无需该证据的实施，保留未验状态。每项都由本仓负责人实施，发布工单前请平台核对粒度和依赖。

| 编号 | 交付行为 | 前置 | 依据 | 验收 |
| --- | --- | --- | --- | --- |
| 01 | 声明、样例与离线 check 在三环境得到一致结果 | 无 | S1、P1 | A4、A5 |
| 02 | 显式选择存储，分字段连接、TLS 与 SDK 恢复 | 01 | S1、P2 | A4 |
| 03 | 开发者从双端启动并识别实例，轻量及桥接保持授权与模型保护 | 01 | P1、P4 | A4、A6、R2-4 |
| 04 | 只读识别 v2、对端登记、预建域与外管权限 | 02 | S2、P3 | A2、A3、R2-3 |
| 05 | 内网核准、首次安全写回、单账号迁移与冷重启 | 04 | P2、P3 | A2、A3、R2-1、R2-2、R2-3 |
| 06 | 轻量真实首登、重复准备、并发及中断恢复 | 03、05 | P3、P4 | A2、A3、A6 |
| 07 | 平铺、追加与升级保护，标签和构建上下文隔离 | 01 | S1、P5 | A1、A5、A7 |
| 08 | 原生源码包、systemd 和生产部署去交接，验证重启 | 05、07 | P3、P5 | A1、A2、A3、R2-2、R2-3 |
| 09 | 开发及生产 Compose 路由、只读挂载和容器重启 | 03、08 | P2、P4、P5 | A1–A4、A6、R2-1 至 R2-4 |
| 10 | 交付指南、跨仓证据与自审，交平台独立复验 | 06、09 | S1–S2、P1–P5 | A1–A7、R2-1 至 R2-4 |

## 待确认问题

实库验证需平台分配专用夹具，未获分配前只做离线和隔离检查。实际双端互操作和根项目验收由平台按固定版本执行。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-29 | 首稿，纳入 APP_ENV_FILE、对端预留空域和组件控制器责任 | 平台通过规格并确认跨仓接口 |
| 2026-12-29 | 平台通过 94c0eaa，批准十张工单和实施 | 03 的实库联验归 06、09，05 和 08 均验证首次及重启写权限 |
