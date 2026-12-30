# Agent 数据库迁移与轻量应用首次开通设计

规格见 [spec.md](spec.md)，拆分见[工单草案](tickets-draft.md)。平台主对话已通过规格、设计及拆分，已授权实施。交叉核对[初始化器 C1–C4](../../../project-initializer/.scratch/project-startup/design.md)与[应用模板归属和迁移设计](../../../app-project-templates/.scratch/project-startup/design.md)。相对源码路径默认从本仓 `backend/` 起算。

## 模块与接口

### M1 现状与调整顺序

1. 在运行代码实施前新增 ADR 0031（如编号被占用取下一号），在现行文档索引注明部分取代 0009、0004、0021、补充 0022。范围按规格 Further Notes，保留原始决策记录、已发布修订和冻结定义。修订开发专库建域、生产账号分离、双轨交接、身份精确例外和业务独立修订规则。更新相关测试预期时同步给出可观察的替代断言，不能仅删除原保护。
2. 目前 `app.bootstrap.migrate` 与 Web 共用 `postgres_database`，无条件升级再校验，业务域仅允许一个且要求预建。`verify` 只检查目标头、表名和部分权限，SDK 初始化会写入凭据记录和 Agent 记录。先将数据库操作从 Web 构造和业务工具初始化中分离，迁移、首管和在线检查均不启动 HTTP、模型、MCP、外部业务资源或运行恢复。
3. `app/framework/config/` 负责统一解析环境、模式与动作输入。公开动作由服务脚本转交 `app.startup`，独立 `app.migrate` 和 `app.bootstrap_admin` 使用同一入口。动作只接受已声明枚举，返回下述统一结果。`app.bootstrap` 负责把 SDK、业务扩展和已选轻量身份声明组合后交给 `app/framework/db/startup.py`。数据库模块对外只提供 inspect、prepare、validate、migrate 和运行连接生命周期，内部集中执行目标检查、迁移计划、锁、版本、授权及故障分类。保留 `runtime_database` 的 SQLite 实现和测试注入入口。
4. 框架只依赖声明与回调，不反向引用轻量身份或业务代码。装配方注入轻量模块的开户状态检查、开户动作和路由。启动与独立入口共用该检查。业务经 `app.extensions` 使用已验证的声明和事务，不传入原始连接串或迁移账号。可挂载模块只经现有传输访问 Agent。根向导、React 宿主和应用后端由各自仓负责，服务不读父级清单及兄弟目录。

### M2 公开动作与状态（D1、D2、D5）

服务根 `./service.ps1 <action> <E> [-Json]` 或 `bash service.sh <action> <E> [--json]`，E 为 local、test，Linux 另支持 production。保留原 install、run、start、restart、status、logs、stop 及各自参数，status 的未运行码 3 不改。短时动作使用同一 Python 3.13.x 实现，镜像调用 `python -m app.startup <action> <E> --json`，保持非交互和参数校验。独立 Python 入口由进程 APP_ENV 定环境，默认 local，冲突报错。

| 动作 | 成功边界与后续动作 |
| --- | --- |
| check | 仅解析声明、安装证据、解释器、配置和文件可读性。安装前根声明可列缺项。无网络、缓存、临时写入和生命周期。未确认目标和未开通首管列为后续步骤。生产原有可写性实测留在启动预检，不在只读 check 中创建临时文件 |
| db-inspect | 只用运行连接读目录和目标，确认前在受控终端展示脱敏摘要。明确不匹配即阻塞。未绑定且符合条件返回 pending。SQLite 不创建文件 |
| db-prepare | 本机在已绑定目标上按模式处理版本，报告首管状态。未绑定不得写。生产不能用此动作替代隔离迁移 |
| prepare | 根或开发人员直接调用的前台组合动作。check → db-inspect → 必要时确认并保存目标 → db-prepare → 仅 pending 时 admin-init → 重查。根只调用 prepare，不解析内部分支。SQLite 和非会话方跳过不适用步骤。缺终端且输入不全即阻塞。生产指向独立部署步骤 |
| db-validate | 强制只读核对归属、历史、结构和权限，单列首管状态。显式调用即使处于 disabled 也检查版本。缺首管可返回 pending，不能表示应用就绪 |
| db-migrate | 对应 `python -m app.migrate`。明确执行获准版本区间，默认 validate 不妨碍独立部署。拒绝 disabled、SQLite、未核准或超出区间的目标。独立于首管与模型，只报告数据库结果 |
| admin-init | 对应 `python -m app.bootstrap_admin`。仅轻量组合允许，使用运行连接与独立受控输入。持锁检查后才请求输入，成功即 ready。无网页入口 |
| run / start / restart | 无交互。独立重验目标、策略、版本与首管通道，不接受根脚本成功标记。缺目标、缺首管或缺生产交接非零退出。stop、status、logs、health 无迁移与开户副作用 |

