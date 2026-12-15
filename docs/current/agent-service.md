# Agent 服务与运行

## 职责

后端为当前应用的网页和 API 提供同一份会话历史。模板负责受理、状态查询、事件恢复和上下文选择，AgentScope Agent Service 负责排队执行、保存消息和 Agent 状态。首次部署见[数据库准备](../first-deployment.md)，调用示例见 [HTTP API](../../README.md#http-api)。

## 业务规则

- 一个 `session_id` 标识一段会话，一个 `run_id` 标识一次尝试。每次提问、重试或重新生成都会新增运行，历史保留原有尝试。第一阶段单进程运行，按应用共享会话，未做用户隔离。
- 只有成功的运行推进 `context_head_run_id`。普通追问沿用最近成功的状态。重试使用原运行的 `base_run_id`，并以 `retry_of_run_id` 关联原运行。重试首轮从初始状态开始。
- 例如 A、B、C 依次成功，重新生成 B 时仍从 A 开始。若新回答 B′ 成功，下一次追问接在 B′ 后。若 B′ 失败、停止或中断，追问仍从 C 继续。
- 同一会话最多有一个活动运行。服务重启后保留已提交的结果，未完成的运行标为中断。是否重试由调用方决定。停止不会撤销已完成的工具操作，重试可能再次调用工具。

## 页面与接口行为

| 操作 | 调用方可观察到的结果 |
| --- | --- |
| 受理 | `POST /api/runs` 仅接收 `input` 与可选的 `session_id`。省略 ID 创建会话，返回 202 和两个 ID。未知字段、空输入返回 422，会话不存在返回 404，已有活动运行返回 409。 |
| 查询 | `GET /api/sessions/{sid}` 返回运行列表、活动运行、上下文起点和游标。可单独轮询 `GET /api/runs/{rid}`。 |
| 订阅 | 使用快照的 `cursor` 请求 `GET /api/sessions/{sid}/events?after={cursor}`。重连优先使用 `Last-Event-ID`。收到 `reset` 重新取快照，收到 `run.ended` 读取最终结果。 |
| 停止与重试 | 向 `/api/runs/{rid}/stop` 发送 POST 只影响指定运行。202 表示正在停止，须等待终态。向 `/api/runs/{rid}/retry` 发送 POST 获得新运行 ID。 |
| 删除 | `DELETE /api/sessions/{sid}` 在有活动运行时返回 409。删除成功返回 204，两个入口都无法再读取该会话。 |

模型未配置、受理时数据库不可用或事务提交确认丢失都可能返回 503。若无法确认是否受理，先查询共享历史，避免重复提交。服务会核对未确认的事务，将已提交但未派发的运行标为中断。

## 关键数据流

1. [HTTP 接口](../../backend/app/framework/api/runs.py)校验后，[运行存储](../../backend/app/framework/db/store.py)在事务内记录会话和运行。受理提交后，经[运行管理](../../backend/app/framework/runtime/runs.py)交给 [Agent Service 适配层](../../backend/app/framework/agentscope/service.py)。
2. SDK 在 `agentscope` 保存消息和状态。模板在 `agent_app` 使用 `t_session`、`t_run` 和 `log_session_event` 记录会话控制信息、执行尝试和可恢复的事件。双方共享 SQLAlchemy 异步引擎，分别管理事务。
3. [内容合并](../../backend/app/framework/runtime/content.py)优先采用已持久化的回复块，缺失部分从事件恢复。同一运行内按 `reply_id` 与 `tool_call_id` 配对，避免不同回复复用调用 ID 时结果串联。无法确定归属的片段单独展示，中断后缺少终态的调用标记为结果未知。
4. [网页](web-chat.md)与 API 根据同一会话快照继续追问。调用方只发送本轮输入和会话 ID，上下文由后端恢复。
