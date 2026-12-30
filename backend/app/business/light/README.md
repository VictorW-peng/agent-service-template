# 同端口轻量应用首次部署

本模块只随轻量组合启用。使用本服务的 Python 环境、连接池和迁移入口。每个应用、每个环境独占 PostgreSQL 库。生产对外使用 HTTPS。

## 配置与数据库权限

1. 在服务根目录配置 `DATABASE_TYPE=postgresql` 和 [startup.json](../../../startup.json) 中的连接分字段，由进程指定 `APP_ENV`。启用 `AGENT_LIGHT_ENABLED=true`、`AGENT_AUTH_MODE=required`、`AGENT_BRIDGE_ENABLED=false`、`AGENT_API_PREFIX=/api/agent`，显式设置 `AGENT_ID`（英文字母、数字、下划线或短横线）。设置 `AUTH_WEB_ORIGINS` 为逗号分隔的精确来源，含协议及实际非默认端口，不含路径。
2. 设置 `AUTH_COOKIE_PATH=/api`，子站如 `/tools/` 用 `/tools/api`。Cookie 名为 `app_session_<AGENT_ID>_<APP_ENV>`。固定有效期 `AUTH_EXPIRE_MINUTES` 默认 4320，公用设备用 `AUTH_COOKIE_PERSISTENT=false`。代理只去站点前缀，保留 `/api/agent/` 和应用白名单路径，二者同端口。探活用 `/api/agent/health`。
3. 配置 PROJECT_ID 和服务私有 DATABASE_TARGET_FILE。先由平台分配 PostgreSQL 14+ UTF8 专库和登录角色。确认开发专库后服务负责建立 agentscope、agent_app、light_app。迁移和运行使用同一登录。按[数据库交付说明](../../framework/db/protocol_v2/README.md)验证归属、历史和权限。测试和生产默认 validate。已选库连接失败时拒绝启动。

轻量应用的逐对象运行权限如下。工具历史只需 SELECT，各域需 USAGE。

| 表 | 表权限 | id 序列 |
| --- | --- | --- |
| member、role、xinjing_identity | SELECT、INSERT、UPDATE（行锁） | USAGE |
| member_role、role_permission | SELECT、INSERT、DELETE | 无 |
| login_session | SELECT、INSERT、UPDATE | 无 |
| application_audit | INSERT | USAGE |

## 首次迁移与首管初始化

1. 本机在服务根运行 `./service.ps1 prepare local` 或 `bash service.sh prepare local`。核对连接入口、库名和 OID。若另列 PostgreSQL 服务端地址和端口，也要核对代理或端口映射。批准后完成结构校验和所需迁移。云端、容器或无终端场景由部署方提供受控的真实目标文件。light_0001 创建业务表和固定角色，light_0002 增加芯境身份表，light_0003 预留成员编号 1。没有默认账号。
2. 按提示输入首位管理员用户名、显示名、按需提供的芯境主体，最后输入密码。终端不回显这些内容。密码须为 8 至 256 个字符，按 UTF-8 编码后最多 72 字节，不能全为空白，不能包含空字符（NUL）或使用模板占位值。密码无效时终端说明原因，只需重输密码。按 Ctrl+C 取消，之后可用 `admin-init` 继续。
3. 非交互开通时，仅向 `python -m app.bootstrap_admin` 或 `service.ps1 admin-init local` 的进程提供 `FIRST_ADMIN_FILE`。UTF-8 JSON 仅含 `username`、`display_name`、`password` 和按需的 `xinjing_subject`。密码规则相同，文件校验失败时命令退出，修正文件后重试。部署者负责限权、挂载并在动作后撤除文件，禁止将开通信息写入长期环境、普通配置或命令参数。
4. 生产独立迁移后使用运行身份执行 admin-init，随后 db-validate 和实际启动。无管理员时 prepare 非零退出，已完成的结构保留。中断后重跑，已有有效首管不再请求输入。停用、错绑、普通成员残留或登录通道失效须独立核查，开通命令不会修复、重置口令或重新授权。普通成员从编号 2 起。

首管先创建角色并分配成员。成员管理、角色管理分授，普通角色仅可授台账查看与助手使用。助手查在用工装必须同时具备两权。登录到期、退出或停用后需重新登录，撤权立即影响下一次复核。

## 可选芯境首管通道

首跳登记、成员预关联和 DBA 预关联使用相同的主体规则。完整 `sub` 非空，按 UTF-8 最多 1024 字节，不含 NUL 和首尾空白，不截断、不修剪。此上限用于模板兼容 PostgreSQL 唯一键和 Oracle 列，与完整票据的 8192 字符上限分开计算。首管只有芯境通道时，启动会核验已绑定主体。待授权确认传入的 `expected_sub` 与原记录精确比较，不匹配返回 409。

`AUTH_LOGIN_MODE=local` 沿用原登录。`AUTH_LOGIN_MODE=xinjing` 时，local 环境保留本地登录。test 和 production 的 `XJ_LOCAL_MEMBER_IDS` 默认空，仅开放指定且有本地口令的成员登录和改密。启动前至少落实一种首管通道。

- **指定本地首管**　将首管编号 `1` 显式加入 `XJ_LOCAL_MEMBER_IDS`。关闭 `XJ_ENTRY_ENABLED` 时仍执行名单限制。
- **预关联首管**　启用入口并配好公钥和核验配置。部署方核实完整芯境主体后，在首次开通时提供 xinjing_subject。成员、角色、关联与审计同时提交。无法确认主体时停止，不提供网页领取入口。

首管不通过普通成员页关联。其他成员默认首次访问登记待授权，管理员核实完整主体后再开通或关联，列表仅显示摘要。接入时新本地账号禁用 `xj-` 前缀，纯芯境成员没有本地口令。已关联成员始终按原编号和当前权限访问，停用和撤权不会触发重新授予。

## 重启与升级

每次启动独立复核数据库目标和首管登录通道。生产默认只读校验。显式 auto 在已绑定服务每次启动和重启时持锁执行，首次须先可写准备。升级前备份，核对归属、修订和权限。原有手工 SQL 留在旧部署中仅供追溯，禁止对新版本重复执行。业务查询、权限声明与工具策略在受保护的 `../light_extensions.py`，台账示例仍在 `ledger.py`。