按[结果协议](../../../project-initializer/docs/startup/result.schema.json)与[样例](../../../project-initializer/docs/startup/result.example.json)，机器模式 stdout 仅一条 UTF-8 JSON，交互只经控制终端，禁止把命令日志或 traceback 混入。字段仅 `protocol=1, service=agent, environment, phase, status, code, missing[], next, databaseState, adminState, verified[]`。phase 与动作一致，next 为动作或空字符串。missing 每项仅含 key、reason、source、remedy，根按 service、phase 推导 role、stage。code 成功用 ok，失败分类为 config、dependency、target、history、permission、admin、execution。目标证据仅留在进程内，脱敏摘要仅在受控终端展示。databaseState 用 unverified、empty、upgrade_required、validated、migrated、external、not_applicable、blocked，adminState 用 unknown、pending、ready、blocked、not_applicable。

完成返回 0/ok。仅 inspect 待确认、db-prepare 或 db-validate 待开通可返回 0/pending，接收方必须检查后续状态。组合 prepare 未完成不能返回成功。输入缺失、阻塞或执行失败返回 1/blocked 或 failed，参数或协议错误返回 2。根拒绝版本、服务、环境、阶段、退出码及内容不一致的结果。普通输出给操作指引。仅开发或运维入口展示逻辑键名。应用可登录、助手可对话均由真实操作另验。

### M3 配置与声明（D1）

对照[声明协议](../../../project-initializer/docs/startup/startup.schema.json)与[样例](../../../project-initializer/docs/startup/startup.example.json)，组件根 `startup.json` 的 schema_version 为 1，template、profile 均为 agent，版本沿用 `template.json`。tools 声明 Python 3.13.x、uv 和平台所需工具，actions 仅列 check、install、prepare、db-inspect、db-prepare、db-validate、db-migrate、admin-init、start、stop、status。inputs 采用 key、kind、sensitive、scope、when、required、sources、purpose、remedy 及必要 choices、placeholders、generate，不携带真实值。sources 按 native、compose、deployment 分组，各自按优先级排列。条件按环境、动作、角色、目标、轻量、桥接、存储、登录、首访和迁移枚举求交。identity 仅列受管公开字段和固定锚点，服务名采用项目标识加 `-agent`，默认助手标识同名，显式值优先。保护模板来源、schema、外部签发方和现有应用清单。database 始终为 engine=postgresql 的对象，domains 列能力全集，revisions 每项含 domain、from、to、requires，privileges、timing、rollback、dba 指明授权、时机、回退和审阅材料。实际域以组合及受控目标为准，SQLite 不执行 PostgreSQL 动作。upgrade 列 S3。发布前与实际入口和声明逐项核对，非法或重复键、未识别协议和越界路径拒绝。

| 适用条件 | 输入、来源和处理 |
| --- | --- |
| 公共运行 | APP_ENV 只来自进程。原生按进程、私有 `.env.<E>` 优先级解析，存在的空白或非法值不退到低优先级。根显式传 PROJECT_ID、AGENT_ID、AGENT_AUTH_MODE、AGENT_API_PREFIX、所选开关与监听配置，核对已装配身份。SERVER_HOST、SERVER_PORT 沿用原生 127.0.0.1:15002、容器 0.0.0.0:8000。生产持久工作区、正式策略和已有可选资源要求不变 |
| PostgreSQL | POSTGRESQL_DATABASE_URL 继续采用 postgresql+asyncpg。完整 URL 不二次编码，按字段组装时用户名、密码、库名各自编码一次，验证 IPv6、中文、空格、@、%、#、冒号和斜杠往返。DATABASE_MIGRATION_MODE、DATABASE_TARGET_FILE 和 PROJECT_ID 加入运行白名单、示例及打包检查。已选 PostgreSQL 或带目标绑定时连接缺项阻塞。无库本机才保留原 SQLite 行为 |
| 轻量 | AGENT_LIGHT_ENABLED=true、AGENT_BRIDGE_ENABLED=false、AGENT_AUTH_MODE=required、AGENT_API_PREFIX=/api/agent。AGENT_ID 遵守现有字符规则。AUTH__WEB_ORIGINS 精确来源，生产 HTTPS。AUTH__COOKIE_PATH 含子站前缀并止于 /api，AUTH__COOKIE_PERSISTENT、AUTH__EXPIRE_MINUTES 沿用既有校验和默认。通用应用 API 位于 /api |
| 芯境 | 只投递给会话方。AUTH_LOGIN_MODE、XJ_ENTRY_ENABLED、XJ_FIRST_VISIT、XJ_LOCAL_MEMBER_IDS，按策略核对 XJ_BASE_ROLE_KEY。启用时 XJ_PUBLIC_KEY_FILE、XJ_KID、XJ_AUDIENCE、XJ_RESOURCE_CODE 必需，核实容器内密钥可读与实际解析。不得因缺项开放本地入口 |
| 桥接 | AGENT_BRIDGE_ENABLED=true，关闭轻量，required、/api。AGENT_ID 与对端 AGENT_BRIDGE_APP_ID 一致。核对 AGENT_BRIDGE_COOKIE_NAME、AGENT_BRIDGE_BASE_URL、AGENT_BRIDGE_TOKEN。令牌独立、非占位、可打印 ASCII 且不含逗号或空格，根只生成一次按侧投递。私有值冲突先停，不让进程覆盖掩盖冲突。仅非生产原生允许 HTTP 回环。开发 Compose 必须提供容器可达、证书链受信的 HTTPS origin，缺项提示改用原生回环或补可信地址，不接受服务名明文 HTTP 或禁用验签 |
| 模型 | OPENAI_BASE_URL、OPENAI_API_KEY、OPENAI_MODEL 任一缺失、空白或明确占位均视为未配置。local/test 推迟，production 阻断。现有模型参数、超时、上下文等非法值仍按原规则拒绝 |
| 受控任务 | DATABASE_MIGRATION_CREDENTIAL_FILE 仅迁移任务进程可收。FIRST_ADMIN_FILE 仅在需要开通的 first_admin 动作中接收。两个入口均禁止常规环境文件、公开值、命令行秘密、日志、构建物和常驻挂载，未选择该动作不要求输入 |

