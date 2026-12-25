# 01: 内置 MCP 声明、配置预检、Alembic 0010 迁移与持久化存储端口

Status: done

Blocked by: None (can start immediately)

## What to build

在 Agent 后端建立内置 MCP 暴露端的声明契约、配置预检与持久化存储基线，确保默认关闭时对既有业务应用零影响，并为后续 `/mcp` 服务端与写确认防重放提供多实例安全的数据底座：

1. **公开业务声明与架构边界**：在公共扩展层导出内置 MCP 的全部对外声明类型（暴露工具包装、委托主体与访问上下文、授权决定、输出收窄策略、写冲突异常、操作回执与回执提供方协议、自定义委托验证器协议及活动上下文读取器），并在 `BusinessApp` 上接入 `exposed_mcp_tools`、`mcp_delegation_verifier` 与 `mcp_receipt_provider`；锁定静态导入依赖矩阵，确保内置 MCP 层零代理 SDK 与零 ORM 依赖、声明模块零 Web/MCP 依赖，并维持系统集成层禁止导入 `mcp` 的单向约束。
2. **17 项环境变量配置与生产预检**：将全部 `AGENT_MCP_*` 配置纳入配置白名单与 `.env.example`（完整中文说明、单位与敏感标记，敏感凭据留空），实现启动与 `check production` 预检——校验配置范围与合法性、拦截 `AGENT_API_PREFIX` 与 `/mcp` 重叠、拦截非 `local` 或非回环监听缺失强 Bearer 或 Host 白名单、校验 `AGENT_MCP_DELEGATION_SECRET` 回退 `MCP_DELEGATION_SECRET` 的 32 位密钥长度，以及开启 Nacos 注册时的必填项检查；默认 `AGENT_MCP_SERVICE_ENABLED=false` 时不启用入站服务且不破坏默认助手。
3. **Alembic 0010 迁移、表权限校验与持久化存储端口**：新增数据库迁移建立复合自然主键防重放表 `t_mcp_confirmation_jti`（含过期索引）并扩展 `log_tool_audit` 检查约束允许 `owner_kind='service'`（含数据保护回退）；同步纳入 PostgreSQL 运行时表权限校验（`SELECT`/`INSERT`/`DELETE`）；实现极简两方法 `MCPStore` 协议及其数据库适配器，支持在 SQLite 与 PostgreSQL 上原子消费 `jti`（唯一冲突即拒绝重放、顺带清理过期记录）与写入 `source='mcp_inbound'` 的独立入站审计记录。

## 规格与设计依据

- **规格依据**：[用户故事 2、6、19、20、21](../spec.md#user-stories) · [实现决策 1、2（默认关闭与配置校验）、5（jti 表）、6（审计扩展）](../spec.md#implementation-decisions) · [验收清单 EM01、EM06（迁移与存储基线）](../spec.md#验收清单)
- **设计依据**：[§2.2 持久化存储接缝](../design.md#22-持久化存储接缝t_mcp_confirmation_jti-与-log_tool_audit) · [§3.1–3.3 目录落点与依赖矩阵](../design.md#3-目标目录改动落点与单向依赖矩阵) · [§4 公开扩展接口](../design.md#4-公开扩展接口appextensions) · [§5.1 配置项表](../design.md#51-新增-17-个环境变量全部纳入-config_keys-与-envexample) · [数据结构 §1–2 迁移与审计字段映射](../design.md#1-数据库迁移alembic-0010_embedded_mcp_service)

### 对后续工单的交接契约

- 向 `02` 提供全部公开声明类型、`MCPServiceSettings` 配置解析与校验结果、`MCPStore` Protocol（含 `DBMCPStore` 与测试用内存适配器），以及 `BusinessApp` 的三个新增字段校验。
- 向 `03` 提供经 SQLite/PostgreSQL 迁移与唯一约束验证的 `t_mcp_confirmation_jti` 原子消费与过期清理能力。

## 验收

本单承接 `EM01` 与 `EM06`（迁移与存储基线）。

- [x] **声明导出与静态依赖矩阵（EM01）**：公开扩展层完整导出内置 MCP 声明类型与 `BusinessApp` 新字段；静态导入依赖矩阵测试锁定内置 MCP 层零代理 SDK 与零 ORM 依赖、声明与存储端口子模块零 Web/MCP 依赖、系统集成层零 MCP 依赖。
  - 验证：`pytest -q tests/framework/fast/test_imports.py tests/framework/fast/test_mcp_service_rules.py tests/framework/fast/test_environment.py tests/framework/test_mcp_service_store.py tests/framework/test_store_migrations.py tests/framework/test_run_context_migration.py tests/framework/test_sqlite_storage.py tests/framework/test_business_database.py tests/framework/test_observation_postgres.py`（108 passed, 7 skipped [需实时 PostgreSQL], 146 subtests passed；`app.extensions` 导出全部 13 项声明符号及 `BusinessApp` 3 项字段，依赖矩阵与第三方禁令全通过）。
- [x] **配置白名单、默认关闭与生产预检（EM01）**：17 个 `AGENT_MCP_*` 变量纳入配置白名单与 `.env.example`（敏感项标“敏感”并留空）；`AGENT_MCP_SERVICE_ENABLED=false` 时不暴露 `/mcp` 且既有默认测试行为不变；启动与 `check production` 准确拦截 `api_prefix` 冲突、非 local/非回环缺失 Bearer 或 Host 白名单、密钥不足 32 位、非法契约版本及非法 TTL/字节上限。
  - 验证：上述回归（108 passed）叠加 `test_extensions.py`、`test_api_prefix.py`、`test_storage_startup.py`、`test_service.py`（161 passed, 10 skipped [PostgreSQL/Linux], 162 subtests passed）与 `pytest -q scripts/tests/test_release.py`（17 passed, 1 skipped [Docker]）。
- [x] **Alembic 0010 迁移、数据保护回退与表权限校验（EM06）**：升级迁移在 SQLite 与 PostgreSQL 均成功创建 `t_mcp_confirmation_jti`（复合自然主键 + 过期索引）并放宽 `log_tool_audit.owner_kind` 允许 `'service'`；存在新数据时 `downgrade()` 拒绝无损回退，空数据时可正常回退；运行时表权限校验覆盖 `t_mcp_confirmation_jti`（`SELECT`/`INSERT`/`DELETE`）。
  - 验证：`test_mcp_service_store.py`、`test_store_migrations.py`、`test_run_context_migration.py`、`test_sqlite_storage.py`（含于上述 108 passed 回归：SQLite 实机升级/空数据回退/有数据拒绝回退、PostgreSQL 离线 DDL 升级与回退保护、`REQUIRED_TABLE_PRIVILEGES` 权限校验均通过；实时 PostgreSQL 专项因离线环境未配 `STORE_TEST_POSTGRESQL_URL` 跳过）。
- [x] **原子防重放与独立审计落盘（EM06）**：`DBMCPStore` 对同一 `(issuer, audience, jti)` 首次消费返回 `True`、重复消费（含并发或双实例共享库）返回 `False`，自动清理 `expires_at <= now` 过期记录；入站审计支持 `owner_kind='user'|'service'`、`source='mcp_inbound'`、本地唯一 `invocation_id`、关联 `related_invocation_id` 与 `request_id`，绝不写入 `t_write_operation`。
  - 验证：`test_mcp_service_store.py`（含于上述 108 passed 回归：覆盖单实例/并发/双引擎共享库原子防重放、过期清理及 `log_tool_audit` 独立写入且 `t_write_operation` 为 0 行）。
