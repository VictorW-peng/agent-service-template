# 01 持久化受理、查询与恢复

Status: done

负责人：持久化工单实施者（`codex/web-framework-store`）。

共享接口：`Store` 受理输入并提供会话快照、SDK 派发参数、运行状态变更和持久化事件。SDK 提供按消息 ID 读取终稿与按会话 ID 读取标题的接口。

Blocked by: 无

设计依据：[前后端设计](../design.md)的「数据结构、首次受理、终态与重启」。

用 SQLAlchemy、双 schema 迁移及三张模板表实现会话与运行存储接口，供应用和测试直接调用。

## 验收

- [x] PostgreSQL 15.17、UTF8、Asia/Shanghai，app_agent 拥有预建的两个 schema。已核对各表 DML、三个序列 USAGE 和活动运行的部分唯一索引。两次迁移及 Compose 重启后均为 0005_voice_profiles 和 0001_runs。
- [x] 在真实库同时提交两次续问，仅受理一次，冲突指向同一活动运行。更换连接池、连续恢复两次后，成功指针、文本和游标补读均通过。
- [x] 离线事务测试已验证已提交文本、未知工具结果、重复恢复、SDK 终稿按块去重、共享删除的查询屏蔽和待清理标记。应用和 SDK 的进程级重启见 04、05 的验收。

在 backend/ 设置 STORE_TEST_POSTGRESQL_URL 后执行 `uv run --locked python -m unittest discover -s tests`，93 项通过，含真实库并发受理与恢复。

- [x] 复审补验：启动自动迁移、旧库审计默认值升级、缺表回退及大历史分批删除。

2026-12-12　PostgreSQL 15.20 独立空库完成单账号首次启动和重启。两个并发迁移成功；在专用库删去一张模板表后从 head 回退到 base，再升级成功。原 PostgreSQL 15.17 测试库保留 0001_runs 的真实对话，升级到 0002_audit_defaults 后取得原上下文并续问成功。六个审计字段默认值均为 CURRENT_TIMESTAMP。真实 PG 清理 2,502 条事件和 2,501 条运行的逐批行数为 1000、1000、502、1000、1000、501，最后删除 1 条会话记录。test_store_purge 另覆盖子进程中断、双重清理与其他会话隔离。