对齐 `app/framework/config/environment.py`、服务脚本、发布白名单与根声明。私有文件按数据解析，UTF-8 单行键值、注释和成对引号，禁止重复、NUL、跨行或命令展开。只投递已选项，保留自定义业务配置及注释。开发容器按受控显式输入、服务私有 `.env.<E>.compose.local`、可复用的同环境非地址项取值。根侧或服务适配器解析后按白名单注入，避免 Compose 对原文件二次插值。目标文件和公钥按容器内位置单独只读挂载。生产不复用开发覆盖。Git、Docker 上下文、源码包和根体检均保护私有路径。进程安装仅接收工具项，前端不接收服务端配置。

## 数据结构

### S1 归属和受控输入（D2–D4）

- 采用[归属协议 v1](../../../app-project-templates/.scratch/project-startup/protocol-v1/README.md)、[精确 DDL](../../../app-project-templates/.scratch/project-startup/protocol-v1/project-meta.sql)及[目标格式](../../../app-project-templates/.scratch/project-startup/protocol-v1/target.example.json)。实施时将原样 SQL 和本仓使用说明自包含于 `app/framework/db/protocol_v1/`，模板、离线源码和镜像均应可独立读取，构建与运行不依赖相邻仓。对照样例做契约测试，测试目标、账号和测试脚本不入包。
- 每服务独立、受忽略的 DATABASE_TARGET_FILE 绑定 format=1、project_id、environment、instance_id、database_name、database_id、approved_routes、dedicated、domains。仅非交互首次批准可缺 database_id。approved_routes 每项只含 host、port、server_addr、server_port、database_oid，核对连接端点、inet_server_addr、inet_server_port、pg_database.oid 和 current_database。跨机或生产还需受信 TLS 或部署方核准的代理映射。仅 URL、标签、库名或克隆所得 UUID 不足。容灾或克隆无法证明时要求提供方重新批准。
- project_meta.database_owner 单例含固定键、format_version、project_id、environment、instance_id、database_name、database_id 和创建时间。managed_domain 以 schema_name 唯一，含 database_id 外键、service_id、domain_id、engine、migration_role、runtime_role、approved_at。revision_stream 以 schema_name 和 stream_id 为键，记录历史位置、baseline、revision、target、requires_framework 和 state。managed_object 按域与流记录受审完整对象清单，kind、object_name 原值，约束和触发器另含 parent_name。工具表及其附属对象另按历史位置核对，隐式对象核对依赖。禁止以现库扫描结果代替受审清单。
- service_id=agent，domain_id 和 stream_id 各取本域 schema 名，engine=alembic、history_schema=本域、history_table=alembic_version。轻量与已有 application 会话负责方互斥，桥接不登记 light_app。独立库与应用库不共用 UUID。业务扩展登记前校验 `^[a-z][a-z0-9_]{0,62}$` 与保留名，旧版如下划线开头的自建域给独立接管提示。requires_framework 无依赖传 SQL NULL，否则为非空 JSON 数组文本，每项仅 schema_name、stream_id、revisions（非空、无重复的兼容修订字符串列表）。解析后忽略键顺序和排版，所有依赖同时成立，每项以工具版本精确命中其一。未知字段或流、重复键或依赖、类型错误、冲突、循环或不兼容均停止。升级前核对当前与计划版本，执行后复核真实历史。
- 可信元数据所有者调用 approve_domain 绑定实际 session_user 和批准角色，禁止借 SET ROLE 改变归属。后续不同迁移身份追加域须先由所有者批准。两个登录角色均获元数据 USAGE 与四表 SELECT，仅获准迁移角色执行本域 begin_stream、finish_stream。核对函数、索引、约束、固定 search_path 和 PUBLIC 权限，不允许其他角色改写登记或跨域 DDL。
- 迁移文件严格使用 UTF-8 JSON，字段 driver（postgresql+asyncpg）、host、port（整数 1–65535）、database、username、password、ssl（沿用已准许的连接策略）。按字段构造 SQLAlchemy URL，拒绝重复键、未知选项、空值、嵌入其他目标、非批准路由和不受控文件。生产运行角色和迁移角色以实际连接身份及受信映射核对，不能以文件中的声明自行指定授权对象。
- 首管一次性文件仅含 username、display_name、password、按需 xinjing_subject。仅任务身份可读的普通文件或受控 secret 投递，核对权限和归属，拒绝路径替换、链接逃逸和非预期字段。受控注入方在任务结束后撤除，服务不复制或删除部署方文件。终端隐藏输入不可用时禁止明文退化。

