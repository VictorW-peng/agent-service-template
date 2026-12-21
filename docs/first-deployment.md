# 首次部署准备

正式部署必须配置 `POSTGRESQL_DATABASE_URL`，并在启动日志中核对存储类型。镜像沿用[本机选库规则](../README.md#选择存储)。该变量未设置或留空时，默认助手会使用本地 SQLite。仅在本机调试默认助手可跳过以下步骤。独立迁移命令只处理已配置的 PostgreSQL。

准备一个从应用主机或容器可达的 PostgreSQL 14+ 实例，以及支持流式 Chat Completions 的模型端点、模型名和 API Key。[参考编排](../backend/compose.yaml)只启动后端服务，网页由宿主前端提供。使用已有数据库实例时，在其中为本项目和环境建立独立的 UTF8 数据库。仅启用远程 MCP 工具时还需准备 Nacos 配置，见[本机启动](../README.md#本机启动)。

## 登录与历史升级

正式环境采用默认的 `AGENT_AUTH_MODE=required`。若从本地示例复制，请将 `development` 改为 `required`，在 `BusinessApp.access` 装配身份解析与权限判定。`test` 和 `production` 拒绝 `development` 模式。仅在本机单人调试时使用 `local` 开发示例中的共享身份。数据库账号和 AgentScope 服务主体均不能标识员工。上线前分别用两位员工验证会话列表、链接、订阅和操作隔离，核对网关不会记录凭据、查询参数或请求体。

从共享历史版本升级时，先隔离入口并停止所有旧写入进程，备份数据库、工作区和匹配的镜像及配置，再执行下文的迁移和权限核对。`0005_session_access` 保留旧会话的空归属。旧记录不会分给第一个登录者，开发身份也无法访问。切勿让旧版本与新版本同时访问同一库。回退时保持入口隔离，停止新版本写入，成套恢复备份并验证访问范围。旧版本仍按应用共享历史，不能直接恢复多人访问。仅删除归属字段会丢失隔离依据。

`0006_context_fragments` 合并两条迁移路径。已经运行过 `0005_context_fragments` 的库只补会话归属和授权清单，保留已有片段。已经运行过 `0005_session_access` 的库只补片段表。两者都从 `0004_run_results` 分出，升级时由 Alembic 选择缺失的迁移。不要手工改写版本号。

本机 SQLite 使用格式 5，旧格式文件不会自动升级。保留原文件备份，另选空工作区启动。切换数据库不搬迁历史。

## 一个数据库、一个应用账号

每个环境只配置 `POSTGRESQL_DATABASE_URL`。部署到不同环境时换成对应的数据库地址和凭据。服务启动、独立迁移命令和日常读写使用同一个账号。迁移会创建或修改表、索引和序列，因此该账号需要具备这些操作所需的权限。无需将数据库管理员的凭据交给应用。

### 新建应用库

默认助手只需手动创建应用账号和数据库，并将应用账号指定为库的所有者。用管理员账号连接维护库（通常为 `postgres`），替换示例中的账号、密码和库名后，依次执行以下两条 SQL。`CREATE DATABASE` 必须在事务块外执行。

```sql
CREATE ROLE app_agent WITH LOGIN PASSWORD '请替换为实际密码';

CREATE DATABASE ai_agent_prod
    OWNER app_agent
    ENCODING 'UTF8'
    TEMPLATE template0;
```

仅当应用通过 `BusinessApp.database` 声明了业务表时，才需要连接新库，预建对应的业务 schema，例如 `CREATE SCHEMA equipment AUTHORIZATION app_agent;`。

在部署平台的进程环境中显式设置 `APP_ENV=production`。通过进程环境或服务根目录的私有文件 `.env.production` 提供 `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` 及以下配置。使用参考 Compose 时，将该文件放在 `compose.yaml` 旁，或将变量直接注入容器。详见[三环境配置](releases/README.md#三环境配置)。替换为实际账号、密码、主机、端口和库名，密码中的保留字符需做 URL 编码。

```dotenv
AGENT_AUTH_MODE=required
POSTGRESQL_DATABASE_URL=postgresql+asyncpg://app_agent:ENCODED_PASSWORD@pg.example.test:5432/ai_agent_prod?ssl=require
```

将 `POSTGRESQL_DATABASE_URL` 指向新库后，启动或重启后端（使用 Compose 时重新创建应用容器）。首次连接空库时，后端自动创建 `agentscope` 和 `agent_app` 两个 schema，并通过迁移创建表、索引和序列，无需手动执行迁移命令。切换连接不会将旧库的数据复制到新库。

正式部署显式设置 `?ssl=require` 或 `?ssl=verify-full`，后者需配置可信证书并校验主机名。省略参数时应用默认使用 `prefer`。仅在已获准的非 TLS 测试环境使用 `?ssl=disable`。应用会话时区为 `Asia/Shanghai`。

### 已有环境升级

已使用一个账号的环境保留原连接。此前分开配置迁移和运行的环境，请从部署配置中移除旧的迁移连接。模板只读取 `POSTGRESQL_DATABASE_URL`，不会自动切换账号或转移对象所有权。

升级前按现场流程备份。请管理员核对所选账号对各应用 schema 的 `USAGE`、`CREATE`，以及对已有表、序列和索引执行后续修订所需的所有权或等效权限。只有日常读写权限的账号可能无法升级已有对象。先在测试库验证迁移和应用读写，再更新对应环境的连接。无需重建已有数据库或重置迁移版本。

## 启动与核对

生产按[源码部署包](releases/README.md#源码部署包)或[部署正式镜像](releases/README.md#部署正式镜像)启动单实例、单 worker 后端。参考 Compose 默认选择 `local`，务必在执行 Compose 前显式选择 `production`。保持持久工作区在更新后可用。日志应显示 `Agent storage: PostgreSQL`。

服务取得迁移锁，按 SDK、模板、已声明业务域的顺序升级 Alembic 修订，提交后校验版本、表和所需读写权限，再恢复会话。需要单独执行迁移时，在后端服务根目录（模板仓 `backend/`，业务单仓默认 `agent/`）以同一套环境和 PostgreSQL 连接运行 `uv run --locked python -m app.migrate`。

如需核对初始化结果，可在启动成功后使用应用账号连接目标库，检查身份和版本。下面两个 schema 应都有 `USAGE`、`CREATE` 权限，版本表分别返回一条当前修订。启用了业务表时，同时核对业务 schema 和版本表。

```sql
SELECT current_database(), current_user;
SELECT nspname, has_schema_privilege(current_user, oid, 'USAGE') AS can_use,
       has_schema_privilege(current_user, oid, 'CREATE') AS can_create
FROM pg_namespace WHERE nspname IN ('agentscope', 'agent_app');
SELECT version_num FROM agentscope.alembic_version;
SELECT version_num FROM agent_app.alembic_version;
```

原生服务默认监听 `127.0.0.1:15002`。容器内统一监听 `0.0.0.0:8000`，参考 Compose 默认映射到宿主机的 `127.0.0.1:15002`。两种部署的默认健康检查地址均为 `http://127.0.0.1:15002/api/health`。采用 `AGENT_API_PREFIX=/api/agent` 时，探针改用 `/api/agent/health`。通过宿主网关访问同一路径应得到相同响应。健康检查通过后，发送首问，检查流式回答，并在重启后用同一会话 ID 追问，确认历史正常读写。

启动错误会标出失败阶段。数据库返回 SQLSTATE 时，日志也会记录该代码。迁移遇到 `42501` 时核对目标库、schema 和已有对象的所有者。若提交后校验失败，按提示核对具体版本表、应用表及序列的权限。模板不会自动补授或撤销权限。修正配置或权限后用原命令重启，数据库错误不会触发 SQLite 兜底。
