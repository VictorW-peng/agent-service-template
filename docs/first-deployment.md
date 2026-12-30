# 首次部署准备

正式部署选择 [Linux 源码运行](releases/README.md#部署正式源码包)或[生产 Compose](releases/README.md#部署正式镜像)。两条路径都要求正式访问策略、模型配置、PostgreSQL 和持久工作区。`production` 缺少 `POSTGRESQL_DATABASE_URL` 会失败。本机调试默认助手仍可[使用 SQLite](../README.md#选择存储)。独立迁移命令只处理已配置的 PostgreSQL。

准备一个从应用主机或容器可达的 PostgreSQL 14+ 实例，以及支持流式 Chat Completions 的模型端点、模型名和 API Key。[生产编排](../backend/deploy/compose/compose.yaml)只启动后端服务，网页由宿主前端提供。使用已有数据库实例时，在其中为本项目和环境建立独立的 UTF8 数据库。若通过 Nacos 发现 MCP 工具，另备 Nacos 配置，见[本机启动](../README.md#本机启动)。

## 登录与历史升级

正式环境采用默认的 `AGENT_AUTH_MODE=required`。若从本地示例复制，请将 `development` 改为 `required`，在 [BusinessApp.access](business-agent.md#接入已有登录和权限) 装配身份解析与权限判定。模板默认助手未配置访问策略，直接部署无法通过预检。`test` 和 `production` 拒绝 `development` 模式。仅在本机单人调试时使用 `local` 开发示例中的共享身份。数据库账号和 AgentScope 服务主体均不能标识员工。上线前分别用两位员工验证会话列表、链接、订阅和操作隔离，核对网关不会记录凭据、查询参数或请求体。

从共享历史版本升级时，先隔离入口并停止所有旧写入进程，备份数据库、工作区和匹配的源码包或镜像及配置，再执行下文的迁移和权限核对。`0005_session_access` 保留旧会话的空归属。旧记录不会分给第一个登录者，开发身份也无法访问。切勿让旧版本与新版本同时访问同一库。回退时保持入口隔离，停止新版本写入，成套恢复备份并验证访问范围。旧版本仍按应用共享历史，不能直接恢复多人访问。仅删除归属字段会丢失隔离依据。

`0006_context_fragments` 合并两条迁移路径。已经运行过 `0005_context_fragments` 的库只补会话归属和授权清单，保留已有片段。已经运行过 `0005_session_access` 的库只补片段表。两者都从 `0004_run_results` 分出，升级时由 Alembic 选择缺失的迁移。不要手工改写版本号。

从 `0006_context_fragments` 继续升级到 `0007_run_observation` 前，同样要停旧写者并备份。生产预检不迁移数据库。执行这项修订时会在 `agent_app` 中给 `t_run` 增加可空的 `internal_reason`，并创建下列三张表。旧运行的原因留空，不回填用量。应用账号需要三张表的 `id` 序列的 `USAGE` 或 `UPDATE` 权限，并具备下表的读写权限。

| 表 | 应用权限 | 恢复与保留 |
| --- | --- | --- |
| `t_run_observation`、`log_run_step` | SELECT、INSERT、UPDATE、DELETE | 汇总和步骤随会话删除。恢复按已提交的运行状态收尾，未知的用量和耗时留空。 |
| `log_tool_audit` | SELECT、INSERT、UPDATE | 会话删除后仍按 `created_by` 和 `run_no` 核查。未确认的调用需向源端核实，恢复不会自动重放。 |

完成迁移、权限检查和恢复后，按[启动与核对](#启动与核对)确认就绪再放流量。运行和审计写入会增加短事务。审计含受限身份信息，部署方应限制查阅权限、预留长期存储并管理保留期限，模板不会自动过期。若需回退，先隔离入口并停写，另行保全升级后的审计，再成套恢复数据库、工作区、源码包或镜像及配置。

`0008_knowledge_delivery` 在 `agent_app.t_run` 增加可空的 `knowledge_delivery`，保存核验后的正文、引用和访问原文所需的私有来源标识。旧行保留空值。升级前停写并备份。回退前先关闭检索并停服。只要存在一条知识交付记录，即使引用为空，迁移也会拒绝撤列。此时须保留新版读取逻辑，或成套恢复升级前的备份，避免旧代码读取未核验的候选正文。

`0009_tool_confirmation` 扩展调用审计。运行账号对 `t_tool_confirmation`、`t_write_operation` 需要 SELECT、INSERT、UPDATE、DELETE，对独立保留的 `log_tool_confirmation` 需要 SELECT、INSERT、UPDATE，三张表的 id 序列均需 USAGE 或 UPDATE。停写、备份并核实未决操作后升级。存在确认、操作或扩展审计数据时禁止直接降级。回切代码和配套备份前须先对照源端回执，回退不会撤销业务写入。

`0010_embedded_mcp_service` 新增跨实例写确认防重放表 `t_mcp_confirmation_jti`（复合主键无序列，运行账号需 SELECT、INSERT、DELETE），并放宽 `log_tool_audit` 约束允许 `owner_kind='service'`。存在 `t_mcp_confirmation_jti` 或 `owner_kind='service'` 审计记录时禁止直接降级。

`0011_native_thinking` 增加 `t_thinking_segment`、`t_thinking_part` 和部分索引 `idx_session_projection`。运行账号需要正文表的读写、删除及对应序列权限。升级前先备份并核对[宿主与存储升级顺序](../.scratch/thinking-stream/design.md#7-升级与回退)。存在思考段时禁止直接降级。回退必须保留鉴权读取与到期清理。恢复备份时先隔离并清理已过期内容，确认撤权仍生效后再开放。

本机 SQLite 使用格式 10。先停服并备份完整 `.storage` 目录。启动时在同一事务中升级格式 9 并校验结构。格式 8 及更早的旧文件会原样保留并拒绝启动，即使未启用检索、写入工具或内置 `/mcp` 也需要处理。停服后备份完整 `.storage` 目录，另选空工作区启动。切换数据库不搬迁历史。

## 数据库与运行身份

### 新建应用库

由环境提供方分配 UTF8 专库，核准项目、环境、实例、库名和域。按[目标文件约定](../backend/app/framework/db/protocol_v1/README.md#目标)配置 `PROJECT_ID` 和私有 `DATABASE_TARGET_FILE`。未登记的非空库需单独核查，禁止手工补写版本。首次绑定后运行进程只读目标文件。

- **本机开发**　专库可用一个具备迁移权限的开发账号。使用派生项目根目录向导，或在服务根目录执行 `.\service.ps1 prepare local` 或 `bash service.sh prepare local`。确认目标并启用 `auto` 后可建立域并迁移。[轻量应用](../backend/app/business/light/README.md)按提示一次性开通首管。
- **测试与生产**　默认 `validate`。生产使用不同的运行与迁移身份。`POSTGRESQL_DATABASE_URL` 只提供运行连接。迁移身份负责受管域及对象变更，按[权限声明](../backend/app/framework/db/protocol_v1/README.md#迁移和授权顺序)向运行身份授予必要权限。独立迁移时只向本次短任务提供 `DATABASE_MIGRATION_CREDENTIAL_FILE`，完成后撤除。

按下表提供私有配置，限制文件读取权限。将以下模型参数、数据库和账号替换为现场值，密码中的保留字符需做 URL 编码。环境文件内不要设置 `APP_ENV`，详见[三环境配置](releases/README.md#三环境配置)。

| 托管方式 | 配置位置 | 持久工作区 |
| --- | --- | --- |
| Linux 直接运行 | 服务目录的 `.env.production` 或进程环境变量 | `AGENT_WORKSPACE_DIR` 指向预建的外部持久目录，运行账号可读写 |
| systemd | 单元的 `EnvironmentFile`，示例为 `/etc/quality-agent/production.env` | 在配置文件中指定 `AGENT_WORKSPACE_DIR`，例如 `/var/lib/quality-agent/workspace` |
| 生产 Compose | 编排目录的上一级 `.env.production`，可用 `AGENT_ENV_FILE` 指定绝对路径 | 项目内的 `agent-workspace` 卷 |
| 已有平台 | 平台注入正式配置，托管 `bash service.sh run production` | 用 `AGENT_WORKSPACE_DIR` 指定版本目录外的可写路径 |

```dotenv
AGENT_AUTH_MODE=required
OPENAI_BASE_URL=https://model.example.test/v1
OPENAI_MODEL=your-model-name
OPENAI_API_KEY=your-api-key
PROJECT_ID=quality-agent
DATABASE_TARGET_FILE=.startup/production.json
DATABASE_MIGRATION_MODE=validate
POSTGRESQL_DATABASE_URL=postgresql+asyncpg://app_agent:ENCODED_PASSWORD@pg.example.test:5432/ai_agent_prod?ssl=require
```

Linux 源码部署还需在上述配置中追加 `AGENT_WORKSPACE_DIR=/var/lib/quality-agent/workspace`，按实际持久目录调整，并提前授予运行账号读写权限。生产 Compose 使用编排文件挂载的卷。

获准的首次迁移按组合创建 `agentscope`、`agent_app` 和已声明的业务域。切换连接不会将旧库的数据复制到新库。

正式部署显式设置 `?ssl=require` 或 `?ssl=verify-full`，后者需配置可信证书并校验主机名。省略参数时应用默认使用 `prefer`。仅在已获准的非 TLS 测试环境使用 `?ssl=disable`。应用会话时区为 `Asia/Shanghai`。

### 已有环境升级

先停写并验证备份可恢复。核对库内归属、修订起点、对象属主、运行权限和批准的连接路由。旧库缺少归属登记或不在[支持升级的起点](../backend/app/framework/db/protocol_v1/README.md#迁移和授权顺序)内时，保留原库并由 DBA 评估接管。克隆、恢复或切换地址后重新核准目标。

## 启动与核对

以下常规入口适用于默认 `validate`。按[现场上线](releases/README.md#现场上线)选定入口，在数据库与首管步骤通过后再启动或激活。Linux 源码用 `bash service.sh install production` 安装依赖，`bash service.sh check production` 预检。直接后台运行用 `bash service.sh start production`，由 systemd 或平台托管时改用前台命令 `bash service.sh run production`。

生产 Compose 先用 `bash deploy.sh prepare --pull` 拉取镜像，离线时改用 `bash deploy.sh prepare --load <镜像文件>`。执行 `bash deploy.sh check`，完成下方数据库与首管步骤后再执行 `bash deploy.sh activate`。

预检以目标环境验证应用身份、访问策略、模型必填项、数据库连接配置和工作区读写。它不监听端口、不执行迁移、不调用模型。数据库能否连接、模型能否回答，仍须在启动后核实。

1. **独立迁移**　在服务目录安装、预检完成后，首次部署或有待执行修订时，以受控任务执行 `bash service.sh db-migrate production`。确认迁移成功及运行连接复验通过后撤出迁移凭据。容器任务按[容器交付](../backend/app/framework/db/protocol_v1/README.md#容器交付)挂载。
2. **首次开通与校验**　轻量应用如需开通首管，用运行身份执行 `bash service.sh admin-init production`，输入仅供本次使用。执行 `bash service.sh db-validate production`，通过后才启动常驻服务。
**可选启动迁移**　部署方显式选择 `auto` 前须验证双身份隔离。Linux 源码按[隔离启动器](../backend/app/framework/db/protocol_v1/README.md#linux-源码部署)托管，生产 Compose 用 `bash deploy.sh auto`。每次启动都重新执行短任务并交接，不能直接重启旧容器。切回 `validate` 时卸载并撤销迁移凭据。

用生产运行账号检查以下两个域。`can_use` 应为真，`can_create` 应为假，版本表各返回一条当前修订。启用业务表时同时核对业务域和版本表。

```sql
SELECT current_database(), current_user;
SELECT nspname, has_schema_privilege(current_user, oid, 'USAGE') AS can_use,
       has_schema_privilege(current_user, oid, 'CREATE') AS can_create
FROM pg_namespace WHERE nspname IN ('agentscope', 'agent_app');
SELECT version_num FROM agentscope.alembic_version;
SELECT version_num FROM agent_app.alembic_version;
```

两种部署逐项独立核对，记录平台、应用版本、验证结果与失败阶段。只保留脱敏诊断。

1. 从启动日志确认 `Agent storage: PostgreSQL`。默认访问 `http://127.0.0.1:15002/api/health`，如配置 `AGENT_API_PREFIX=/api/agent`，改用 `/api/agent/health`。确认 HTTP 200、`status=ok`、`model_configured=true`，且 `app`、`version` 与交付记录相符。通过网关核对相同响应。
2. 按 [HTTP API](../README.md#http-api) 验证未登录访问会话返回 401、无准入权限返回 403。员工甲用有效登录发起带标记的首问，确认 202、流式回答和最终结果。重启服务，用同一 `session_id` 追问该标记，核对历史。
3. 用同样具有应用准入权限的员工乙查看列表，确认看不到甲的会话。直接访问甲的会话详情、订阅和运行应返回 404。升级或[回退](releases/README.md#升级与回退)后复核。

启动错误会标出失败阶段。数据库返回 SQLSTATE 时，日志也会记录该代码。迁移遇到 `42501` 时核对目标库、schema 和已有对象的所有者。若提交后校验失败，按提示核对具体版本表、应用表及序列的权限。运行进程不会修改授权。修正配置或权限后用原命令重启，数据库错误不会触发 SQLite 兜底。