### S2 修订流与权限清单（D3、D4、D7）

当前锁定 Python 3.13.x、AgentScope 2.0.12、Alembic 1.20.1、SQLAlchemy 2.1.10、asyncpg 0.32.0，发布时重新由锁和实装包交叉核实。复用 SDK 包的 versions 与 metadata，禁止复制一条替代历史。发布清单按实装 SDK 读取唯一头并固化，运行不接受自行漂移的新头。框架保留从 0001_runs、两个 0005 分支经 0006 汇合至 0010_embedded_mcp_service 的完整图。轻量保留 light_0001、light_0002 及 db/v1.py、db/v2.py，芯境未开启也执行同一链。仅新增修订，禁止改写历史。

保留 `BusinessApp.database` 作为独立业务扩展声明，轻量身份另由装配方按选择注入，取消轻量对唯一业务槽的占用。旧的 light.schema 引用仅在明确轻量且为模板原声明时归一为身份域，不把任意同名声明当模板。扩展使用现有 BusinessSchema、TableGrant 和独立版本目录，新增兼容框架修订范围与各版本对象声明。禁止使用 public、系统、project_meta、agentscope、agent_app、light_app 或其他已登记域，禁止跨域依赖写入。业务加载前检查声明目录、对象归属、修订图和兼容范围，升级前后均须兼容。既有自建声明缺少依据时给出补充指引，不自动推断历史。

每个可接受起点和目标交付受管对象描述及权限变化，至少覆盖对象类型、属主、表列类型与可空性、默认、序列归属、键约束、索引、历史和固定角色定义。实现以 `db/permissions.py`、业务 grants 和真实 SQL 复核下表。S、I、U、D 分别为 SELECT、INSERT、UPDATE、DELETE。

| 类别 | 运行账号所需权限 |
| --- | --- |
| 连接与元数据 | CONNECT、所需 schema USAGE，获准归属、域、流及各自 alembic_version 仅 S。生产拒绝数据库或受管对象所有权、CREATE、可切换所有者、继承及 PUBLIC 间接 DDL |
| agentscope | agents、credentials 为 SIU，sessions、messages 为 SIUD。锁定 SDK 其余对象不默认开放 |
| agent_app | t_session、t_run、t_run_observation、log_run_step、t_tool_confirmation、t_write_operation 为 SIUD。log_tool_audit、log_tool_confirmation 按状态推进需 SIU，禁止 D。t_context_fragment、log_session_event、t_mcp_confirmation_jti 为 SID |
| light_app | member、role、login_session、xinjing_identity 为 SIU（含实际行锁），member_role、role_permission 为 SID，application_audit 仅 I，禁读改删 |
| 序列与扩展 | agent_app 上述除 t_mcp_confirmation_jti 外的十张表 id 序列及 light_app 的 member、role、xinjing_identity、application_audit 的 id 序列给 USAGE。按实际列解析，禁止为 setval 泛授 UPDATE。扩展按声明逐表逐序列授权 |

首建与增量仅由迁移身份在批准的步骤内执行精确 GRANT，或复核创建角色已预置的等价权限。按实际角色安全引用标识符。既有对象缺权在变更前列出，不借升级顺手修复。新增对象未分类或有效权限不符则事务失败。对不受信附加授权检查有效权限及角色成员关系，开发同账号仅豁免职责分离要求。锁定权限与实际操作不符时先复核调用方再调整，不整域放大授权。

### S3 轻量身份可升级清单（D7）

第一版 `upgrade.light_managed` 逐条使用以下服务根相对路径。下表为便于阅读省略共同前缀 `app/business/light/`。实际 JSON 写完整路径，无 glob、目录、反斜线、绝对路径、链接或上跳。

