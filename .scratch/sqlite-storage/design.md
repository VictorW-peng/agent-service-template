# SQLite 存储兼容设计

规格：[spec.md](spec.md)　·　MVP 任务 01　·　M09-02 会话历史与状态持久化

**启动命令始终不变，存储由环境变量决定。** 在项目根目录的 `.env` 或进程环境中修改连接配置，用原命令重启即可切换。进程环境变量优先。应用不提供选库命令、命令行开关或额外的存储类型变量。

| 环境变量配置 | 应用行为 |
| --- | --- |
| `POSTGRESQL_DATABASE_URL` 未设置或留空 | 默认使用文件型 SQLite。若应用通过模板声明了业务表，提示需要 PostgreSQL 并停止启动 |
| 填写 `POSTGRESQL_DATABASE_URL` | 使用 PostgreSQL。迁移、权限校验和应用读写使用同一账号。连接、迁移或权限校验失败时停止启动 |

选库后向上层交付同一份引擎和连接地址。SQLite 只保存 Agent 运行数据，由模板初始化文件、校验结构和协调写入。业务团队自行接入的数据源不参与选库。

## 模块与接口

### 已确认范围与现状差异

对照[规格的实现决策](spec.md#implementation-decisions)、[术语表](../../docs/GLOSSARY.md)和[现行运行规则](../../docs/current/agent-service.md)，已确认的三种使用场景均有对应规则。未发现需要重新裁决的方向分歧。下表列出旧约束、实际缺口和本次处理。

| 依据 | 当前行为或容易误解的地方 | 本次处理 |
| --- | --- | --- |
| [ADR 0009](../../docs/adr/0009-agent-storage-selection.md)、规格「统一入口与选库规则」 | 开发命令、镜像都启动 `app.main:app`，但默认装配只打开 PostgreSQL。测试传入 SQLite 工厂会绕过此处 | 只替换默认选库逻辑。正式部署使用 PostgreSQL 是配置要求，程序不根据环境名称、容器或前端目录推测部署方式 |
| [ADR 0004](../../docs/adr/0004-business-code-ownership.md)、规格「运行和业务边界」 | 业务表有独立迁移历史，仍与框架共用 PostgreSQL。注册业务路由和注册业务表是两件事 | 只看 `BusinessApp.database`。声明模板业务表必须有 PostgreSQL。仅注册路由、工具或接入外部系统不触发该要求 |
| [ADR 0005](../../docs/adr/0005-business-agent-execution.md)、[ADR 0006](../../docs/adr/0006-stream-before-persistence.md) | SDK、模板和业务步骤分别提交。读到回答不代表本轮已成功 | 沿用成功检查点和中断恢复流程。仅数据库事务需要协调，不把整轮运行放在写锁内 |
| [ADR 0008](../../docs/adr/0008-answer-replay-window.md) | 正文增量回收仍待实施 | 保持当前回放和删除语义，不新增清理任务 |
| 规格「本地文件和写入」 | 文件测试工厂直接建表。SDK 使用外部引擎时跳过自己的 SQLite 外键设置，模板还关闭了 SDK 自动建表和迁移 | 由 SQLite 适配器在 SDK 启动前处理两套元数据、结构校验和每条物理连接的外键设置 |
| 规格「常规交付」 | `aiosqlite` 只在开发依赖组，镜像导出依赖时使用 `--no-dev` | 将现有驱动移入运行依赖，保持原镜像、入口和卷布局。增加 Python 驱动包，无需另装数据库进程 |

### 接口选择

以两个请求同时向一个空闲会话提问为例。两者都可能先读到“无活动运行”。SQLite 不能靠现有的 `SELECT … FOR UPDATE` 让第二个请求等到第一个提交后再读。若只靠唯一索引兜底，冲突可能成为数据库异常，调用方收不到 409 和活动运行标识。

| 方案 | 接口、接缝和适配器 | 调用方收益与维护代价 |
| --- | --- | --- |
| 单连接池 | 沿用 `(engine, url)`，SQLite 池一次只借出一条连接 | 改动集中在建引擎处。快照、SDK 读取和写入全部排队，持连接期间再次取连接会一直等到超时 |
| 读写双池 | 返回含 `snapshot()`、`write()` 和读写引擎的数据库对象，SDK 历史读取另行绑定 | 可以独立控制读写。装配、Store、SDK 历史读取和测试工厂都要理解两套生命周期 |
| **共享引擎，短写事务** | 保留 `(engine, url)`，在 Store 内部集中区分写事务与一致读取。SDK 用同一文件的数据库锁协调 | 调用方沿用现有接口。改动局限在启动和事务入口。新增模板写操作必须经写事务入口，测试要覆盖并发受理 |

选第三种。启动模块对外只暴露获取和释放可用数据库的接口，调用方无需了解文件格式、迁移顺序或驱动设置。写事务的接缝放在 Store 读取会话状态之前，覆盖从检查到提交的完整过程。已有的 SDK 与模板事务可以分开提交。

### 目标位置和依赖方向

下表路径相对仓库根目录。后端模块均位于 `backend/app/` 下，表中省略此前缀。

| 位置 | 职责及允许的依赖 |
| --- | --- |
| [bootstrap.py](../../backend/app/bootstrap.py) | 唯一装配点。从 `framework.agentscope.schema` 取得 `sdk_schema()`，连同业务声明交给默认工厂。原样保留显式注入的 `database()` 和已有 `postgres_database(business=None)` 包装 |
| [framework/db/startup.py](../../backend/app/framework/db/startup.py) | `runtime_database` 只读取 `POSTGRESQL_DATABASE_URL` 选库。`postgres_database` 管理一个引擎，供启动迁移、校验和运行共用。选库与配置错误先于任何 SQLite 文件操作 |
| [framework/db/migrations.py](../../backend/app/framework/db/migrations.py) 和 [permissions.py](../../backend/app/framework/db/permissions.py) | 保留迁移锁、分域修订历史和运行权限校验。`TableGrant` 声明应用所需权限，不触发跨账号授权、回收或所有权变更 |
| `framework/db/sqlite.py`（新增） | SQLite 适配器。接收 SDK 元数据和绝对路径，依赖同模块的 `schema.metadata`、错误类型及 SQLAlchemy。负责连接设置、初始化、核验和释放 |
| [framework/config/paths.py](../../backend/app/framework/config/paths.py) | 提供 `workspace_directory() -> Path`，沿用 `AGENT_WORKSPACE_DIR`。由 SQLite 适配器和 SDK 工作区共用，解析时不创建目录 |
| [framework/db/errors.py](../../backend/app/framework/db/errors.py) | 沿用 `DatabaseStartupError`。为 `database_stage` 增加仅限关键字的数据库名称参数，默认仍为 PostgreSQL。只对 PostgreSQL 提取合法 SQLSTATE |
| [framework/db/store.py](../../backend/app/framework/db/store.py) | 增加内部写事务入口，复用现有只读视图。保留 `Store(engine, app_id)` 及全部运行存储契约 |
| [framework/agentscope/service.py](../../backend/app/framework/agentscope/service.py)、[storage.py](../../backend/app/framework/agentscope/storage.py) | 沿用外部引擎、原工作区和 SDK 读写。保持 `create_tables=False`、`auto_migrate=False`。SDK 适配器无需导入数据库适配器 |
| [backend/pyproject.toml](../../backend/pyproject.toml)、`backend/uv.lock` | 保留现有 `aiosqlite>=0.22.1` 约束，调整依赖归属并更新锁文件。保持 AgentScope 2.0.12，不顺带升级其他包 |

继续执行 [test_imports.py](https://github.com/VictorW-peng/agent-service-template/blob/41c1a2ddd3063371e1916b8f10d516275da95dda/backend/tests/framework/test_imports.py) 的分层规则。数据库模块可以引用配置和运行契约，不能导入业务实现、AgentScope 包或框架的 AgentScope 适配器。初始化所需的 SDK 元数据仍由 [sdk_schema()](../../backend/app/framework/agentscope/schema.py) 提供。运行模块、HTTP 路由、业务包、前端均无需判断数据库类型。

### 调用契约

- `runtime_database(sdk, business: BusinessSchema | None = None) -> AsyncContextManager[tuple[AsyncEngine, str]]` 是默认启动接缝。与现有 PostgreSQL 接口一样，`sdk` 由装配点传入，数据库模块不跨层导入其类型。SQLite 分支只传递 `sdk.metadata`。
- `sqlite_database(sdk_metadata: MetaData, path: Path) -> AsyncContextManager[tuple[AsyncEngine, str]]` 是内部适配器。返回前检查文件可写性和[模板生成的结构](#初始化与兼容性)。返回的 URL 与引擎指向同一文件。用 `URL.create` 和绝对文件名构造引擎，避免手拼 Windows 盘符、斜杠和转义字符。
- `create_app(..., database=None)` 的注入契约不变。显式提供工厂时仍调用无参工厂，供已有测试使用。常规启动始终调用 `runtime_database(sdk_schema(), business.database)`，不从启动脚本、命令行或容器入口传入存储类型。
- `python -m app.migrate` 仅对环境变量已配置的 PostgreSQL 执行独立迁移，不设置或切换应用存储。缺少 PostgreSQL 连接时仍报错。两种存储均随服务启动完成初始化，无需先运行这个命令。
- `Store._write() -> AsyncContextManager[AsyncConnection]` 只持有一次短事务。进入后检查连接方言，SQLite 在首条业务 SQL 前执行 `BEGIN IMMEDIATE`。PostgreSQL 继续使用原 `engine.begin()` 和已有锁。退出时由上下文提交或回滚，不把连接交给模型、工具或其他异步任务。

## 数据结构

### 文件位置与身份

每个应用工作区使用一个固定文件 `<工作区>/.storage/agent.sqlite3`。沿用 SDK 工作区的解析规则，显式目录按启动时的工作目录转为绝对路径，未设置时使用 `.agent-workspace`。现有开发脚本和文档均从 `backend/` 启动，默认文件为 `backend/.agent-workspace/.storage/agent.sqlite3`。Compose 继续使用卷内的 `/service/workspace`。跨工作目录启动时应指定同一个绝对工作区。数据库放在 SDK 分配给各 Agent 的子目录之外，删除单个会话不会触及它。

保持应用清单、`AGENT_PRINCIPAL_ID` 和 `AGENT_ID` 的现有身份计算及可见性过滤。切换身份不改文件名。切换 PostgreSQL 后不读取或修改本地库，切回原工作区和身份即可看到原历史。启动日志仅记录选中的数据库类型及 SQLite 的绝对文件位置。路径中的控制字符转义，禁止输出数据库 URL、密码、模型密钥或未处理的驱动异常。

### 表和约束

SQLite 使用同一个 `main` 库。引擎设置 `schema_translate_map={"agent_app": None}`，只在该引擎上生效。SDK 元数据本身未限定 schema。建表前按 SQLite 实际名称检查两套表和显式索引是否重名。使用既有 [SQLAlchemy 元数据](../../backend/app/framework/db/schema.py) 的 SQLite 整数主键、JSON 类型和索引定义，不复制模型或修改全局元数据。

| 数据 | 必须保留的约束和用途 |
| --- | --- |
| SDK 元数据 | 按当前 SDK 元数据创建全部声明表及索引，包括消息、会话、Agent 和凭据记录。通过 SDK 读回上下文所需的消息和状态，不向模板表复制一套 SDK 记录 |
| `t_session` | 会话标识唯一。`revision` 表示最新已提交事件序号，`context_head_run_id` 只指向成功运行。删除标记先控制可见性 |
| `t_run` | 保留运行、输入消息的唯一标识、成功快照、业务上下文和重试关联。`uk_t_run_active` 对状态 1、2、3 的记录按会话唯一 |
| `log_session_event` | 保留会话内序号唯一约束和按会话、启动标识、来源标识去重的约束。已有事件按相同来源重复提交时沿用原回执 |

### 初始化与兼容性

SQLite 的兼容保证只覆盖同一版本模板初始化生成、之后未经人工修改的结构，包括 SDK 和模板各自的表、列、索引及约束。应用正常写入会话、消息和事件后，重启必须能继续使用原文件。人工增删表或列、改默认值、索引或约束均超出范围，无需判断这些改动能否继续使用，也无需保证逐一拒绝或修复。

1. 先确认选中 SQLite。建立专用父目录，拒绝目录占用目标文件、不可写路径及无法识别的文件。用同一适配器打开目标文件，记录本次打开前文件是否已存在。单工作区只允许一个服务进程使用，MVP 不提供多进程协调。
2. 在异步引擎首次取连接前，为 `sync_engine` 注册物理连接创建回调。事务外设置 `PRAGMA foreign_keys=ON` 并读回确认，驱动锁等待设为 5 秒。不注册全局 `begin` 回调。新文件采用 SQLite 默认回滚日志。当前开发环境 SQLite 3.51.0 在官方列出的 [WAL 重置问题影响范围](https://www.sqlite.org/wal.html)内，首版不启用测试工厂所用的 WAL 模式。
3. 首次创建时，在同一连接上用 `engine.begin()` 管理提交和回滚，先显式执行 `BEGIN IMMEDIATE`，再通过 `run_sync` 依次执行 SDK 和模板元数据的 `create_all`。完成结构检查并写入 `PRAGMA user_version=1` 后一次提交。失败回滚，保留现场并提示处理。不可依赖驱动对 DDL 自动开启事务，参见 [SQLAlchemy 的 SQLite 事务说明](https://docs.sqlalchemy.org/en/21/dialects/sqlite.html#transactions-with-sqlite-and-the-sqlite3-driver)。
4. 已存在的文件先核验，禁止先执行 `create_all` 补表。格式号 1 代表本版 SQLite 结构，独立于应用版本、PostgreSQL 的 Alembic 修订。未标记、未知版本、损坏或首次创建中断留下的不完整文件，均保留并拒绝启动。此前仅有测试注入库，MVP 不将这些文件自动认领为应用库。
5. 格式号匹配后，按两套元数据核对 `main` 中模板生成的表、列名、SQLite 类型亲和性、可空性、必要默认值、主键、外键与唯一键。核对显式索引的列、唯一性及活动运行索引的过滤条件，忽略 SQLite 内部对象和自动索引名。检测到模板结构不完整时拒绝启动。无需为人工添加的列推断默认表达式的语义或验证写入能力。模板后续发生破坏性结构变更时同步递增格式号，不自动迁移。
6. 既有库通过检查后，结束检查事务。另开短事务，尝试写回相同的 [user_version](https://www.sqlite.org/pragma.html#pragma_user_version) 并主动回滚，检验文件和日志目录是否可写。释放连接后再允许 SDK 初始化。出现结构不兼容时，提示停服、备份整个 `.storage` 目录并将原目录移开，确认后重新启动以创建新库。路径或权限错误优先提示修正配置。程序不自动清空、改名、覆盖或另选文件。

## 关键流程

### 启动与关闭

1. 业务声明和本地工具校验通过后，在应用生命周期内读取本次启动配置。严格按[规格选库表](spec.md#统一入口与选库规则)判断，只有未设置或空串算未填写。非空空白、非法 URL 均交给配置校验。未填写且声明了模板业务表时提示需配置 PostgreSQL。
2. 连接非空时，[PostgreSQL 适配器](../../backend/app/framework/db/startup.py)只创建一个引擎。获取迁移锁后依次升级 SDK、模板和已声明的业务域。提交后使用同一引擎核对修订、表和应用账号所需的表及序列权限，再交给运行层。服务关闭或初始化失败时释放引擎。任一阶段失败均停止启动，禁止切换到 SQLite。
3. SQLite 分支按「初始化与兼容性」执行。启动异常通过 `DatabaseStartupError` 报告数据库类型、阶段及安全提示，异常转换只包围初始化步骤，不跨越交付引擎后的运行期。失败时同样释放已创建的引擎。
4. 向 SDK 和 Store 交付同一引擎，保留 `engine.begin` 作为既有业务事务工厂。依次打开工具目录和 SDK、初始化 Agent、创建 Runs、执行 `Runs.restore()`。恢复先完成待清理的删除，再处理中断运行。成功后才开始接收请求。启动和关闭都不改变健康检查响应字段。
5. 关闭时沿用 `Runs.close()`，待在途任务和受理核对结束，再退出 SDK 和工具上下文，最后由数据库适配器释放引擎。SDK 使用外部引擎，不单独创建或释放第二个引擎。

### 事务与并发

沿用 Python 3.13 和现有驱动事务模式。显式区分以下事务，避免在 [Store](../../backend/app/framework/db/store.py) 已发出 `BEGIN` 后再次开事务。

| 路径 | SQLite | PostgreSQL |
| --- | --- | --- |
| `_admit`（含重试）、`bind`、`append`、`stop`、`finish`、`delete`、`purge` 各批次和最后删除 | 统一经 `_write()`。先取得写入资格，再读活动运行、当前序号或终态，写完即提交 | 原有行锁、受理锁及批次提交方式不变 |
| `snapshot`、`event_page`、`stream_head` | 继续用 `_read_view()` 显式 `BEGIN`，一次读完同一视图 | 保留只读可重复读 |
| `execution`、`run_snapshot` | 在现有 `engine.begin()` 内先显式执行一次 `BEGIN`，再进行多次读取，保留会话可见性和关联检查 | 保留原 `_locked_run` 行锁路径，不移到 PG 只读事务 |
| 单条查询、SDK 消息和状态保存、SDK 分批删除 | 短连接或原 SDK 事务，写入由同一文件的 SQLite 锁协调。SDK 不参与模板事件序号计算 | 保持原有实现 |

两个并发请求到达时，第一个在事务内受理并写入事件，提交后才派发。第二个取得写锁后重新判断，若前一运行仍活动则抛 `Busy`，HTTP 返回 409 和该运行标识。若已结束，按新的会话状态受理。不同会话的模型推理和工具执行可重叠，事务内不等待模型、工具、订阅消费或另一次数据库借用。写入资格和提交阶段可能等待其他连接，参见 [SQLite 事务](https://www.sqlite.org/lang_transaction.html)和[回滚日志锁定规则](https://www.sqlite.org/lockingv3.html)。

锁等待超时、写入中断或连接故障走已有存储错误路径，禁止换库和重放模型或工具。受理阶段数据库不可用返回 503，不派发运行。提交回执丢失时沿用 `AdmissionUnconfirmed` 与 [Recovery](../../backend/app/framework/runtime/recovery.py) 核对。仅沿用现有可识别来源的提交重试，不扩大重试范围。取消或异常退出事务时回滚并归还连接。

### 保存、重启和续问

沿用 [Runs](../../backend/app/framework/runtime/runs.py) 和 [Sessions](../../backend/app/framework/runtime/sessions.py)。提交事件和递增会话序号在同一事务内完成。正文预览不推进恢复游标。SDK 回复、状态和必要业务步骤完成后，`finish` 在一个事务中保存成功快照、推进会话起点并写入终态事件。读 SDK 标题和终稿后仍复查可见性与游标。

例如 A、B、C 已成功，重试 B 从 A 开始。若 B′ 的 SDK 状态已保存但模板终态尚未提交就退出，恢复后 B′ 为 `interrupted`，下一轮从 C 继续。若 B′ 已提交成功，下一轮从 B′ 继续。两种情况下都保留原历史，不自动重发输入、调用工具或执行归档。

### 实施与回退顺序

1. 先补齐运行依赖、SQLite 适配器和文件兼容性测试。使用真实临时文件验证两套表及重复打开，保持 PostgreSQL 修订不变。
2. 接入 Store 短事务和并发回归，再切换默认工厂。保留测试注入能力和 PostgreSQL 独立迁移入口。同步调整首次启动、重启、失败和切换用例。
3. 更新 [README](../../README.md)、[配置示例](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/.env.example)、[首次部署准备](../../docs/first-deployment.md)和[业务开发指南](../../docs/business-agent.md)。说明只配模型的启动方式、实际文件位置、备份与重建、正式环境配置及两类业务接入。默认工作区已有 Git 忽略规则。复核 [.gitignore](../../.gitignore) 和 [.dockerignore](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/.dockerignore)，针对自定义工作区仅补充 `**/.storage/agent.sqlite3` 和 `**/.storage/agent.sqlite3-*` 的排除规则，不忽略其他业务文件。
4. 切回 PostgreSQL 时停服、保留本地文件、配置原连接并重启。若回退到仅支持 PostgreSQL 的模板版本，须先恢复 PostgreSQL 配置。此变更不新增 PostgreSQL 修订，不需要回退业务库结构。两种操作均不搬迁 SQLite 历史。

## 测试设计

### 入口和隔离

主验收使用常规 `app.main:app` 启动和 HTTP/SSE。复用 [可控模型与事件补读](../../backend/tests/support/runs.py) 和 [重启脚本](../../backend/tests/check_restart.py)。新增 `backend/tests/framework/test_storage_startup.py` 覆盖未注入数据库的启动路径，新增 `test_sqlite_storage.py` 集中验证文件和事务约束。用 `TestClient` 走完整生命周期，并保留跨进程重启验证。

测试在导入应用前设置隔离的工作区和身份，禁用真实 Nacos 配置。SQLite 子进程通过 `PYTHON_DOTENV_DISABLED=1` 隔离开发机配置，显式移除继承的 `POSTGRESQL_DATABASE_URL`，另测空串。进程内已加载的配置须在环境隔离上下文中覆盖。配置优先级另用受控配置文件验证。测试模型只替换模型传输，常规启动和重启续问不传 `database=`。

重启测试也只用一条命令。调整 `check_restart.py`，移除旧的选库参数、向子进程转发该参数的逻辑和直接注入 `records.db` 的工厂，同步更新脚本帮助与 README。保留强退控制点，确保创建及两次重启使用同一工作区、身份和环境。已有 [HTTP 测试工厂](../../backend/tests/support/http_fixture.py) 可供其他隔离测试复用。仅测试 Store 的内存库不承担文件持久化验收。

重启脚本沿用专用测试变量 `STORE_TEST_POSTGRESQL_URL`，防止误用开发机或正式环境的连接。父进程构造隔离环境，禁用本地配置文件并移除继承的 `POSTGRESQL_DATABASE_URL`。仅当测试变量已填写时，才将获准的专用测试库连接作为子进程的 `POSTGRESQL_DATABASE_URL`。子进程和常规应用走同一套选库逻辑。应用本身不读取测试变量。核对实际数据库类型，未提供专用库时只记录 SQLite 结果，PostgreSQL 验收保持未执行。

### 行为覆盖

编号按[验收清单](spec.md#验收清单)和[用户故事](spec.md#user-stories)原顺序。验证结果见规格和对应工单。人工改表的历史测试结果仅供追溯，不作为 SQLite 兼容性验收条件。

| 验收项 | 用户故事 | 设计落点 | 外部行为与验证方法 |
| --- | --- | --- | --- |
| 01 首次启动 | 1、2、5 | 默认工厂、文件初始化 | 对空工作区分别测试未设置和留空。核对日志位置、受理 202、最终 `completed`，会话、运行、事件可查 |
| 02 常规交付 | 1、3、17 | 依赖、镜像与启动说明 | 本机和镜像分别固定各自的启动命令与参数，只更改环境变量验证两种存储。核对启动脚本和镜像均未传入数据库类型 |
| 03 正常重启和补读 | 6、7、10 | 共享文件、SDK 状态和恢复游标 | 在模板自动生成且结构未改动的库中保存唯一标记和中途游标。同版本、同一身份重启后核对快照、终稿和 SSE 后缀，通过下一次模型请求确认标记确实进入上下文 |
| 04 异常重启 | 6、7、8、9 | 恢复顺序、终态提交 | 复用 `accepted`、`partial`、`preview`、`sdk-saved`、`committed` 五个窗口。核对二次重启结果一致、工具记录与调用次数、未保存末段和成功起点 |
| 05 停止、失败和重试 | 8、9、10 | `_admit`、`finish`、删除清理 | 复用 `test_runs`、`test_archive` 与 `test_store_purge`，覆盖旧问题重试的来源、实际模型输入、停止或失败后的追问、删除后重启仍不可见 |
| 06 并发与写入 | 10、11 | 写事务和只读视图 | 对空闲会话同时提交两次提问，在模型端暂停获准的请求直至两次受理均返回，预期一个 202 和一个带正确标识的 409。不同会话同时到达模型端，交错保存与补读，分别核对序号、正文和终态 |
| 07 缺少模型配置 | 12 | 现有运行受理与历史读取 | 去掉模型配置重启原库，原会话可读，发起运行返回 503，无新增历史 |
| 08 本地库异常 | 5、13 | 格式检查及文件保护 | 使用不可写位置、损坏文件、缺失或未知格式号的文件，核对拒绝启动、原文件及标记保留、无替代库。访问失败提示检查路径、权限或锁，格式异常提示备份及重新初始化 |
| 09 PostgreSQL 配置或连接异常 | 4、5、17 | 选库和迁移校验 | 复用 `test_store_migrations`，覆盖非空非法值、连接不可用、迁移失败及所需权限不足。核对日志及完整异常链无凭据，本地标记和文件位置未改变 |
| 10 PostgreSQL 回归和切换 | 3、6、7、17、18 | 环境变量、存储隔离 | 在获准库验证同一账号启动迁移、权限校验和运行读写，复测迁移锁、独立迁移及重启。固定命令、参数、工作区和身份，依次留空、填写、清空 PostgreSQL 连接变量。核对 SQLite → PostgreSQL → 原 SQLite 的标记可见性，并验证进程环境覆盖本地配置 |
| 11 模板业务表 | 14、15、17 | `BusinessApp.database` | 复用 `test_business_database` 和设备示例的声明。无 PostgreSQL 时先失败，配置后按独立 schema 迁移、检查权限和读写，原会话保留 |
| 12 业务组自接数据源 | 16、18 | 路由和工具扩展 | 用现有业务扩展访问受控外部接口，不注册业务表。两种 Agent 存储下都能查询，独立业务连接不参与模板选库 |

### 内部约束与执行检查

| 约束 | 独立检查 |
| --- | --- |
| 选库与依赖方向 | 将 PostgreSQL 连接与模板业务表声明的四种有无组合逐一送入默认工厂，验证只进入选定适配器或在连接前拒绝。执行 `test_imports`，核对数据库层没有反向导入 SDK、业务包或 HTTP 路由 |
| 引擎与文件 | 同时借出两条物理连接读取外键开关，核对同一文件、两套表和约束。覆盖含中文及空格的路径、两个工作区互不影响、正常关闭和启动失败后文件句柄可释放。核对 Git 与镜像均不含测试数据库 |
| 初始化原子性 | 在第二套表创建时注入失败，检查没有已提交的半套表或有效格式号。核对正常初始化生成的活动运行索引及其过滤条件。所有故障样本只使用测试自建文件 |
| 事务与恢复 | 用独立连接在小批写入提交前读旧视图，结束读事务后放行写入，再读新视图。持外部写锁超过等待上限，确认受理返回 503 且无残留记录、未调用模型。释放锁、取消或抛错后下一笔写入能完成。复测同源事件去重、受理回执丢失、停止与完成竞争、分批删除。跨连接测试必须用文件库 |
| PostgreSQL 行为保留 | `test_store_postgres` 用两个连接验证写锁期间的快照和事件补读。单独核对迁移锁、各域修订及账号权限，不用 SQLite 结果替代。运行现有独立迁移命令时验证未配置 PG 不会创建 SQLite 文件 |

执行顺序如下，后端命令均从 `backend/` 运行。

1. 在未设置 `STORE_TEST_POSTGRESQL_URL` 的隔离测试环境中运行 `uv run --locked python -m unittest discover -s tests` 和 `uv run --locked python tests/check_restart.py`。记录 SQLite 结果及跳过项。
2. `uv export --offline --locked --no-dev --no-emit-project --no-hashes` 核对运行依赖包含 `aiosqlite`。用现有镜像构建和启动流程验证非开发依赖可实际启动，核对 [Dockerfile](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/Dockerfile) 和 [Compose](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/compose.yaml) 的单进程及工作区约定。
3. 将 `STORE_TEST_POSTGRESQL_URL` 指向已获准、已迁移的专用 PostgreSQL 测试库，使用步骤 1 的相同命令复测，核对实际数据库类型。独立迁移另按[首次部署准备](../../docs/first-deployment.md)配置专用库的 `POSTGRESQL_DATABASE_URL` 后验证。记录结果时隐藏凭据。
4. 在对应工单与规格记录版本、命令、结果和跳过原因。未获准使用的实例不连接，未执行项不勾选。浏览器回归按影响范围选用，主验收保持后端与 HTTP/SSE。

## 待确认问题

没有影响实施方向的未决项。文件名、SQLite 格式号、锁等待时间和事务入口是本设计选定的实现细节。评审时重点核对既有文件保护、并发受理及正式部署漏配时的行为。真实 PostgreSQL 验收所用的专用实例及授权在执行前核实。

评审结论见[评审记录](review.md)，验收状态见[规格清单](spec.md#验收清单)。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-18 | 初稿，明确默认选库、SQLite 文件格式、并发控制和验收映射 | 支持仅配置模型的单机开发，保持 PostgreSQL 与业务扩展契约 |
| 2026-12-18 | 明确只按环境变量选择存储，固定启动及重启测试命令 | 消除测试参数与应用配置之间的歧义，切换存储无需换命令 |
| 2026-12-18 | 根据用户决定，将 SQLite 兼容保证限定为模板自动生成且未经人工修改的结构，同步验收 03、08 | 保证同版本重启和异常文件保护，人工改表后的行为不纳入交付范围 |
| 2026-12-18 | 按用户决定统一 PostgreSQL 账号，调整选库表、启动流程及验收 01、09、10、11 | 部署只需配置一个连接，所选账号负责迁移和运行 |
