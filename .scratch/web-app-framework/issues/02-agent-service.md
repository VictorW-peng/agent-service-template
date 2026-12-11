# 02 通过 Agent Service 执行并恢复上下文

Status: done

负责人：Agent Service 工单实施者（`codex/web-framework-sdk`）。

共享接口：`open_agent_service` 管理 SDK 生命周期。`execute` 接收会话、运行、输入消息和起始状态，通过回调报告事件，成功后返回 SDK 状态。`stop` 接收运行 ID。

Blocked by: 无

设计依据：[前后端设计](../design.md)的「Agent Service 如何接入、工具来源、首次受理、终态与重启」。

用官方 Agent Service 队列执行一次已受理输入，经事件回调暴露流式结果和确切执行句柄，交付实际模型路径。

## 验收

- [x] 以官方 SQL 存储和进程内总线运行，成功确认回复和状态均已写入。
- [x] 默认零工具、本地可插拔、MCP 发送前复核及多次工具调用按 ID 归属。
- [x] 恢复起点状态、按运行停止、真实模型错误和客户端清理。


## 验证记录

在 `backend/` 运行以下命令。

- `uv run --locked python -m unittest discover -s tests -p test_agent_service.py` 通过 5 项。实际启动 SDK 生命周期、官方异步 SQL 存储（SQLite）及内存总线。测试端点收到零工具、可插拔函数、同名两次调用及恢复后的上下文；核对 SDK 回复回读、定向停止、403、请求超时、截断和模型客户端关闭。
- `uv run --locked python -m unittest discover -s tests -p test_local_tools.py` 通过零注册用例。
- `uv run --locked python -m unittest discover -s tests -p test_catalog.py` 通过 30 项，覆盖本地名称冲突、MCP 定义与发送前授权复核。
- PostgreSQL 部署和现场模型联调由工单 05 验收。此处 SDK 测试使用可控模型响应。

- [x] 复审补验：同一运行的两条 SDK 回复重复使用 call_1，按回复保存独立结果。

2026-12-12　两条 SDK 回复复用 call_1，保存不同的工具名称、来源和结构化结果，并写入旧版可能携带错误来源的结束事件。PostgreSQL、运行 API 和刷新后的 Chromium 页面均保留正确的两条记录。后端用例覆盖原始 SSE、游标续读和旧记录归属。
