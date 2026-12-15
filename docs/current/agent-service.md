# Agent 服务与运行

## 职责

后端为当前应用的网页和 API 提供同一份会话历史。模板负责受理、状态查询、事件恢复和上下文选择，AgentScope Agent Service 负责排队执行、保存消息和 Agent 状态。首次部署见[数据库准备](../first-deployment.md)，调用示例见 [HTTP API](../../README.md#http-api)。

[装配入口](../../backend/app/bootstrap.py)读取业务包导出的 `application`。默认助手只依赖模型和数据库。提示词、工具、原生中间件、Agent 子类、保存后处理和业务路由均通过 [BusinessApp](../business-agent.md#开发业务-agent) 声明。

## 业务规则

- 一个 `session_id` 标识一段会话，一个 `run_id` 标识一次尝试。每次提问、重试或重新生成都会新增运行，历史保留原有尝试。第一阶段单进程运行，按应用共享会话，未做用户隔离。
- 普通追问沿用最近成功的状态。重试沿用原问题的 `base_run_id` 和业务对象，`retry_of_run_id` 指向直接来源，`original_run_id` 指向首次尝试。重新提交相同文字会创建新的原始运行。
- 看到流式正文时，运行可能仍在执行。SDK 保存最终回复和状态、必需的 `after_saved` 步骤成功后，才提交 `completed` 并推进 `context_head_run_id`。最终正文为空时跳过归档并判为失败。
- 例如 A、B、C 依次成功，重新生成 B 时仍从 A 开始。若新回答 B′ 成功，下一次追问接在 B′ 后。若 B′ 失败、停止或中断，追问仍从 C 继续。
- 同一会话最多有一个活动运行。用户停止确认后为 `stopped`。服务重启保留已提交的结果，未完成的运行标为 `interrupted`，不会自动重放。是否重试由调用方决定。停止不会撤销已完成的工具操作，重试可能再次调用工具。

## 页面与接口行为

| 操作 | 调用方可观察到的结果 |
| --- | --- |
| 受理 | `POST /api/runs` 接收 `input` 与可选的 `session_id`。省略 ID 创建会话，返回 202 和两个 ID。未知字段、空输入返回 422，会话不存在返回 404，已有活动运行返回 409。 |
| 对象引用 | 声明 [ContextPolicy](../business-agent.md#关联页面对象) 后可传 `context`。引用无法校验或原样恢复返回 422。受理与重试均按当前权限授权，拒绝访问返回 403，授权服务异常返回 503。 |
| 查询 | `GET /api/sessions/{sid}` 返回运行列表、活动运行、上下文起点和游标。可单独轮询 `GET /api/runs/{rid}`。 |
| 订阅 | 使用快照的 `cursor` 请求 `GET /api/sessions/{sid}/events?after={cursor}`。重连优先使用 `Last-Event-ID`。收到 `reset` 重新取快照，收到 `run.ended` 读取最终结果。 |
| 停止与重试 | 向 `/api/runs/{rid}/stop` 发送 POST 只影响指定运行。202 表示正在停止，须等待终态。向 `/api/runs/{rid}/retry` 发送无请求体、无查询参数的 POST，获得新运行 ID。历史引用无法恢复返回 409。 |
| 删除 | `DELETE /api/sessions/{sid}` 在有活动运行时返回 409。删除成功返回 204，两个入口都无法再读取该会话。 |

模型未配置、受理时数据库不可用或事务提交确认丢失都可能返回 503。若无法确认是否受理，先查询共享历史，避免重复提交。服务会核对未确认的事务，将已提交但未派发的运行标为中断。

## 关键数据流

1. [HTTP 接口](../../backend/app/framework/api/runs.py)校验后，[运行存储](../../backend/app/framework/db/store.py)在事务内记录会话和运行。受理提交后，经[运行管理](../../backend/app/framework/runtime/runs.py)交给 [Agent Service 适配层](../../backend/app/framework/agentscope/service.py)。
2. SDK 在 `agentscope` 保存消息和状态。模板在 `agent_app` 使用 `t_session`、`t_run` 和 `log_session_event` 记录会话控制信息、执行尝试和可恢复的事件。应用可注册独立业务 schema。三者共享数据库，各自维护迁移历史。业务写入用短事务，已提交的写入由业务按原始运行、对象和操作类型查重。
3. [内容合并](../../backend/app/framework/runtime/content.py)优先采用已持久化的回复块，缺失部分从事件恢复。优先用 `invocation_id` 配对同一次工具调用，旧事件按 `reply_id` 与 `tool_call_id` 配对。业务代码主动调用 MCP 时，只有显式提供的公开摘要进入对话。无法确定归属的片段单独展示，中断后缺少终态的调用标记为结果未知。
4. [网页](web-chat.md)与 API 根据同一会话快照继续追问。后端从成功起点恢复对话状态，调用方无需回传历史消息。
