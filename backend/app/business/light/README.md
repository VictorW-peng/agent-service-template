# 同端口轻量应用首次部署

本模块只随轻量组合启用。使用本服务的 Python 环境、连接池和迁移入口。每个应用、每个环境独占 PostgreSQL 库。生产对外使用 HTTPS。

## 配置与数据库权限

1. 在服务根目录配置 `POSTGRESQL_DATABASE_URL`，由进程指定 `APP_ENV`。启用 `AGENT_LIGHT_ENABLED=true`、`AGENT_AUTH_MODE=required`、`AGENT_BRIDGE_ENABLED=false`、`AGENT_API_PREFIX=/api/agent`，显式设置 `AGENT_ID`（英文字母、数字、下划线或短横线）。设置 `AUTH__WEB_ORIGINS` 为逗号分隔的精确来源，含协议及实际非默认端口，不含路径。
2. 设置 `AUTH__COOKIE_PATH=/api`，子站如 `/tools/` 用 `/tools/api`。Cookie 名为 `app_session_<AGENT_ID>_<APP_ENV>`。固定有效期 `AUTH__EXPIRE_MINUTES` 默认 4320，公用设备用 `AUTH__COOKIE_PERSISTENT=false`。代理只去站点前缀，保留 `/api/agent/` 和应用白名单路径，二者同端口。探活用 `/api/agent/health`。
3. **独立迁移、服务启动、重启和日常读写共用 `POSTGRESQL_DATABASE_URL` 指定的同一个应用账号。** DBA 创建 PostgreSQL 14+ 的 UTF8 空库，指定应用账号为库所有者。连接目标库后预建业务域，例如 `CREATE SCHEMA light_app AUTHORIZATION app_agent;`，将 `app_agent` 换成实际应用账号。应用账号需能在库内创建缺失的 `agentscope`、`agent_app`。DBA 凭据仅供受控部署使用。

三个 schema 均应保留 `USAGE`、`CREATE`，应用账号还须能读写各自的 `alembic_version`，并具备后续修订所需的表、序列和索引所有权或等效权限。下表仅列出 `light_app` 业务表和序列的运行权限，不能替代上述迁移权限或 SDK、框架的读写权限。

| 表 | 表权限 | id 序列 |
| --- | --- | --- |
| member、role、xinjing_identity | SELECT、INSERT、UPDATE（行锁） | USAGE |
| member_role、role_permission | SELECT、INSERT、DELETE | 无 |
| login_session | SELECT、INSERT、UPDATE | 无 |
| application_audit | INSERT | USAGE |

## 首次迁移与首管初始化

1. 在服务根目录用目标环境的配置及应用账号执行 `python -m app.migrate`。命令取得迁移锁，检查业务域后按 `agentscope`、`agent_app`、`light_app` 的顺序升级，提交后核验版本、表和运行权限。`light_0001` 创建六张业务表和三个固定角色，`light_0002` 增加芯境身份表。所有轻量应用沿用同一迁移链，不创建默认成员。独立迁移无需已有首管。
2. 在受控终端使用本服务的解释器生成指定首管的散列。运行 `python -c "from getpass import getpass; from app.business.light.security import hash_password; print(hash_password(getpass()))"`。将散列视为敏感值，仅通过受控渠道交给 DBA，不写入代码、普通日志或命令行参数。
3. 迁移成功后、首次启动前，DBA 在同一目标库使用独立 psql 会话，由部署密钥工具提供变量 `admin_username`、`admin_display_name`（均 1–30 字符，无首尾空白）和 `admin_password_hash`。关闭命令回显和会话历史，避免记录敏感语句。从服务根目录仅执行一次 `\i app/business/light/db/initialize_admin.sql`。脚本锁表后确认尚无成员及成员角色绑定，核对预置 admin 角色与权限，校验输入，绑定首管并校正成员序列。遇错回滚并终止会话，核实库和输入，禁止覆盖已有成员。
4. 选用芯境时先按下节开通首管通道。用原应用账号启动服务。数据库初始化通过后，服务还会核验首管启用状态、密码散列格式及唯一的 admin 绑定。核验失败时拒绝启动。通过后核对 `/api/agent/health`，再用指定首管登录。

首管先创建角色并分配成员。成员管理、角色管理分授，普通角色仅可授台账查看与助手使用。助手查在用工装必须同时具备两权。登录到期、退出或停用后需重新登录，撤权立即影响下一次复核。

## 可选芯境首管通道

首跳登记、成员预关联和 DBA 预关联使用相同的主体规则。完整 `sub` 非空，按 UTF-8 最多 1024 字节，不含 NUL 和首尾空白，不截断、不修剪。此上限用于模板兼容 PostgreSQL 唯一键和 Oracle 列，与完整票据的 8192 字符上限分开计算。首管只有芯境通道时，启动会核验已绑定主体。待授权确认传入的 `expected_sub` 与原记录精确比较，不匹配返回 409。

`AUTH_LOGIN_MODE=local` 沿用原登录。`AUTH_LOGIN_MODE=xinjing` 时，local 环境保留本地登录。test 和 production 的 `XJ_LOCAL_MEMBER_IDS` 默认空，仅开放指定且有本地口令的成员登录和改密。启动前至少落实一种首管通道。

- **指定本地首管**　将首管编号 `1` 显式加入 `XJ_LOCAL_MEMBER_IDS`。关闭 `XJ_ENTRY_ENABLED` 时仍执行名单限制。
- **预关联首管**　启用入口并配好本应用的公钥和核验配置。DBA 独立核实首管账号与完整芯境主体，迁移及首管初始化成功后，在目标库的受控 psql 会话中由部署工具提供 `admin_username`、`admin_subject`、`app_id`（当前 AGENT_ID）和 `environment`（当前 APP_ENV）。关闭命令回显、历史和敏感语句记录，从服务根目录仅执行一次 `\i app/business/light/db/link_admin.sql`。脚本锁表核对指定首管，仅在双方均未登记时写入关联与审计。`\gset` 要求恰好一行，已有记录或核对失败时中止，回滚并退出会话，勿覆盖绑定。

首管不通过普通成员页关联。其他成员默认首次访问登记待授权，管理员核实完整主体后再开通或关联，列表仅显示摘要。接入时新本地账号禁用 `xj-` 前缀，纯芯境成员没有本地口令。已关联成员始终按原编号和当前权限访问，停用和撤权不会触发重新授予。

## 重启与升级

每次启动都会再次执行迁移和校验。即使已是最新修订，迁移锁内仍先检查 `light_app` 存在并且应用账号同时具备 `USAGE` 和 `CREATE`。缺任一项都会在升级三个域之前报 `PostgreSQL migration requires pre-created schema light_app with USAGE and CREATE`。核对目标库和实际连接账号，修正授权后用原命令重启。服务不会自动补授权或切换到 SQLite。

升级前备份，核对已有对象的所有权与授权。沿用原连接和修订历史，正常重启或升级均不重跑首管脚本。配置预检不执行迁移，不能代替启动验证。
