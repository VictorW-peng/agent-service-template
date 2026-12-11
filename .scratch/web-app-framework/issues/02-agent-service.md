# 02 通过 Agent Service 执行并恢复上下文

Status: ready-for-agent

负责人：Agent Service 工单实施者（`codex/web-framework-sdk`）。

共享接口：`open_agent_service` 管理 SDK 生命周期。`execute` 接收会话、运行、输入消息和起始状态，通过回调报告事件，成功后返回 SDK 状态。`stop` 接收运行 ID。

Blocked by: 无

设计依据：[前后端设计](../design.md)的「Agent Service 如何接入、工具来源、首次受理、终态与重启」。

用官方 Agent Service 队列执行一次已受理输入，经事件回调暴露流式结果和确切执行句柄，交付实际模型路径。

## 验收

- [ ] 以官方 SQL 存储和进程内总线运行，成功确认回复和状态均已写入。
- [ ] 默认零工具、本地可插拔、MCP 发送前复核及多次工具调用按 ID 归属。
- [ ] 恢复起点状态、按运行停止、真实模型错误和客户端清理。
