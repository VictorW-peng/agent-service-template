# 首次部署准备

正式部署必须配置 `POSTGRESQL_DATABASE_URL`，并在启动日志中核对存储类型。镜像沿用[本机选库规则](../README.md#选择存储)。两项连接都留空时，默认助手会使用本地 SQLite。仅在本机调试默认助手可跳过以下步骤。独立迁移命令只处理已配置的 PostgreSQL。

准备一个从应用主机或容器可达的 PostgreSQL 14+ 实例，以及支持流式 Chat Completions 的模型端点、模型名和 API Key。Compose 默认启动一个应用容器。使用已有数据库实例时，在其中为本项目和环境建立独立的 UTF8 数据库。仅启用远程 MCP 工具时还需准备 Nacos 配置，见[本机启动](../README.md#本机启动)。

以下示例使用 PostgreSQL 的 `psql`。选择与环境对应的一组命令，将示例库名、用户名和主机替换为实际值。`\password` 会交互式提示输入新密码。创建数据库须在事务块外执行。

## 开发环境，一个账号

管理员连接实例的维护库（通常为 `postgres`），执行以下命令。切换数据库之后再创建 schema。

```sql
CREATE ROLE agent_dev LOGIN;
\password agent_dev
CREATE DATABASE ai_agent_dev ENCODING 'UTF8' TEMPLATE template0;
\connect ai_agent_dev
GRANT CONNECT ON DATABASE ai_agent_dev TO agent_dev;
CREATE SCHEMA agentscope AUTHORIZATION agent_dev;
CREATE SCHEMA agent_app AUTHORIZATION agent_dev;
```

在仓库根目录将 `.env.example` 复制为 `.env`。填写模型配置和下面的运行连接，迁移连接留空。开发账号将在这两个 schema 中创建、升级和读写表。

```dotenv
POSTGRESQL_DATABASE_URL=postgresql+asyncpg://agent_dev:ENCODED_PASSWORD@pg.example.test:5432/ai_agent_dev
```

## 正式环境，迁移与运行分开授权

管理员连接维护库，创建数据库和两个登录角色。迁移角色拥有应用的两个 schema 及其新建对象，业务请求通过运行角色访问。

```sql
CREATE ROLE agent_migrate LOGIN;
\password agent_migrate
CREATE ROLE app_agent LOGIN;
\password app_agent
CREATE DATABASE ai_agent_prod ENCODING 'UTF8' TEMPLATE template0;
\connect ai_agent_prod
GRANT CONNECT ON DATABASE ai_agent_prod TO agent_migrate, app_agent;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA agentscope AUTHORIZATION agent_migrate;
CREATE SCHEMA agent_app AUTHORIZATION agent_migrate;
GRANT USAGE ON SCHEMA agentscope, agent_app TO app_agent;

```

空库准备到这里即可启动。应用以迁移角色在同一事务中建表，并仅为本次新建的对象授予下表权限。运行角色仅使用三张模板表的 ID 序列。两条连接须使用不同的登录身份。

| 对象 | 运行权限 |
| --- | --- |
| 两张 `alembic_version` | SELECT |
| `agentscope.agents`、`agentscope.credentials` | SELECT、INSERT、UPDATE |
| `agentscope.sessions`、`agentscope.messages`、`agent_app.t_session`、`agent_app.t_run` | SELECT、INSERT、UPDATE、DELETE |
| `agent_app.log_session_event` | SELECT、INSERT、DELETE |
| 未启用的 SDK 表 | 无读写权限 |

**已有库从旧版授权升级**时保留数据和两张版本表，使用原对象所有者作为迁移身份。停服后由管理员连接业务库，撤销旧版默认授权。若迁移角色不同，请替换角色名。应用在启动时撤回旧版直接授予的多余表读写权限；角色继承或 PUBLIC 仍提供这些权限时，启动会失败并指出对象。已存在表的缺失授权由管理员按上表补齐。

```sql
ALTER DEFAULT PRIVILEGES FOR ROLE agent_migrate IN SCHEMA agentscope, agent_app
    REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM app_agent;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_migrate IN SCHEMA agentscope, agent_app
    REVOKE USAGE ON SEQUENCES FROM app_agent;
```

已有完整表结构、首次拆分运行角色的库，由管理员在目标库授予上述权限。

```sql
GRANT USAGE ON SCHEMA agentscope, agent_app TO app_agent;
GRANT SELECT ON agentscope.alembic_version, agent_app.alembic_version TO app_agent;
GRANT SELECT, INSERT, UPDATE ON agentscope.agents, agentscope.credentials TO app_agent;
GRANT SELECT, INSERT, UPDATE, DELETE ON agentscope.sessions, agentscope.messages,
    agent_app.t_session, agent_app.t_run TO app_agent;
GRANT SELECT, INSERT, DELETE ON agent_app.log_session_event TO app_agent;
GRANT USAGE ON SEQUENCE agent_app.t_session_id_seq, agent_app.t_run_id_seq,
    agent_app.log_session_event_id_seq TO app_agent;
```

生产 DDL 随版本评审，升级前按现场备份流程保留可恢复的备份。

```dotenv
POSTGRESQL_DATABASE_URL=postgresql+asyncpg://app_agent:ENCODED_RUNTIME_PASSWORD@pg.example.test:5432/ai_agent_prod?ssl=require
POSTGRESQL_MIGRATION_URL=postgresql+asyncpg://agent_migrate:ENCODED_MIGRATION_PASSWORD@pg.example.test:5432/ai_agent_prod?ssl=require
```

两条连接指向同一数据库。密码中的保留字符做 URL 编码。正式部署的运行与迁移连接都应显式设置 `?ssl=require` 或 `?ssl=verify-full`，后者需配置可信证书并校验主机名。省略参数时应用默认使用 `prefer`，可能回落到非加密连接。仅在已获准的非 TLS 测试环境使用 `?ssl=disable`。运行连接的会话时区由应用设为 `Asia/Shanghai`。

## 启动与核对

本机从 `backend/` 执行 `uv sync --locked` 和 `uv run --locked uvicorn app.main:app --port 8000 --workers 1`。Compose 从仓库根目录执行 `docker compose up -d --wait`。后端启动时依次升级 SDK 与模板的 Alembic 版本，校验运行连接后恢复未完成的会话状态。后续重启自动检查是否有新修订。运维需要单独运行迁移时，可在 `backend/` 执行 `uv run --locked python -m app.migrate`。

Compose 默认访问 `http://127.0.0.1:8080/api/health`；本机开发端口为 8000。健康检查通过后，可在页面发送首问，再通过 API 携同一会话 ID 续问。用**运行账号**连接业务库，执行以下 SQL 核对实际身份、版本及权限。正式环境的两个 `owns_schema`、两个 `can_create` 均应为假，`owned_tables` 应为 0。

```sql
SELECT current_database(), current_user;
SELECT nspname, pg_has_role(current_user, nspowner, 'USAGE') AS owns_schema,
       has_schema_privilege(current_user, oid, 'CREATE') AS can_create
FROM pg_namespace WHERE nspname IN ('agentscope', 'agent_app');
SELECT count(*) AS owned_tables FROM pg_tables
WHERE schemaname IN ('agentscope', 'agent_app') AND pg_has_role(current_user, tableowner, 'USAGE');
SELECT version_num FROM agentscope.alembic_version;
SELECT version_num FROM agent_app.alembic_version;
```

正式环境可用同一运行账号核对以下各行的 `can_write` 均为假。

```sql
SELECT tbl, has_table_privilege(current_user, tbl, blocked)
         OR CASE WHEN blocked_columns IS NULL THEN false ELSE has_any_column_privilege(current_user, tbl, blocked_columns) END AS can_write
FROM (VALUES
    ('agentscope.alembic_version', 'INSERT,UPDATE,DELETE', 'INSERT,UPDATE'),
    ('agent_app.alembic_version', 'INSERT,UPDATE,DELETE', 'INSERT,UPDATE'),
    ('agent_app.log_session_event', 'UPDATE', 'UPDATE'),
    ('agentscope.agents', 'DELETE', NULL),
    ('agentscope.credentials', 'DELETE', NULL)
) AS checks(tbl, blocked, blocked_columns);
```

启动错误会标出失败阶段。数据库返回 SQLSTATE 时，日志也会记录该代码。迁移阶段出现 `42501` 时，在管理员连接中核对目标数据库、schema 和已有对象的所有者。运行账号校验阶段若报告缺表、版本不符或缺少某项权限，按提示的 schema、表或序列检查。AgentScope 初始化需要对 `agents` 和 `credentials` 执行查询和 upsert，会话读写和删除还需要对 `sessions` 和 `messages` 执行 SELECT、INSERT、UPDATE 和 DELETE。已有表的授权缺失时，检查创建对象的角色和运行角色的实际权限。
