# 01 持久化受理、查询与恢复

Status: ready-for-agent

负责人：持久化工单实施者（`codex/web-framework-store`）。

共享接口：`Store` 受理输入并提供会话快照、SDK 派发参数、运行状态变更和持久化事件。SDK 提供按消息 ID 读取终稿与按会话 ID 读取标题的接口。

Blocked by: 无

设计依据：[前后端设计](../design.md)的「数据结构、首次受理、终态与重启」。

用 SQLAlchemy、双 schema 迁移及三张模板表实现会话与运行存储接口，供应用和测试直接调用。

## 验收

- [ ] 真实 PG 预检时，根目录配置的服务在认证前拒绝 TLS 握手，未发送凭据或执行 DDL。版本、角色、双迁移幂等和数据库实物约束待核对。离线已核对 SDK 与模板迁移 head 并编译 PostgreSQL 方言 DDL。
- [ ] SQLite 离线测试已验证活动槽冲突、旧轮重试起点与成功事务推进指针；实际 PG 并发竞争待执行。在已迁移测试库中通过 `STORE_TEST_POSTGRESQL_URL` 显式指定验收连接，运行 `python -m unittest discover -s tests -p test_store_postgres.py`。
- [x] 离线事务测试已验证已提交文本、未知工具结果、重复恢复、SDK 终稿按块去重、共享删除的查询屏蔽和待清理标记。应用和 SDK 的进程级重启见 04、05 的验收。

离线验证在 `backend/` 执行 `python -m unittest discover -s tests -p "test_store*.py"`，7 项通过，真实 PG 用例因未提供可用 TLS 测试连接跳过。
