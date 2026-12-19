# Agent 服务与运行

## 职责

后端为当前应用的网页和 API 提供同一份会话历史。模板负责受理、状态查询、事件恢复和上下文选择，AgentScope Agent Service 负责排队执行、保存消息和 Agent 状态。首次部署见[数据库准备](../first-deployment.md)，调用示例见 [HTTP API](../../README.md#http-api)。

[装配入口](../../backend/app/bootstrap.py)读取业务包导出的 `application`。默认助手在本机只需配置模型即可开始对话。提示词、工具、原生中间件、Agent 子类、保存后处理和业务路由均通过 [BusinessApp](../business-agent.md#开发业务-agent) 声明。

## 业务规则

- 一个 `session_id` 标识一段会话，一个 `run_id` 标识一次尝试。每次提问、重试或重新生成都会新增运行，历史保留原有尝试。第一阶段单进程运行，按应用共享会话，未做用户隔离。
- 普通追问沿用最近成功的状态。重试沿用原问题的 `base_run_id` 和业务对象，`retry_of_run_id` 指向直接来源，`original_run_id` 指向首次尝试。重新提交相同文字会创建新的原始运行。
- 看到流式正文时，运行可能仍在执行。SDK 保存最终回复和状态，必要的保存后回调（普通文本兼容的 `after_saved` 或统一结果回调 `after_result`）成功后，才提交 `completed` 并推进 `context_head_run_id`。普通文本最终正文为空时跳过回调并判为失败；结构化运行必须有校验通过的对象，正文可为空。
- 例如 A、B、C 依次成功，重新生成 B 时仍从 A 开始。若新回答 B′ 成功，下一次追问接在 B′ 后。若 B′ 失败、停止或中断，追问仍从 C 继续。
- 同一会话最多有一个活动运行。停止请求一旦提交，在线收尾时优先判为 `stopped`。停止不会撤销已完成的工具操作，重试可能再次调用工具。
- 只有运行中的[正文预览](../GLOSSARY.md)可先于保存显示。受理、状态、工具记录和终态都先提交再发布。正常完成、停止、超时或其他失败时，先保存已接收的正文，再发布终态。数据库暂时不可用时，终态确认可能晚于执行上限。
- 服务重启只恢复已保存内容，未确认结束的运行标为 `interrupted`。用户可能失去已看到但未保存的末段。服务不会自动重发输入、重做工具调用或归档。见 [ADR 0006](../adr/0006-stream-before-persistence.md)。

### 模型参数与分层提示词

启动时分别校验业务默认值和部署配置。`MODEL_GENERATION_PARAMS` 按顶层字段覆盖默认值，`null` 取消该字段。`MODEL_MAX_TOKENS_FIELD` 决定输出长度使用哪个请求字段。回答、工具选择及工具返回后的推理共用应用参数，自动摘要沿用模型默认值。模型端点返回 400 或 422 时，运行失败并提示检查参数和工具定义，服务不会自动重发。

每次推理前，后端按通用约束、Agent 专属指令、本次业务要求、运行环境和可用能力的顺序组装一条系统提示词。空的可选段会省略。工具名称和用途与最终发送的工具列表一致。已获准但暂不可用的工具只说明受影响的业务功能。

业务代码通过 [`Run.update_prompt`](../business-agent.md#提供本次要求和业务数据) 分别更新要求和获准数据，下一次推理生效。数据放在单独的临时用户消息中，仅供分析。临时要求和数据不写入历史。追问保留历史回答与工具结果，以当前授权的业务对象为准。重试恢复原问题、对象引用和对话起点，重新授权、获取工具并预查，使用当前指令与参数。

[本地请求调试](../business-agent.md#生成参数与本地调试)默认关闭。在仓库根目录运行 `python scripts/dev.py backend --start --show-model-requests`，可按运行 ID 和序号核对实际请求。输出会遮盖已知凭据，仍可能包含敏感业务数据。仅在可信环境中使用测试会话，调试后去掉开关并重启。

### 工具接入与结果展示

通过 [静态 MCP 清单](../../README.md#按固定地址接入-mcp) 或 Nacos 接入服务。两种来源可同时启用。发现同名服务后，双方的冲突项都会停用，其他服务继续工作。静态清单在启动时读取，修改后需重启。工具输入定义发生变化时，暂停调用受影响的工具，恢复原定义后可重新启用。接受新定义需重启并重新核验。

`tools` 限定业务可用的 MCP 工具，`modelTools` 限定模型能选择的子集。省略 `modelTools` 时，静态服务仅允许业务调用，Nacos 沿用 `tools`。两者显式设为 `[]` 时都只允许业务调用。Windows 上 MCP 客户端不保留空闲 HTTP 连接，后续请求重新建连。

业务代码可用 `run.call_mcp` 或 `run.call_direct` 获取完整结果，只有显式提供的 `summarize` 摘要会进入对话。供模型调用的 [HTTP／SDK 直连函数](../business-agent.md#接入工具) 须注册到 `local_tools`，并声明 `public_result`，或在 `BusinessApp.tool_results` 中为该函数配置 `ToolResultRule`；两者都未提供时启动失败。未启用 `ToolResultRule` 的工具沿用原有 `public_result` 和流式展示。启用规则后，模型和公开两侧分别按规则筛选、限长，模型、实时事件和历史回放只使用各自筛选后的结果；公开侧转换失败时以 `conversion_failed` 标记且不展示原值。`BusinessApp.tool_results` 与 `ToolResultRule` 的声明、`"same"`、长度限制和失败隔离见[开发指南](../business-agent.md#分别设置模型和公开工具结果)。调用记录中，直连函数的来源为 `local`，两类 MCP 工具的来源均为 `mcp`，发起方另行记录。

### 结构化终稿与工具结果状态

业务应用可在 `BusinessApp.output_types` 注册可选输出类型。`GET /api/app` 的 `output_types` 按声明顺序列出 `name` 和 `description`，未注册时为 `[]`。`POST /api/runs` 可带可选的 `output_type`，省略即普通文本；未知名、空白、非字符串以及调用方传入 Schema 等未知字段返回 422，且不创建运行。`Run.output_type` 可供本次预查、提示词和保存后处理读取；重试沿用原类型名，类型已下线时返回 409。完整声明见[开发指南](../business-agent.md#结构化终稿)。

启动时检查输出模型和嵌套对象的严格校验、额外字段策略及声明的默认值。嵌套 `TypedDict` 的有效配置也必须禁止宽松转换和额外字段。使用 `default_factory` 时须开启 `validate_default=True`，让 Pydantic 每次校验实际返回值。

运行详情和会话历史中的每条运行都包含 `output_type`、`answer` 和 `structured_output`。`output_type` 保留本次选择（普通文本为 `null`），失败时仍可识别；只有 `completed` 的结构化运行才返回校验通过的对象（空对象 `{}` 也是有效对象），其余情况为 `null`。正文和对象可同时存在；只有对象的成功回答 `answer` 为空字符串。历史按保存原样返回，不按当前 Schema 重验。

工具的 `status` 表示调用是否成功，`output_status` 表示公开 `output` 的展示状态：`available` 可展示（含空数组或含空数组的对象）、`hidden` 隐藏（`output` 为 `null`）、`truncated` 文本已截断、`too_large` 结构化结果超限（`null`）、`conversion_failed` 公开侧转换失败（`null`）。调用失败、拒绝或超时时两字段均为 `null`；旧记录没有展示状态时也返回 `null`。`output_status` 只说明能展示什么，不证明源数据完整。规则声明与两侧转换见[工具结果筛选](../business-agent.md#分别设置模型和公开工具结果)。

回调方面，`after_result` 必须是可接收一个 `RunResult` 的 `async def`；`after_saved` 保留既有兼容契约（接收正文并返回 awaitable，可为 `async def` 或返回 Future 的同步函数）。两者只能绑定一个；结构化运行不支持 `after_saved`。冲突或不兼容在模型调用前失败，详见[开发指南](../business-agent.md#统一结果回调与-runresult)。

### 存储选择与会话历史

本机和镜像使用同一套[选库规则](../adr/0009-agent-storage-selection.md)。[启动入口](../../backend/app/framework/db/startup.py)只根据 `POSTGRESQL_DATABASE_URL` 选择 Agent 运行数据的存储，进程环境变量优先于仓库根目录的 `.env`。修改后用原命令重启，启动日志会显示所选存储。

| 配置 | 启动行为 |
| --- | --- |
| 未设置或留空，未声明模板业务表 | 使用工作区内的 `.storage/agent.sqlite3`，首次启动自动创建文件。日志显示实际路径。 |
| 未设置或留空，已通过 `BusinessApp.database` 声明业务表 | 提示业务表需要 PostgreSQL，停止启动。 |
| 已填写 | 使用 PostgreSQL。配置、连接、迁移或权限校验失败时停止启动，已有 SQLite 文件保持不变。 |

**本机调试**时，SQLite 仅用于单机单进程开发。从 `backend/` 启动时默认工作区为 `backend/.agent-workspace/`，可用 `AGENT_WORKSPACE_DIR` 指定其他目录。同一版本、工作区和应用身份下，重启后可查历史、补读事件并继续追问。

SQLite 只保证模板自行生成且未经人工修改的表结构，暂不支持跨版本自动迁移。[文件校验](../../backend/app/framework/db/sqlite.py)失败会保留原文件。文件损坏或格式不兼容时，先停服并备份整个 `.storage` 目录，确认需要空库后移开原目录再启动。

**正式部署**时须显式配置 PostgreSQL，并核对启动日志。服务启动和独立迁移命令共用[迁移锁和各域修订](../../backend/app/framework/db/migrations.py)。同一账号负责迁移、[权限校验](../../backend/app/framework/db/permissions.py)及应用读写。原先分设账号的部署升级前须核对[已有对象的权限和所有权](../first-deployment.md#已有环境升级)。

**切换存储**时，两种存储各自保留历史，应用不会复制或同步数据。恢复原连接或本地工作区并使用原应用身份，即可继续读取对应的会话。缺少模型配置时仍可查询历史，发起新运行返回 503。业务团队自行管理的数据源不参与选库。

## 页面与接口行为

| 操作 | 调用方可观察到的结果 |
| --- | --- |
| 受理 | `POST /api/runs` 接收 `input`、可选的 `session_id` 与可选的 `output_type`。省略 ID 创建会话，省略类型按普通文本；返回 202 和两个 ID。未知字段、空输入、未知或非法输出类型返回 422，会话不存在返回 404，已有活动运行返回 409。 |
| 应用信息 | `GET /api/app` 返回页面展示内容、工具列表与 `output_types`，每项仅含 `name` 和 `description`；未注册时为空列表。 |
| 对象引用 | 声明 [ContextPolicy](../business-agent.md#关联页面对象) 后可传 `context`。引用无法校验或原样恢复返回 422。受理与重试均按当前权限授权，拒绝访问返回 403，授权服务异常返回 503。 |
| 查询 | `GET /api/sessions/{sid}` 返回运行列表、活动运行、上下文起点和游标；运行记录包含 `output_type`、`answer`、`structured_output` 和带 `output_status` 的工具记录。可单独轮询 `GET /api/runs/{rid}`。 |
| 订阅 | 使用快照的 `cursor` 请求 `GET /api/sessions/{sid}/events?after={cursor}`。默认只接收已提交事件，追加 `&live=1` 可提前显示正文。重连优先使用 `Last-Event-ID`。 |
| 停止与重试 | 向 `/api/runs/{rid}/stop` 发送 POST 只影响指定运行。202 表示正在停止，须等待终态。向 `/api/runs/{rid}/retry` 发送无请求体、无查询参数的 POST，获得新运行 ID，并沿用原问题、对话起点与输出类型名。历史引用无法恢复或原输出类型已下线返回 409。 |
| 删除 | `DELETE /api/sessions/{sid}` 在有活动运行时返回 409。删除成功返回 204，两个入口都无法再读取该会话。 |

模型未配置、受理时数据库不可用或事务提交确认丢失都可能返回 503。若无法确认是否受理，先查询共享历史，避免重复提交。服务会核对未确认的事务，将已提交但未派发的运行标为中断。

### 正文订阅与恢复

默认订阅和实时订阅共用会话的恢复游标。每个 `answer.delta` 都是已提交的一批正文，按 SSE ID 去重后追加一次。实时订阅完成初始补读后，`stream.ready` 给出对应游标、活动运行及其已保存的末段序号 `through`。此后按运行内序号 `n` 显示 `answer.preview`。就绪帧和预览帧都没有 SSE ID。

例如预览 1、2 已显示“甲乙”。确认批次 `first=1, through=1` 带回“甲”时，把“甲”计入已保存前缀，保留预览 2 的“乙”。页面仍显示“甲乙”，只有已提交事件推进游标。下一次运行的正文序号重新从 1 开始。

断线、收到 `reset` 或无法确认片段连续时，关闭旧连接、丢弃未确认末段，重新读取快照并订阅。慢订阅积压超限只重置该连接。收到 `run.ended` 后查询运行终稿与最新会话，收到 `session.deleted` 后停止展示。具体字段和旧版兼容方式见[订阅与恢复](../../README.md#订阅与恢复)。

### 超时与排查

每次请求模型分别限制连接、首次有效响应和后续流空闲，默认依次为 10、60、60 秒。非空正文、可识别的推理或有效工具调用增量算进展，心跳和空帧不延长等待。只有等待模型的时间计入空闲。工具结束后再次调用模型，重新计算首次响应时间。

MCP 和 HTTP／SDK 直连的单次调用时限默认为 20 秒。MCP 通过 [`MCP_CALL_TIMEOUT_SECONDS`](../../README.md#运行与模型超时) 设置，直连函数通过 `@direct_tool(timeout=...)` 单独设置。超时或停止后，下游仍可能完成已发出的操作。未收到确认时记为结果未知，模板不会自动重放。

整轮执行默认上限 600 秒，覆盖工具发现、所有模型和工具调用、SDK 保存和必要的保存后处理，持续出字不重置总时限。先到的时限生效。模型或整轮执行超时均显示“本次请求超时。”，超时前接收的正文仍可查询。按 `run_id` 查看日志中的 `stage` 和 `elapsed_ms`。若同一轮先记录模型阶段超时，收尾又记录整体超时，按同一个运行排查。变量与阶段名称见[运行与模型超时](../../README.md#运行与模型超时)。

## 关键数据流

1. [HTTP 接口](../../backend/app/framework/api/runs.py)校验后，[运行存储](../../backend/app/framework/db/store.py)在事务内记录会话和运行。受理提交后，经[运行管理](../../backend/app/framework/runtime/runs.py)交给 [Agent Service 适配层](../../backend/app/framework/agentscope/service.py)。
2. SDK 保存消息和状态。模板用 `t_session`、`t_run` 和 `log_session_event` 记录会话、运行和事件。SQLite 将两组表保存在同一文件中，用短事务串行写入。使用 PostgreSQL 时，SDK 和模板分别写入 `agentscope` 和 `agent_app`。模板业务表使用同库独立的业务 schema，各域独立维护迁移历史。业务写入用短事务，已提交的写入由业务按原始运行、对象和操作类型查重。
3. [运行输出](../../backend/app/framework/runtime/output.py)按运行、回复和内容块合并正文。首段到达后即可预览。当前批次从首段起满 100 毫秒、达到 4 KiB 或 64 段时封批，切换内容块、遇到工具事件或收尾也会提前封批。待保存内容达到上限时暂停接收，确认后继续。提交回执丢失时按来源核对原批次，避免重复追加。
4. [订阅分发](../../backend/app/framework/runtime/events.py)先登记订阅并捕获待确认末段，再按已提交进度补读。追平后直接分发正文和工具事件的提交回执。会话快照与补读只包含已提交的数据。SQLite 使用显式读事务，PostgreSQL 使用可重复读的只读事务，读取快照时无需等待会话行锁。预览和在线订阅保存在进程内，部署仍使用[单实例、单工作进程](../../README.md#流式输出部署与回退)。
5. [内容合并](../../backend/app/framework/runtime/content.py)优先采用已持久化的回复块，缺失部分从事件恢复。优先用 `invocation_id` 配对同一次工具调用，旧事件按 `reply_id` 与 `tool_call_id` 配对。无法确定归属的片段单独展示，中断后缺少终态的调用标记为结果未知。
6. [网页](web-chat.md)与 API 根据同一会话快照继续追问。后端从成功起点恢复对话状态，调用方无需回传历史消息。历史成功快照、重试和重新生成能力保持不变。[ADR 0008](../adr/0008-answer-replay-window.md) 的一小时回放窗口留待存储治理阶段实施，当前没有按时回收正文增量的任务。
