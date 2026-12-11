# 首次部署准备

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

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES
    IN SCHEMA agentscope, agent_app TO app_agent;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA agentscope, agent_app TO app_agent;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_migrate IN SCHEMA agentscope, agent_app
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_agent;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_migrate IN SCHEMA agentscope, agent_app
    GRANT USAGE ON SEQUENCES TO app_agent;
```

两组默认授权覆盖首次迁移创建的表和序列。应用使用两个不同的数据库角色时，迁移角色在同一个事务内升级两套 schema，并撤回运行角色对两张 `alembic_version` 表的 INSERT、UPDATE、DELETE，以及对 `agent_app.log_session_event` 的 UPDATE。事务提交后，运行角色可以读取版本号，写入和清理事件。如果运行角色通过其他角色或 PUBLIC 仍保有上述写权限，应用会停止启动，请管理员核对角色继承和授权来源。

已有库升级时保留原库和两个版本表。使用原对象所有者作为迁移身份，或由管理员将这两个 schema 及其中表、序列的所有权移交给迁移角色。变更 schema 所有者后，还须单独处理已有表的所有权。停服期间，为独立的运行角色执行上面的现有对象授权和默认授权，并核对它未继承所有者角色。生产 DDL 随版本评审，升级前按现场备份流程保留可恢复的备份。

```dotenv
POSTGRESQL_DATABASE_URL=postgresql+asyncpg://app_agent:ENCODED_RUNTIME_PASSWORD@pg.example.test:5432/ai_agent_prod
POSTGRESQL_MIGRATION_URL=postgresql+asyncpg://agent_migrate:ENCODED_MIGRATION_PASSWORD@pg.example.test:5432/ai_agent_prod
```

两条连接指向同一数据库。密码中的保留字符做 URL 编码。TLS 默认使用 `prefer`；按部署要求可在连接串末尾加 `?ssl=disable`、`?ssl=require` 或 `?ssl=verify-full`。运行连接的会话时区由应用设为 `Asia/Shanghai`。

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

正式环境可用同一运行账号核对以下三行的 `can_write` 均为假。

```sql
SELECT tbl, has_table_privilege(current_user, tbl, blocked)
         OR has_any_column_privilege(current_user, tbl, blocked_columns) AS can_write
FROM (VALUES
    ('agentscope.alembic_version', 'INSERT,UPDATE,DELETE', 'INSERT,UPDATE'),
    ('agent_app.alembic_version', 'INSERT,UPDATE,DELETE', 'INSERT,UPDATE'),
    ('agent_app.log_session_event', 'UPDATE', 'UPDATE')
) AS checks(tbl, blocked, blocked_columns);
```

启动错误会标出失败阶段。数据库返回 SQLSTATE 时，日志也会记录该代码。迁移阶段出现 `42501` 时，在管理员连接中核对目标数据库、schema 和已有对象的所有者。运行账号校验阶段若报告缺表、版本不符或缺少某项权限，按提示的 schema、表或序列检查。AgentScope 初始化需要对 `agents` 和 `credentials` 执行查询和 upsert，会话读写和删除还需要对 `sessions` 和 `messages` 执行 SELECT、INSERT、UPDATE 和 DELETE。核对创建这些对象的角色与默认授权中的迁移角色一致。