| 类别 | 文件 |
| --- | --- |
| 身份接口与策略 | `__init__.py`、`api.py`、`client.py`、`management.py`、`schemas.py`、`security.py`、`service.py`、`settings.py` |
| 芯境 | `xinjing.py`、`xinjing_schemas.py`、`xinjing_ticket.py` |
| 数据声明与已发布修订 | `db/__init__.py`、`db/v1.py`、`db/v2.py`、`db/versions/0001_light.py`、`db/versions/0002_xinjing.py` |
| 受控开通与指引 | 新增 `bootstrap_admin.py`、`db/versions/0003_reserve_member_id.py`，更新 `README.md` |

- 新基线中由新增 light_0003 在迁移事务内核验成员序列归属、步长、已用范围和下次值。只在全新保留编号尚未让出时以事务性 RESTART 将下一值前推至至少 2，不回退任何已用序列。已有异常成员或历史冲突停止。首管显式写 1，普通成员沿用序列，开通事务不需要 setval。旧 `db/initialize_admin.sql`、`db/link_admin.sql` 是手工运维脚本，未作为 Alembic 修订执行。新基线从交付中撤出并以新命令说明替代，旧工程保留现场并报风险，不把旧 SQL 纳入自动覆盖。
- `upgrade.business_roots` 为 `app/business`、`tests/business`。上述精确例外之外均保护，包括 `agent.py`、`access.py`、`foundation_client.py`、`tooling.py`、`prompts/`、`light/ledger.py`。业务修订放 `app/business/db/versions/`，业务接入建议放 `app/business/light_extensions.py`。前端 renderers、宿主生成文件、应用清单和私有配置保留独立保护。框架命令 `app/bootstrap_admin.py` 在业务目录外，按框架规则交付。
- 首个受管版本先将示例查询路由、数据响应、权限目录项、工具来源与复用策略从 api、schemas、management、service、client 提取到上述受保护扩展，由业务入口传给轻量模块。身份侧继续负责身份复核、权限判定、审计与默认拒绝，扩展只声明业务权限码、查询及校验回调，不能替换登录、管理和保留路由。管理权、通配权限、系统前缀不得作为普通业务权限注册。契约测试保持原示例 API、台账查询和权限独立。
- 两条升级入口（`scripts/template.py` 与初始化器）以可信模板旧版和新版清单为准，业务项目本地改写清单不扩大例外。先比对基线、工作文件、索引及目标。只更新旧版受管且与基线相同的文件。新版新增仅允许原路径不存在且目标受管，新增占位冲突、手工删除、路径类型变化、移出清单、缺旧清单或定制一律保留并报告。历史文件从首次发布起只核对不改写。未选轻量仍保护目录，不激活身份。独立挂载与子目录挂载均验证路径边界。升级前后快照排除仅本次核准的精确差异，未解决冲突禁止 finish 或推进完整基线。无可信基线只读体检和人工接管指引。

## 关键流程

### F1 首次绑定、空库和校验

1. setup 只准备配置、依赖和离线检查，不连库，不预造 UUID。根 dev 对所有已选服务先 check，再由会话方先 prepare，Agent 后 prepare，所有选中服务均准备成功才按序 start。启动筛选单服务时只准备该服务。本机 SQLite 只在正常启动按原工作区 `.storage/agent.sqlite3` 打开，保留单进程锁、同版历史与损坏保护。显式选库失败禁止切换。
2. PostgreSQL inspect 使用只读事务核实服务端版本、编码、真实库名、连接角色、主节点、路由和实例证据。先查全库目录，再查所选域。覆盖非系统 schema、表、分区、序列、索引、视图、类型、函数及关联对象。只排除可证明的系统对象、按扩展登记与依赖识别的成员、受信元数据及匹配其他已登记服务清单的对象。不得因对象同属扩展所在 schema 或同名而放行。目录不全、元数据类型、约束、属主、记录数或格式异常均停止。
3. 无归属仅允许无非豁免对象的专库，空预建域核实所有权。首次展示脱敏实例、库名、项目、环境，确认后仅保留批准证据，不预分配 UUID。F2 锁内确认仍空才随机分配并在同一事务写入归属。提交后以运行连接复读成功再受限原子新建本机绑定。已有登记、并发第二方及中断后补存文件均核对证据并复用登记值，不重复分配。同库各服务各自保存目标，禁止读取他方文件或替换冲突绑定。无终端时仅接受等价受控文件，首次完成后由部署方安全收取实际绑定。
4. local 已确认专库默认 auto。test 默认 validate，确认独立后由向导选择 auto，不能确认时禁止自动写。生产默认 validate，显式 auto 走 F3。disabled 仅外管，跳过内置迁移和版本检查，仍核对连接、运行访问、业务和登录通道，报告 external，不产生已验证版本声明。禁止通过 disabled 触发自动接管。未知模式在连接前停止。
5. 每次 validate 直接只读比对归属、已选域登记、实际工具头、发布清单、S2 结构与权限。禁止调用会初始化元数据的 Alembic 命令。已管域缺历史、残缺组合、未知或超前修订、漂移、未批准多头、额外对象、非可信历史、执行中状态均阻断。仅在已证实同项目且允许追加时，完整空白的新域可加入计划。不能将已丢失的登记域当新域。只读状态与健康探针均不执行写测试。

