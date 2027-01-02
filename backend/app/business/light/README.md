# 同端口轻量应用首次部署

本模块仅在启用轻量应用模式时生效，与 Agent 后端共用 Python 环境、数据库连接池和迁移入口。每个应用、每个环境独占一个 PostgreSQL 数据库；生产环境对外须使用 HTTPS。

## 配置与数据库权限

1. 在服务根目录配置 `DATABASE_TYPE=postgresql` 与 [startup.json](../../../startup.json) 声明的连接分字段，由进程指定 `APP_ENV`。启用 `AGENT_LIGHT_ENABLED=true`、`AGENT_AUTH_MODE=required`、`AGENT_BRIDGE_ENABLED=false`、`AGENT_API_PREFIX=/api/agent`，并显式设置 `AGENT_ID`（仅含英文字母、数字、下划线或短横线）。同时将 `AUTH_WEB_ORIGINS` 设为逗号分隔的精确前端来源（含协议与非默认端口，不含路径）。
2. 设置 `AUTH_COOKIE_PATH=/api`（子路径部署如 `/tools/` 设为 `/tools/api`）。会话 Cookie 名为 `app_session_<AGENT_ID>_<APP_ENV>`，默认有效期 `AUTH_EXPIRE_MINUTES=4320`（公用终端设 `AUTH_COOKIE_PERSISTENT=false`）。反向代理只剥离站点前缀，同时保留 `/api/agent/` 与应用接口路径，健康探活使用 `/api/agent/health`。
3. 配置 `PROJECT_ID` 与服务私有的 `DATABASE_TARGET_FILE`。先由 Infra 分配 PostgreSQL 14+ UTF8 专库与单一应用账号；核准目标后，服务依次管理 `agentscope`、`agent_app` 与 `light_app`（迁移与运行共用同一账号），按[单账号 PostgreSQL 审阅规则](../../framework/db/protocol_v2/README.md)校验归属、历史与权限。测试与生产默认 `validate`，连接失败时拒绝启动。

轻量应用运行所需的逐对象权限如下（各域均需 `USAGE`，工具历史表仅需 `SELECT`）：

| 表 | 表权限 | `id` 序列权限 |
| --- | --- | --- |
| `member`、`role`、`xinjing_identity` | `SELECT`、`INSERT`、`UPDATE`（行锁） | `USAGE` |
| `member_role`、`role_permission`、`xinjing_ticket_jti` | `SELECT`、`INSERT`、`DELETE` | 无 |
| `login_session` | `SELECT`、`INSERT`、`UPDATE`、`DELETE` | 无 |
| `application_audit` | `INSERT` | `USAGE` |

## 首次迁移与首管初始化

1. **核准与迁移**：本机在服务根目录执行 `.\service.ps1 prepare local` 或 `bash service.sh prepare local`，核对连接入口、实际库名与 OID（若存在端口映射，一并核对服务端地址）。批准后完成结构校验与 `light_0001..light_0004` 迁移（预留成员编号 1 给首位管理员，不预置默认账号）。云端或容器场景由部署方提供受控目标文件。
2. **交互式开通首管**：按终端提示依次输入首位管理员用户名、显示名、按需的芯境主体及密码（终端不回显）。密码须为 8 至 256 字符且 UTF-8 编码不超过 72 字节，不能全为空白、含 NUL 或使用占位值；密码不合规时仅提示原因并重问密码，取消后可用 `admin-init` 继续。
3. **非交互式开通首管**：仅向 `python -m app.bootstrap_admin` 或 `service.* admin-init` 进程提供一次性 `FIRST_ADMIN_FILE`（UTF-8 JSON，含 `username`、`display_name`、`password` 及可选 `xinjing_subject`）。部署方负责限制文件权限并在开通后立即撤除，严禁写入长期配置或命令参数。
4. **生产顺序**：生产环境独立迁移完成后，以运行身份依次执行 `admin-init`、`db-validate` 与启服。已存在有效首管时重跑不会再次询问输入，普通成员自编号 2 起分配；异常停用或错绑须单独核查，开通命令不会重置口令或重授权限。

首位管理员登录后应先创建角色并分配权限：成员管理与角色管理分开授权，普通角色仅授予台账查看与助手使用权限（助手查在用工装须同时具备两项权限）。登录过期、退出或停用后须重新登录，撤权在下一次复核立即生效。

## 可选芯境首管通道

首跳登记、成员预关联与 DBA 预关联统一采用非空完整 `sub` 校验（UTF-8 不超过 1024 字节，不含 NUL 或首尾空白，不截断不修剪；独立于 8192 字符票据上限）。待授权确认传入的 `expected_sub` 与原记录精确比对，不一致返回 409。

启用芯境入口时，`AGENT_ID` 最多 128 个字符。芯境票据的 `jti` 必须非空，UTF-8 不超过 512 字节，且不含 NUL 或首尾空白。验票通过后，服务在解析成员身份前独立提交消费记录。同一应用和环境内，重复使用有效票据会跳转至 `login#xj-error`，不会签发 Cookie。待授权、拒绝或登录失败后，请从芯境获取新票据。

每次验票通过后最多清理 128 条已过期的消费记录，签发和退出会话时各清理最多 128 条已过期的登录会话。清理范围限于当前应用和环境。

`AUTH_LOGIN_MODE=local` 使用本地登录；`AUTH_LOGIN_MODE=xinjing` 时，`local` 环境仍保留本地登录，而 `test` 与 `production` 仅允许 `XJ_LOCAL_MEMBER_IDS` 名单内且已设本地口令的成员本地登录。启动前至少须为首管落实以下一种通道：

- **保留本地首管**：将首管编号 `1` 显式加入 `XJ_LOCAL_MEMBER_IDS`（即使关闭 `XJ_ENTRY_ENABLED` 仍生效）。
- **预关联芯境首管**：配置好芯境入口与公钥后，在首次开通时填入经核实的完整 `xinjing_subject`，成员、角色、关联与审计将在同一事务提交。

首管不通过普通成员页关联；其他成员首次访问登记待授权，管理员核实完整主体后开通或关联，新本地账号禁止使用 `xj-` 前缀。

## 重启与升级

每次启动均独立复核数据库目标与首管登录通道。生产默认只读校验（`validate`），显式 `auto` 会在已绑定服务的启动与托管重启时持锁执行增量迁移。升级前先备份并核对归属、修订与权限，只用受管修订，勿手工执行审阅 SQL。业务查询、权限声明与工具策略位于受升级保护的 `../light_extensions.py`，台账示例位于 `ledger.py`。
