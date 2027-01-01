# 首次部署准备

正式部署选择 [Linux 源码运行](releases/README.md#部署正式源码包)或[生产 Compose](releases/README.md#部署正式镜像)。两条路径都要求正式访问策略、模型配置、PostgreSQL 和持久工作区。生产须提供完整的数据库分字段和目标批准。本机调试默认助手仍可[使用 SQLite](../README.md#选择存储)。独立迁移命令只处理已配置的 PostgreSQL。

准备一个从应用主机或容器可达的 PostgreSQL 14+ 实例，以及支持流式 Chat Completions 的模型端点、模型名和 API Key。[生产编排](../backend/deploy/compose/compose.yaml)只启动后端服务，网页由宿主前端提供。使用已有数据库实例时，在其中为本项目和环境建立独立的 UTF8 数据库。若通过 Nacos 发现 MCP 工具，另备 Nacos 配置，见[本机启动](../README.md#本机启动)。

## 登录与历史升级

以下旧修订记录用于核对历史。新项目仅接受 v2 登记及[已审阅区间](../backend/app/framework/db/protocol_v2/README.md)，历史 SQL 不用于新库部署。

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

由 Infra 提供 PostgreSQL 14+ UTF8 专库。每项目每环境一个应用登录，迁移与常驻服务共用。禁止超级用户和跨库管理权限。需要 CONNECT，缺域时要库 CREATE，建表时需域 USAGE 和 CREATE。批准的预建应用域可归应用账号、当前库所有者或 `pg_database_owner`，对象、版本表和元数据仍核对应用属主。登录具有改表能力，锁和只读检查不能隔离同库权限。业务工具严禁开放任意 SQL。

1. 对照 [startup.json](../backend/startup.json) 与[配置约定](releases/README.md#三环境配置)，在进程或指定的单一私有文件设置 `PROJECT_ID`、`APP_NAME`、`AGENT_ID`，模型三项、认证策略、持久工作区和 `DATABASE_TYPE=postgresql`。逐项填写 `DATABASE_HOST`、`DATABASE_PORT`、`DATABASE_NAME`、`DATABASE_USERNAME`、`DATABASE_PASSWORD` 和 `DATABASE_SSL_MODE`。口令原样传递。TLS 支持 disable、prefer、require、verify-ca、verify-full。后两者须用 `DATABASE_SSL_ROOT_CERT` 指向服务可读的 CA 文件。
2. `DATABASE_TARGET_FILE` 指向服务私有的 `.startup/targets/<环境>.json`。按[绑定样例](../backend/app/framework/db/protocol_v2/agent-target.example.json)由批准方核对项目、环境、专库、实例、实际库名、精确路由、服务器地址端口与 OID。初次省略 `database_id`。原生和容器分别核准。仅 local、test 交互式 `prepare` 可现场核准内网专库，核实后输入 `yes`。变更路由、克隆和恢复后重新核准。
3. `domains` 仅列本方 `agentscope`、`agent_app`、按需的 `light_app` 与审定业务域。双方均预建时，按[预留样例](../backend/app/framework/db/protocol_v2/agent-reserved.example.json)显式列出空的对端域。仅预建对端域时由对端先登记。两端复用相同登录与库标识，各自管理授权域。轻量独占登录职责，桥接依赖后端授权。
4. 初次准备须能原子写回目标目录。只读时先在受控可写挂载执行。数据库已提交而绑定写回中断时，保留原批准，核对登记和实测证据后重跑准备。已绑定启动及重启允许只读目标目录。

首次核准和 `db-inspect` 的文本输出先显示生效的连接入口（`DATABASE_HOST` 和 `DATABASE_PORT`）。如果 PostgreSQL 实际接收连接的地址或端口不同，会另列服务端，例如“连接入口 db.example.org:5442，PostgreSQL 服务端 172.18.0.2:5432”。IPv6 地址用方括号标出，如 `[::1]:5432`。请按服务可访问的入口配置，向 Infra 核实映射关系后再确认。目标绑定仍记录两端地址和端口。

### 已有环境升级

停写、备份并演练恢复。核对[数据库变更审阅材料](../backend/app/framework/db/protocol_v2/README.md)中的支持区间、锁、权限和业务依赖。拒绝旧版、未知对象、无归属业务库、历史漂移及缺权。禁止改历史、补授权、清库或降级。恢复时重新核准路由与归属。

## 启动与核对

- Linux 源码完成 `bash service.sh install production` 后运行 `bash service.sh check production`，再执行 `bash service.sh db-inspect production`。前者离线核查声明、安装和配置。后者只读核对数据库。模型响应须上线前另行实测。
- 本机默认 auto，测试、生产默认 validate。空库或落后时阻断就绪。受控执行 `bash service.sh db-migrate production`，再用 `db-validate production` 校验。仅轻量应用另行执行 `admin-init production`，按[首管说明](../backend/app/business/light/README.md)使用隐藏输入或一次性文件，完成后撤除输入并复核。迁移本身不创建成员。
- 显式 `DATABASE_MIGRATION_MODE=auto` 使已绑定服务在每次启动及托管重启时持锁复查、补修订并重验，随后开放请求。撤除后测试和生产恢复 validate。外管显式 disabled 跳过内置版本和迁移，仍核验绑定、归属、对象、访问及首管条件，标明版本未验。禁止外管执行内置迁移。
- 生产 Compose 按[生产镜像步骤](releases/README.md#部署正式镜像)执行。两种部署均须验证生产模型、正式身份、芯境材料、数据库与工作区。

两种部署逐项独立核对，记录平台、应用版本、验证结果与失败阶段。只保留脱敏诊断。

1. 从启动日志确认 `Agent storage: PostgreSQL`。默认访问 `http://127.0.0.1:15002/api/health`，如配置 `AGENT_API_PREFIX=/api/agent`，改用 `/api/agent/health`。确认 HTTP 200、`status=ok`、`model_configured=true`，且 `app`、`version` 与交付记录相符。通过网关核对相同响应。
2. 按 [HTTP API](../README.md#http-api) 验证未登录访问会话返回 401、无准入权限返回 403。员工甲用有效登录发起带标记的首问，确认 202、流式回答和最终结果。重启服务，用同一 `session_id` 追问该标记，核对历史。
3. 用同样具有应用准入权限的员工乙查看列表，确认看不到甲的会话。直接访问甲的会话详情、订阅和运行应返回 404。升级或[回退](releases/README.md#升级与回退)后复核。

启动错误会标出失败阶段。数据库返回 SQLSTATE 时，日志也会记录该代码。迁移遇到 `42501` 时核对目标库、schema 和已有对象的所有者。若提交后校验失败，按提示核对具体版本表、应用表及序列的权限。运行进程不会修改授权。修正配置或权限后用原命令重启，数据库错误不会触发 SQLite 兜底。