### F2 迁移、并发和恢复

1. auto 与独立迁移执行同一计划。对照批准的来源、目标、域、修订清单及依赖，核实建域、对象所有权、授权能力。先在全部连接只读预检，未通过不得调用迁移工具。生产必需两种身份，开发专库允许同一账号。多连接均须证明同库。
2. 迁移和运行各保留一条固定物理会话，禁止事务池、断线自动重连及隐式换连接。两端各自获取不同的一次性正 63 位随机 bigint 会话 advisory 锁，避开现有 Agent 锁。双方从 pg_catalog.pg_locks 核对 locktype=advisory、对端 pg_backend_pid()、本库 OID、classid/objid 对应完整键高低 32 位、objsubid=1、mode=ExclusiveLock 及 granted。显式释放后双向确认记录消失。冲突、不可见、失连或不同目标均拒绝。挑战不替代部署目标与实例证据。首建时无元数据也须完成。
3. 迁移会话以有界等待获取整库双 int 会话锁 `(1095782476,1)`。在同一物理连接的新事务内沿用单 bigint `AgentDB1` 事务锁。统一先库后域。锁内以新快照复查 F1、实际权限和全部依赖，避免读到等待前旧状态。无待执行步骤时不重写归属、权限、种子和版本。锁超时立即诊断，不得无界重试。
4. 通过同一已验证连接，在事务内建立或核验 project_meta、按 S1 批准缺失域，逐域 begin_stream 登记获准的 preparing 区间，首次 p_from 为 SQL NULL。按 S2 建缺失 schema 并执行 SDK、框架、轻量、业务修订。沿用 `db/alembic/env.py` 注入的外层事务及每域独立版本表，按已核准的具体目标头调用。同步逐对象授权并核对结构、实际角色有效权限、工具历史和登记后 finish_stream 置 ready。已 preparing 不重复 begin，仅核准同一计划并证明已提交前缀、结构及权限后方可继续。禁止修订自行提交、换连接或执行事务外 DDL。
5. 事务提交后仍持整库锁，用运行连接新事务复读实际归属、登记、版本、结构与权限。另建物理连接时重新核对路由与同库证明。完成或失败均显式释放会话锁并销毁专用连接。事务前或事务内失败无接管残留，提交后复读失败保持不就绪，复核真实状态后只执行未完成步骤。发现他仓未完成登记时等待其受控恢复，禁止代为推进。不得 stamp、清库、手改历史或自动回退。

### F3 生产短任务、交接与交付

- 默认 validate 在常驻运行身份下核验，凭据存在也不触发 auto。常规生产配置拒收迁移和首管秘密。独立升级走 db-migrate → 必要时 admin-init → validate 启动。显式 auto 每次运行生产预检，再由部署启动器启动短任务执行 F2，成功且短任务退出才启动 Web。缺首管不启动，独立开通后重走启动流程。缺凭据、启动器不可隔离或直接以 auto 运行 Web 均失败。同版 auto 也不能跳过身份和同库证明。
- 按 v1 由受信部署启动器持有本次进程或作业句柄，生成一次随机挑战，核对服务、环境、项目、实际目标 UUID、版本、全部目标头和任务退出码。通过本次私有管道（原生）或本次独立 job 的关联结果（容器）核对后立即销毁任务句柄及输入，仅启动本次受管运行单元。挑战与结果不进入公共 JSON 或日志。运行侧以一次性继承管道或受管私有通道核对本次交接并独立只读验证。超时、对端不符、陈旧或重放均失败。禁止复用成功文件、只信环境开关或将 auto 改写为 validate。
- 原生扩展 `deploy/source/agent.service.in` 与 Linux 生命周期脚本。部署方托管启动器、迁移任务与常驻单元分离，迁移任务独立 OS 身份和只读短时凭据，运行身份无权读取源文件，启动器不持有明文。直接运行缺少隔离编排时拒绝并给独立迁移指引。每次受托管重启均回到启动器，避免常驻进程继承任务环境、描述符或可读目录。
- 生产 `deploy/compose/deploy.sh` 和编排以同版单镜像创建一次性任务，secret 仅挂任务，运行容器只有运行配置、目标、公钥、工作区和一次性交接通道。任务退出核实后销毁一次性资源。auto 覆盖现有直接 restart 策略，托管方重启完整流程，禁止复用旧任务容器。开发 Compose 另行走 prepare，容器内写绑定时只挂服务自己的受控绑定目录，不挂整份源码和宿主私有目录。
- 对齐 `scripts/release.py` 的 Git 归档选择、源码包白名单、Dockerfile 显式 COPY、忽略规则与部署材料。运行内容置于 app 下或逐项加入清单，含 startup.json、批准版本图、权限清单、轻量与扩展修订、独立命令、DBA 材料。模板挂载含双端脚本，Linux 正式源码包含所需原生脚本，镜像直接用 Python 模块。离线 wheels 核对 SDK 版本目录确实存在。沿用现有 Python 和数据库依赖，预期增加脚本、清单与 SQL，实际包体及部署角色和托管要求随验收记录。
- DBA 交付按域和批准起止版本给出顺序、SQL、角色、归属、锁影响、预检与核验、支持工具版本、备份及恢复。现有修订包含动态查询和在线连接，静态 SQL 默认仅审阅。对无法离线渲染的步骤提供同版受审等价 SQL 与动态条件，逐条对照隔离库在线执行结果，完整变更必须走配套 db-migrate。无需额外商业工具。失败先隔离流量，核对旧版本兼容性或从已验证备份恢复到另行核准目标，复验后切换。

