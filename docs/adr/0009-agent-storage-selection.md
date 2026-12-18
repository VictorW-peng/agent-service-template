---
status: accepted
---

# 统一启动入口，按 PostgreSQL 配置选择 Agent 存储

为让开发人员只配置模型就能开始对话，模板沿用同一条启动命令，按环境变量选择 [Agent 运行数据](../GLOSSARY.md) 的存储。可在项目根目录的 `.env` 中填写，进程环境变量优先。切换存储时只改配置并重启，不提供选库命令或命令行开关。

填写 `POSTGRESQL_DATABASE_URL` 时使用 PostgreSQL。可选的 `POSTGRESQL_MIGRATION_URL` 用于同库迁移账号，不能单独指定存储。两项均未填写时默认使用本地 SQLite 文件。PostgreSQL 配置不完整、连接失败或迁移失败时终止启动，避免故障时切到空库。

SQLite 用于单机、单进程开发。正式部署沿用 PostgreSQL，部署方需确保连接配置已传入。两种存储各自保留历史，切换时不搬迁数据。

MVP 阶段保证 SQLite 在同一版本重启后能恢复已保存的对话，暂不承诺跨版本自动迁移。遇到不兼容的库结构时保留原文件，提示开发人员备份并重新初始化。

## 业务数据由谁管理

SQLite 兼容范围限于 Agent 运行数据。业务团队按应用需要选择业务数据的保存方式。

| 使用场景 | Agent 运行数据 | 业务数据 |
| --- | --- | --- |
| 单机调试 Agent，未配置 PostgreSQL | 本地 SQLite 文件 | 无业务表 |
| 使用模板的业务表扩展 | PostgreSQL | 沿用 [ADR 0004](0004-business-code-ownership.md)，在同一数据库中使用独立的业务 schema，单独维护迁移历史 |
| 调用已有业务系统或自行接入数据源 | 按模板配置使用 SQLite 或 PostgreSQL | 由已有业务系统或业务团队管理 |

应用通过 `BusinessApp.database` 声明业务表时需要 PostgreSQL。缺少配置时，启动应明确提示这一依赖，避免跳过业务迁移后才在运行中发现缺表。

业务团队自行接入的数据源不参与模板的存储选择。模板不为它提供第二套连接配置、连接池或迁移管理。
