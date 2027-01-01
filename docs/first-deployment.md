# 首次部署准备

正式部署可选用 [Linux 源码部署](releases/README.md#部署正式源码包)或[生产 Compose 镜像部署](releases/README.md#部署正式镜像)。两条路径都要求接入正式身份认证、可用模型端点、专用 PostgreSQL 数据库和版本目录外的持久工作区。[生产编排](../backend/deploy/compose/compose.yaml)只启动后端服务，网页由宿主前端提供。

本机单人调试默认助手可显式选用 [SQLite](../README.md#选择存储)，但所有独立迁移命令与正式部署均仅面向 PostgreSQL。

## 上线前提与认证接入

部署前先落实以下前提条件：

1. **强制正式认证**：`test` 和 `production` 环境仅允许 `AGENT_AUTH_MODE=required`（代码默认值），拒绝 `development` 模式。请在 [BusinessApp.access](business-agent.md#接入已有登录和权限) 中装配业务登录解析与权限判定（或按需启用内置桥接／轻量应用）。模板默认助手未装配访问策略，直接上线会在预检阶段被拦截。
2. **明确稳定身份**：数据库账号和 AgentScope 服务主体仅代表应用运行身份，不能代表员工。每个员工须通过已验证的登录或用户委托映射到稳定用户编号；上线前须检查网关与反向代理不会记录凭据、查询参数或请求体。
3. **模型与可选能力**：准备支持流式 Chat Completions 与工具调用的模型端点、模型名和 API Key；若需通过 Nacos 发现 MCP 工具或启用知识库检索、外部 Skill，按对应文档提前准备私有配置和外部服务连通性。

## 数据库与运行身份

### 新建应用库

由 Infra 为每个应用、每个环境准备一个独立的 PostgreSQL UTF8 专库（推荐 PostgreSQL 17，最低兼容 14+）和单个应用登录账号（迁移与常驻服务共用）。禁止授予超级用户或跨库管理权限：该账号只需目标库的 `CONNECT`、缺 schema 时的库级 `CREATE`，以及目标 schema 的 `USAGE` 与 `CREATE`。预建的应用域可归应用账号、当前库所有者或 `pg_database_owner`，但元数据、受管对象与迁移历史均核对应用属主。由于运行账号具备改表能力，业务工具严禁开放任意 SQL。

1. **填写连接分字段**：对照 [startup.json](../backend/startup.json) 与[三环境配置](releases/README.md#三环境配置)，在进程环境或 `APP_ENV_FILE` 指定的单一私有文件中配置 `PROJECT_ID`、`APP_NAME`、`AGENT_ID`、模型三项、认证策略、持久工作区（`AGENT_WORKSPACE_DIR`）与 `DATABASE_TYPE=postgresql`，并逐项填写 `DATABASE_HOST`、`DATABASE_PORT`、`DATABASE_NAME`、`DATABASE_USERNAME`、`DATABASE_PASSWORD` 和 `DATABASE_SSL_MODE`（密码原样传递；TLS 为 `verify-ca` 或 `verify-full` 时同时配置可读的 `DATABASE_SSL_ROOT_CERT`）。
2. **核准目标文件**：将 `DATABASE_TARGET_FILE` 指向服务私有的 `.startup/targets/<环境>.json`。参照[目标绑定样例](../backend/app/framework/db/protocol_v2/agent-target.example.json)，由批准方核对项目、环境、实例、实际库名、连接路由、服务端地址端口与数据库 OID（首次绑定省略 `database_id`）。原生运行与容器运行须分别核准；仅 `local` 和 `test` 下的交互式 `prepare` 允许现场核准内网专库，路由变更、克隆或恢复后必须重新核准。
3. **多 schema 分域与对端预留**：`domains` 仅列出本服务负责管理的 `agentscope`、`agent_app`、按需的 `light_app` 与已审定的业务域。若同库还包含业务后端域，参照[对端预留样例](../backend/app/framework/db/protocol_v2/agent-reserved.example.json)显式列出预留的对端域；两端复用同一应用账号与库标识，各自管理授权域。轻量应用独占登录职责，桥接模式依赖业务后端授权。
4. **首次写回与只读运行**：首次准备（`prepare` 或 `db-migrate`）需要目标目录支持原子写回；绑定写回后，常驻启动与重启均允许目标目录只读挂载。若数据库提交已成功但目标文件写回中断，保留原批准核对后重跑准备即可。

首次核准和 `db-inspect` 的输出会优先显示生效的连接入口（`DATABASE_HOST:DATABASE_PORT`）；当存在端口映射或代理导致 PostgreSQL 实际监听地址不同时，会另行列出服务端地址（IPv6 用方括号表示），请向 Infra 核实映射关系后再确认。

### 已有环境升级

1. **停写与备份**：先暂停入口流量、等待活动运行结束，并对完整数据库、目标绑定文件、持久工作区及上一版程序／配置执行备份与恢复演练。
2. **审阅变更区间**：核对[单账号 PostgreSQL 变更审阅](../backend/app/framework/db/protocol_v2/README.md)中的目标修订、锁行为、对象权限与业务域依赖。服务会拒绝未知对象、历史漂移、未登记库和权限缺失，禁止手工改写版本表、强行补授权或直接降级。
3. **独立审计与回退原则**：运行观测中的 `log_tool_audit` 与 `log_tool_confirmation` 独立于用户会话保留，部署方应按合规要求限制查阅并规划存储保留期。若升级后发现不兼容故障，须保持入口隔离、停止新版本写入并留存新增审计证据，再成套恢复同时间点的数据库、工作区和上一版服务（切勿让新旧版本同时写库）。

框架迁移目标 [`0011_native_thinking`](../backend/app/framework/db/alembic/versions/0011_native_thinking.py) 增加 `t_thinking_segment`、`t_thinking_part` 和部分索引 `idx_session_projection`。先升级所有宿主并断开旧连接，再迁移存储、核实表的读写和删除权限及序列权限，最后启用[思考事件](current/agent-service.md#思考与模型配置)。已有思考段时禁止直接降级。回退时停止新写入，保留鉴权读取和到期清理。恢复备份后先在隔离环境清理过期内容并确认撤权生效。

本机 SQLite 升级前停服并备份完整 `.storage`。启动事务可将格式 9 升至 10。更早的文件会原样保留并拒绝启动，可另选空工作区，切换存储不会搬迁历史。

## 启动与核对

### 预检与迁移步骤

- **离线预检与只读核库**：Linux 源码部署在完成 `bash service.sh install production` 后，先执行 `bash service.sh check production` 校验配置声明与依赖锁，再执行 `bash service.sh db-inspect production` 只读核对数据库与目标绑定。
- **显式迁移与校验**：`test` 和 `production` 默认 `DATABASE_MIGRATION_MODE=validate`（空库或修订落后会阻断启动）。确认准备就绪后，按以下顺序执行：
  1. `bash service.sh db-migrate production`：持整库锁执行受支持区间的迁移。
  2. 仅轻量应用执行 `bash service.sh admin-init production`，按[首管初始化](../backend/app/business/light/README.md#首次迁移与首管初始化)使用隐藏输入或一次性 `FIRST_ADMIN_FILE`，完成后立即撤除输入文件。
  3. 执行 `bash service.sh db-validate production`，核对结构、修订、运行权限和返回状态。轻量应用缺首管时会返回 `status=pending`、`next=admin-init`，即使退出码为 0 也须先开通首管再复验。
  4. 校验就绪后执行 `bash service.sh start production` 或启动托管服务。
- **其他迁移模式**　`auto` 允许 `prepare`、`db-prepare` 与已绑定服务启动或托管重启时持锁迁移。`disabled` 由外部管理结构，启动跳过内置修订检查，仍校验目标绑定、归属与权限。该模式禁止 `db-migrate`，显式 `db-validate` 仍严格检查内置修订。
- **生产 Compose**：默认 `validate` 模式按[部署正式镜像](releases/README.md#部署正式镜像)依次执行 `deploy.sh prepare`、`check`、`db-migrate`（及按需的 `admin-init`）与 `activate`。

### 上线核验清单

每次正式部署或升级后，须逐项实测并记录版本、环境与脱敏诊断结果，全部通过后再放开业务流量：

1. **存储与健康检查**：确认启动日志输出 `Agent storage: PostgreSQL`。访问健康接口（默认 `/api/health`，若配置 `AGENT_API_PREFIX=/api/agent` 则访问 `/api/agent/health`），核对返回 HTTP 200、`status=ok`、`model_configured=true`，且 `app`、`version` 与交付记录一致，再通过业务网关复核相同响应。
2. **认证拦截与持久化恢复**：按 [HTTP API](../README.md#http-api) 验证未携带身份访问会话返回 401、无助手准入返回 403。使用员工甲的有效登录发起带标记的首轮提问，确认 202、流式回答与终稿；重启服务后用同一 `session_id` 追问该标记，确认历史完整接续。
3. **双员工会话隔离**：使用同样具备应用与助手准入权限的员工乙查询会话列表，确认无法看到员工甲的会话；直接访问员工甲的会话详情、SSE 订阅与运行详情均返回 404。升级或[回退](releases/README.md#升级与回退)后同样须复核此项。

启动失败时日志会明确标出失败阶段及数据库 SQLSTATE（如遇到 `42501` 权限不足，按提示核对库、schema、表及序列属主与权限）。运行进程不会自动修改授权，也不会在数据库错误时回退到 SQLite；修正配置或权限后重跑原命令即可。
