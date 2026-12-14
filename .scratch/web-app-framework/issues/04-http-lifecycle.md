# 04 打通 HTTP 运行、订阅、停止与重试

Status: done

负责人：HTTP 联调工单实施者。

共享接口：将 01 的 `Store` 与 02 的 Agent Service 组合为设计中定义的 HTTP API。对外游标编码为 `session_id:seq`。

Blocked by: 01、02

设计依据：[前后端设计](../design.md)的「模板 HTTP API、关键流程 1–4」。

组合数据库和 SDK 适配器，实现应用生命周期、会话及运行的公开端点。

## 验收

- [x] 已通过 HTTP 验证 202/404/409/422/503、只读直达、会话级 SSE 补读、游标重置和删除通知。模拟数据库拒写时受理回滚，未留下空会话。
- [x] 已通过真实 SDK 队列核对按运行停止、并行会话、旧轮重试的模型输入与后续成功指针。共享删除后列表、详情、运行、订阅、重试、停止和续问均已验证。
- [x] 四个窗口在文件型 SQLite、真实 SDK 和可控模型下分别硬终止并双重启，已通过恢复内容、成功指针、无模型或工具重派检查。同一 PostgreSQL 测试库复验四个窗口均通过，每次硬终止后连续启动两次。

验证命令在 `backend/` 执行。

- `uv run --locked python -m unittest discover -s tests` 共 84 项，83 项通过，1 项 PostgreSQL 专用测试跳过。含 HTTP 请求、真实 SDK 工具调用、Nacos 策略变化与发送前复核。
- `uv run --locked python tests/check_restart.py` 覆盖受理后入队前、片段送达、SDK 已保存、模板成功事务已提交四个窗口。在已迁移的测试库运行 `uv run --locked python tests/check_restart.py --postgres`，accepted、partial、sdk-saved、committed 均通过。

- [x] 复审补验：建连拒绝与超时在受理前返回 503，未派发且无新记录。

2026-12-12　真实 POST 路由的建连故障注入覆盖拒绝、超时、数据库启动中及多地址失败，均返回 503，未产生新会话、运行、事件或派发。终态写入临时断连后只重试提交，模型调用一次。四个强制退出窗口在非 owner PostgreSQL 连接上均通过。