### F4 首管开通与恢复（D5）

1. 独立入口只接受轻量正式身份和有效通道配置。用运行连接核验目标、数据库与固定角色。首管不属于修订，db-migrate 不创建账号。admin-init 事务按整库锁 `(1095782476,1)`、首管锁 `(1095782476,2)` 顺序有界获取并复查。校验成员、角色、绑定、权限、序列和已有芯境关联。Web 启动复用相同只读状态判定，不等待首管输入。
2. 无成员、无绑定或身份残留、固定角色 1 为 admin 且通配权限正确、普通角色无管理通配、序列避开保留号时为 pending。已有有效成员 1、唯一角色 1 绑定归该成员、口令格式和指定通道有效时为 ready，立即返回，不读取新秘密。指定身份若已提供且与记录冲突，或存在普通成员但无首管、停用、错绑、异常权限、通道无效等均 blocked，输出独立核查指引，不补绑或重置。
3. pending 时只在受控终端或一次性文件读取输入。交互等待前释放数据库锁，收到输入后在新事务按同顺序重锁复查。对并发已完成方只做核验，不覆盖其结果。用户名、显示名沿用 1–30 字符、非占位、无首尾空白等规则。口令依现有 security.hash_password 校验并散列。写成员 1、成员角色 (1,1)、必要的指定主体关联和追加审计，同一事务复核通过再提交。失败回滚，结构保留，重新运行同一入口即可恢复。审计只记动作、结果和必要标识。
4. 本地、芯境加指定本地首管、仅芯境分别沿用 `service.local_allowed`、`verify_admin` 和 `verify_xinjing_admin` 的规则。仅芯境须先完成公钥、入口、签发方与预关联核验。严格复用主体长度、原值及唯一键规则。首访只在启动核验完成后接受，继续按 pending、prelinked、base_role 处理。普通成员创建、芯境首访及授权路径共同禁止绑定保留号和管理角色。重启不回填普通成员助手权限，首跳失败不借旧 Cookie 放行。
5. 在 `app/bootstrap.py` lifespan 中完成数据库及登录通道检查后才允许 SDK 初始化、运行恢复和对外就绪。已选必需资源及身份策略仍须满足原检查。失败按已有生命周期逆序释放，禁止 Web 自助注册或领取。直接调用 admin-init 与前台 prepare 均可在无 Web 状态下完成。

### F5 模型能力与对话模块（D6）

