# 01 · 在服务内提供轻量应用操作

Status: ready-for-agent

Blocked by: 无。[配置约定](../design.md#平台装配约定)已确认。可用隔离路由与事务替身先行。

## 交付

承接[规格 L1](../spec.md#testing-decisions)和[数据与登录](../design.md#数据与登录)。应用负责人独占 `backend/app/business/light/`、`backend/tests/business/test_light_application.py`、`backend/tests/business/test_light_database.py` 和本单记录。包内保留部署说明、首管受控初始化样例和 `db/versions/`。不改框架迁移或相邻仓。

给 02 提供业务域 `schema: BusinessSchema`、`load_settings(environ)`、`build_router(settings)`（路径不含 `/api`）、`LocalClient(settings, begin)` 和异步 `verify_admin(begin)`。`begin` 为无参异步事务上下文工厂。路由与适配器共用登录、授权和工装数据逻辑。接口按[进程内对接](../design.md#进程内对接)，可独立用替身验证。按[复用边界](../design.md#复用边界)移用输入输出模型和 PY1 样例，运行及测试不得从服务目录外读取。

## 验收

先在 `backend/` 运行 `.\service.ps1 test -q tests/business/test_light_application.py tests/business/test_light_database.py` 的单个关联节点，记录首个失败、修复及复验。离线使用 TestClient、受控时钟和可回滚事务替身。

- [x] 核对[四项认证](../../../../app-project-templates/standards/auth-contract.md)和[管理、台账表](../../../../app-project-templates/.scratch/foundation-local/design.md#管理与示例-api)。两种渠道分别登录、me、改密、退出。网页只收 HttpOnly Cookie，Path 跟随站点，生产 Secure，共享终端不跨重启。重复、混用、跨渠道、来源错误、额外字段、锁定和存储异常无越权或误撤。
- [x] 复用 [PY1 P1–P4](../../../../app-project-templates/.scratch/foundation-python/spec.md#验收)。验证首管、两类管理人、普通成员、目标保护、分页、重名、无效关联和整组清空。两权可各自增删，撤权后不先调 me 即生效。验证成功审计失败回滚、拒绝可追溯、日志脱敏。
- [x] 复核同人两次登录、换号与签发失败、71 小时和满 72 小时、短期限、停用与签发交错、重复停用、启用后旧引用无效。按[四种目标](../../../../app-project-templates/standards/agent-access-v1.md#按一次登录复核)校验本地调用，引用不能当凭据。更换数据后网页与在用查询同源，不能从展示文本取状态。
- [x] 离线核对业务元数据、单头和授权声明。
- [ ] 获准的独立空 PG 库另验迁移、缺授权拒启、首管缺失与重复初始化、序列、并发改密与停用、真实审计回滚和重启。未获准时单列待验。

## 验证记录

2026-12-27，Windows，子模块 main 工作树。实现位于 [light](../../../backend/app/business/light/) 和 [部署说明](../../../backend/app/business/light/README.md)，含 [首管样例](../../../backend/app/business/light/db/initialize_admin.sql)。五个装配入口按原签名交付。业务和助手共用登录、实时权限与结构化台账，不导入相邻仓运行时代码。

- 在 `backend/` 首跑 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_application.py::test_login_channels_and_logout_body`，收集失败 `ModuleNotFoundError: No module named 'app.business.light'`。补齐业务包后该节点及迁移声明首轮 2 项通过。
- 最终复验 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_application.py tests/business/test_light_database.py`，25 项通过，1 条依赖 nacos 的 Pydantic 弃用警告。仅 TestClient、SQLite 内存事务替身、可控时钟与故障注入。未启动服务、访问真实数据库或调用模型。
- [应用用例](../../../backend/tests/business/test_light_application.py) 对照 PY1 P1–P4、R01/R02 和 access v1 四种目标。请求响应模型和三条工装来自 PY1 的 `system/schemas.py`、`system/tooling.py`，测试首管和成员在本地生成。核对 12 路径 14 操作、网页和 API、角色分授与保护、无效路径和非空退出不变更状态。验证到期前 1 秒与截止点、停用版本交错、签发审计失败不恢复旧登录、拒绝及撤权、按运行与调用编号关联、台账替换与敏感字段排除。
- [数据用例](../../../backend/tests/business/test_light_database.py) 通过异步连接的 `run_sync` 执行单头同步修订，核对固定角色、空成员、异常首管拒启、PG DDL 编译、授权声明与初始化样例关键语句。未在真实 PG 运行 SQL，锁、权限、序列及重启仍待专项验证，故保留本单原状态。同端口装配与导出联验归 [02](02-composition.md)。

### R03 · 2026-12-27 工作树修复，待复验

- [x] 按[首次部署](../../../docs/first-deployment.md#一个数据库一个应用账号)修正[轻量应用说明](../../../backend/app/business/light/README.md)。独立迁移、启动、重启和读写共用一个应用账号。保留各域 `USAGE`、`CREATE` 及升级已有对象所需权限。独立迁移成功后由 DBA 一次性初始化首管，重启不重复执行。未修改框架检查或装配。
- [x] 离线核对 [bootstrap](../../../backend/app/bootstrap.py)、[数据库启动](../../../backend/app/framework/db/startup.py)和[迁移](../../../backend/app/framework/db/migrations.py)。在 `backend/` 用 `.venv\Scripts\python.exe -B -E -` 从标准输入执行五个断言场景。用连接替身模拟 PG 权限、锁与 SDK、框架域，SQLite 内存库实际执行 `light_app` 的 Alembic 升级。首次 `bootstrap.migrate()` 和已到单头后的 `runtime_database()` 各模拟一次缺 `CREATE`，均在锁内报 `requires pre-created schema light_app with USAGE and CREATE`，三个域均未执行升级。授权齐全时，独立迁移在无首管时通过，注入测试首管后两次进入运行数据库上下文均按三域顺序升级、校验，随后 `verify_admin` 通过。五次都使用相同连接配置。
- [x] 在 `backend/` 运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/framework/test_store_migrations.py::StartupTests::test_upgrade_and_verification_use_the_application_engine tests/framework/test_business_database.py::MigrationTests::test_missing_business_table_or_sequence_permission_blocks_startup tests/business/test_light_database.py::test_migration_and_administrator_guards`，3 项通过，仅有 nacos 的 Pydantic 弃用警告。
- [ ] 本轮未连接真实服务、数据库或模型。实际 PostgreSQL 建库授权、首管 SQL、升级与进程重启仍归上方实库专项。

### R04、R05 · 2026-12-27 工作树修复，待复验

- [x] 修复前在 `backend/` 执行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_application.py::test_action_denied_before_validation_and_hashing tests/business/test_light_database.py::test_bad_light_config`，共 17 项失败。无管理权访问非法页长、非法路径、空对象、合法开通请求依次返回 400、400、400、403。配置错误首词未指向相应键，异常 IPv6 来源还会回显主机。
- [x] R04 在[应用路由](../../../backend/app/business/light/api.py)解析参数及正文前执行[动作授权](../../../backend/app/business/light/management.py)，读写事务内重新核验原登录及动作。四例均返回 403，逐条按操作者、动作和请求号核对 403 审计，正文读取、密码散列均为零次。授权后前三例 400，合法创建 200。读取正文后撤销管理角色，事务内返回 403 且目标仍启用。
- [x] R05 在[轻量配置](../../../backend/app/business/light/settings.py)区分具体配置项，捕获来源解析错误。10 个键的 16 项非法输入均校验异常首词及不回显配置值，含生产 HTTP、端口越界和非法 IPv6。导入、实际 `--check` 和导出由 [02](02-composition.md) 复验。
- [x] 在 `backend/` 执行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_application.py tests/business/test_light_database.py::test_bad_light_config`，29 项通过，1 条 nacos 的 Pydantic 弃用警告。沿用离线 TestClient 和内存事务替身，未访问真实服务、数据库或模型。

### R06 · 2026-12-27 工作树修复，定向复审与 PostgreSQL 复验通过

- [x] **先复现**　在 `backend/` 运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_application.py::test_logout_before_grant`，三个参数均失败。在[平台预验](../platform-verification.md)的交错顺序下，工具判定、历史复用和在用工装查询都未抛出预期的 `PermissionError`。
- [x] **修复**　[LocalClient](../../../backend/app/business/light/client.py) 保留首次登录校验和原有审计流程，随后调用 [Access.reference_profile](../../../backend/app/business/light/service.py)。在读取权限的同一条 SQL 内核对应用、环境、原登录引用、成员编号、启用状态、签发版本和未撤销状态，取回该登录的到期时间，在判权和取数前检查。无有效登录拒绝为 401，登录有效而权限不足仍为 403。未增加查询次数或行锁，保留公开签名与原登录期限。
- [x] **离线回归**　`.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_application.py` 16 例通过，含上述三例。使用内存 SQLite 与 ASGI 请求，A、B 原先仅有助手权，三项均拒绝。A 首次读取后退出，确认 `me` 401，再补授台账权。在途及后续 A 均拒绝，无台账读取，无成功审计。B 仍可按新权限判定及查询。自审后补充无角色断言，单跑同文件 `::test_current_grants_and_ledger` 通过，清空角色后应用登录仍有效，助手拒绝。仅有既有 nacos 依赖的 Pydantic 弃用警告。
- [x] **自审**　按本次修改前的工作树对照项目规范和 [01 进程内对接](../design.md#进程内对接)，未发现待修复项。用连接替身和 SQLAlchemy PostgreSQL 方言离线编译实际权限查询，核对同一语句包含原登录条件和授权字段，无 `FOR UPDATE` 或 `FOR SHARE`。未启服务、连接实库或调用模型。
- [x] **平台复验**　[第 4 轮定向复审](../review.md)通过。[PostgreSQL 17 复验](../platform-verification.md#r06-定向复验)保留原有的登录查询后暂停点，并增加查询执行前的对照。Cookie 和 Bearer 两渠道共 12 项通过，旧请求无取数、无成功审计，另一登录仍可用。