- `framework/config/settings.py` 统一计算模型配置完整性。现有 `/health` 与获准的 `GET {prefix}/app` 只增加或沿用布尔 model_configured。保留 viewer_key、no-store 和原有业务信息。local、test 健康允许 false，生产 check、直接启动、镜像和原生健康均要求 true，缺字段或非法类型不放行。不得为缺模型创建模拟密钥或关闭其他依赖。
- `framework/api/access.py` 先验证 Cookie 或 Bearer、会话、应用和助手准入及浏览者标记。创建、追问和 retry 先核验目标会话或运行归属、原上下文权限及输出类型，再在接收运行前阻止缺模型请求。沿用 401、403、404、viewer_changed、access_unavailable 等既有语义。合法请求统一返回 503 和顶层 code=model_not_configured、detail=模型尚未配置，暂时无法发送。不产生运行、消息、会话、模型或工具副作用。获准历史、停止和只读订阅继续原有检查。登录、管理和非对话业务不依赖模型。
- **先验原型。** 实施前更新本仓 [chat-entries.html](../../docs/prototype/chat-entries.html) 的可直接打开状态，模拟正常、缺模型、无准入、恢复。独立页、侧栏、内嵌和悬浮均在输入区持续显示统一提示，禁发同时保留输入和历史，窄屏、键盘和读屏可识别。记录页面操作、结果与平台确认。原型核验通过才改对话 UI，不改宿主工程。
- `frontend-module/core/api.ts` 在 AppInfo 加入布尔字段，首次打开与 provider 复核采用同一来源，独立更新能力且不因能力变化丢失草稿或历史。未知状态禁止提交并提示状态未核实，禁止用健康探针绕过准入。viewer_key 变化、退出及撤权沿用原清理。后端 503 仅按专属 code 更新能力，不能把所有 503 误作缺模型。恢复时重新打开或合法复核成功才能解锁。
- `core/hooks/useConversation.ts` 对 send 及 retry 在改动草稿或乐观状态前统一拦截，连同自定义回调和推荐问题覆盖。保留 stop。组件 Conversation、Composer、TurnItem 和共享入口按同一能力显示提示与禁用态。核心不引用宿主、样式或 renderers。已有 API 客户端即使绕过界面也必须由服务拦截。实际模型可达性另用一次成功回复证明。

## 测试设计

采用 TDD，先从公开入口建立失败用例，再实现最小路径。优先复用下列现有测试和固定样例。独立验收记录版本、环境、命令或步骤、通过与拒绝结果及脱敏证据，工作树和固定提交分列。所有真实环境与浏览器结果当前均未验证。

| 规格与故事 | 设计和验收 | 公开行为与必要的内部检查 |
| --- | --- | --- |
| D1，1、2、5、18 | M2、M3，A01、A11 | Windows/Linux 服务脚本、fast/test_environment、test_preflight、test_lifecycle 对照新版协议和样例，覆盖含空格目录、无终端、进程覆盖、占位、切换环境、私有配置保留、脱敏、无落盘与容器地址。按锁和交付包检查版本与安装收据 |
| D2、D3，3–9、11、17 | S1、S2、F1、F2，A02、A03、A04、A07、A09、A10 | test_storage_startup、test_store_migrations、test_store_postgres、test_sqlite_storage。真实隔离库比较操作前后目录和历史，覆盖并发、旧库、已登记同库新增域、扩展对象、漂移、未知头、丢锁、提交中断、外管和 SQLite 路径。分别由 Java、Python 先建，Agent 后加，并验证应用后端可复读 Agent 登记，反向隔离不互改 |
| D4，8–11、18 | S1、S2、F2、F3，A04、A05、A11 | test_release、test_container、test_compose_deploy 及授权专项。真实双连接同库、异址、同名错库和克隆，运行身份实测业务与拒绝 DDL、序列重置及改审计。对照首次和新增对象版本、DBA 材料与真实历史。核查进程环境、挂载、权限、重启、短任务退出、旧成功结果重放及撤除凭据 |
| D5，3、4、11–14 | S3、F4，A02、A06、A08 | test_light_database、test_light_application、test_xinjing_database、test_xinjing_light。并发开户、芯境首访与开通竞争、绑定前后中断、异常角色、仅芯境、指定本地与停用路径。以登录、成员管理和拒绝访问复核数据库结果 |
| D6，14–16 | F5，A07、A10 | test_runs、test_access、test_history_access、test_light_composition、test-host 浏览器回归和派生项目。交叉测试无模型、配置完整但调用失败、真实回复、换人、撤权、本人历史、四入口与仅 API，分别断言请求与持久化结果 |
| D7，4、5、17、18 | M1、S2、S3、F3，A07–A09 | 本仓模板发布和升级入口、初始化器差异样例、派生项目。检查两版本文件保护、旧修订不可变、三域及业务历史保留、依赖拒绝、独立安装后执行和未选功能无激活。对照协议原件与包内副本，断开相邻仓路径复验 |

## 待确认问题

1. 平台已确认 S3 精确例外、light_0003 预留编号、业务扩展位置及两个升级入口。新项目缺少受审清单时禁止启用自动例外。
2. 共享 DDL、目标路由、依赖编码和启动交接遵循平台 v1。首管一次性文件指针统一为 FIRST_ADMIN_FILE，生产部署启动器的私有通道须在目标托管环境核验。未验证隔离前不得开放该环境的 auto。
3. [13 张工单](issues/)粒度与依赖已通过。跨仓协议变化先回平台，不擅自改动其他仓。真实 PostgreSQL、模型、Linux、浏览器、镜像、芯境等专项按授权分开记录。原型与实施评审由平台主对话统筹。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-28 | 平台通过设计及工单，确认机读协议、归属 v1 和首管受控开通 | 规格评审通过后对齐三仓职责与验收 |
