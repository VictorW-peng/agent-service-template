# MVP 任务 08 · 日志、Token、用量预算与工具审计设计

规格见 [spec.md](spec.md)，术语和决策依据见[术语表](../../docs/GLOSSARY.md)与 [ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md)。

## 模块与接口

### 1. 设计结论与现状核对

**每次运行持有一份观测状态。** 模型适配器按实际请求计量，工具适配器在真实执行前提交必要审计。运行管理器负责把这两条路径与最终交付结果关联。业务应用沿用原入口，未声明预算或审计扩展也能获得基础记录。

本版以 2026-12-22 的 `main`（`b7e486a`）为基线，沿用已合入的会话归属、上下文管理、按需发现、Skill 和分轨交付。服务脚本按 #30 的[服务入口与配置](../../docs/current/agent-service.md#服务入口与配置)接入。重启前检查、生产预检和运行时校验共用同一份预算解析规则。

#### 1.1 规格与既有约定的差异

[规格的七项实现决策](spec.md#implementation-decisions)继续覆盖原有 Q1–Q18。五项能力均由后端实现，宿主不展示用量，不增加管理页或调试 API。授权、存储和上下文处理沿用已合并实现。下面列出会改变实施方式的差异。

| 现状或冲突 | 本次处理 |
| --- | --- |
| [ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md) 与 [ADR 0022](../../docs/adr/0022-single-service-delivery-and-runtime-contract.md) 将后端独立挂载。研发测试宿主及前端源码均可缺席。 | 只在服务根加载配置与版本。模型、日志和审计无需前端。沿用带前缀的 HTTP API 与 fetch SSE，宿主可见范围保持不变，见 §2.1、§7。 |
| [ADR 0020](../../docs/adr/0020-intent-based-capability-discovery.md) 改为按需发现。历史压缩还会试算容量、丢弃摘要，并把用量并入回复。 | 区分本地检索与额外模型往返。只计实际发出的模型请求。筛选、试算和累计回复不计量，见 §5。 |
| [ADR 0015](../../docs/adr/0015-structured-run-results.md) 通过内置工具交付对象。终稿校验、下一轮推理和业务工具执行需要不同判断。 | 达到预算时允许校验已返回的终稿，禁止新推理和模型新提出的业务操作。保留必要交付步骤及成功条件，见 §5.3。 |
| [ADR 0016](../../docs/adr/0016-tool-result-visibility.md) 和 [ADR 0019](../../docs/adr/0019-user-owned-sessions.md) 分开处理权限、执行与展示。Agent 当前委托键与 MCP-05 实际读取的键不同。 | 审计预写后复核实时权限，按 MCP-05/06 统一传递委托和追踪字段。新模板只保留一套写法，见 §6。 |
| 两条 0005 历史已合并，现有恢复只扫描活动运行。 | 从当前迁移头为运行增加私有终态原因并追加三张表。恢复还要检查已提交终态但观测未收尾的运行，见 §4。 |

#### 1.2 核心接口取舍

| 方案 | 接缝与调用方式 | 接口深度、改动集中度和代价 |
| --- | --- | --- |
| ① 统一执行包装 | 所有路径调用 `model(send)` 或 `step(prepare, execute)` | 入口最少，预算与审计容易集中。需要改写 SDK 延迟读取的模型流、本地生成器和 MCP 会话内复核，包装函数返回时实际工作可能尚未结束。 |
| ② 有类型的事件和策略 | 每个适配器依次提交开始、用量、授权、回执、展示等事件 | 增加观测种类容易。每个调用方都要掌握事件顺序，必要审计仍需要可等待的执行许可。用事件驱动执行会分散错误处理。 |
| ③ 运行自动装配，按真实生命周期提供专用接口 | 运行管理器创建 `RunObservation`。模型、工具各自持有一次调用的对象，观测步骤只提交已筛选的事实。 | 默认业务路径无需改动。计量、去重、预算与审计状态转换集中在一个模块，SDK 流、授权和传输细节留在现有适配器。需要明确每处调用的终结责任。 |

**采用方案 ③。** 沿用方案 ① 的执行前许可，把它限定到工具即将执行的位置。若去掉这个模块，摘要、普通推理和各类工具都要分别处理缺报、取消、重复结算和失败分级。这些规则放在同一个模块，调用方只需识别自己能确定的事实。

#### 1.3 改动位置与依赖方向

下文 `F/` 代表 `backend/app/framework/`。表内的新增文件是实现落点，现有职责沿用[业务开发指南](../../docs/business-agent.md)。

| 位置 | 职责 |
| --- | --- |
| `backend/app/bootstrap.py`、`F/config/settings.py`、`F/config/environment.py`、`backend/.env.example`、`backend/scripts/listener.py` | 服务根三环境共用一份上限解析规则。脚本重启前、生产预检和启动时执行校验。启动时读取应用清单，装配日志、存储和运行管理器。 |
| `backend/app/extensions.py`、`F/extensions.py` | 导出 §2.1 的可选业务接口，复用任务 05 的调用作用域。 |
| `F/runtime/contracts.py`、`errors.py`、新增 `runtime/observation.py` | 契约只放不可变记录和协议。实现负责分配请求标识、进程内计量、预算裁决、审计转换和故障隔离。 |
| `F/runtime/runs.py`、`recovery.py`、新增 `runtime/observation_log.py` | 绑定一次运行，按实际终态收口，记录恢复事实。日志模块仅接受白名单字段。 |
| `F/agentscope/service.py`、`events.py`、`agent.py`、`model.py`、`prompt.py`、`capabilities.py`、`context/` | 绑定 SDK 任务，捕获真实模型流、提示词更新、能力发现、压缩和受控回读。 |
| `F/agentscope/tools.py`、`tool_access.py`、`results.py`、`direct.py`、`structured.py`、`skills/` | 保留可信工具分流、身份核验、筛选和回执。在最后可阻止执行的位置等待审计许可。 |
| `F/tools/audit.py`、`policy.py`、`catalog.py`、`runtime.py`、`mcp_transport.py` | 目录匹配只记录可信名称。复用 `Invocation`，通过注入的回调传递事实，按单次调用提取 MCP 请求号、标准错误分类和源端执行状态。 |
| `F/db/schema.py`、`store.py`、新增 `db/observation.py`、`permissions.py`、`sqlite.py`、`alembic/versions/` | 归属限定写入、应用级恢复与删除、表和序列权限检查。 |

保持 `fast/test_imports.py` 的分层限制。`runtime` 只依赖标准库和自身。跨层使用 `runtime.contracts` 与 `runtime.errors`。`agentscope` 负责把 SDK、工具和业务类型转换成契约值，不能直接导入观测实现或数据库。`tools` 对框架其他层只依赖 `config`，通过每次运行绑定的回调接入，不反向导入运行层。`db` 实现运行契约，禁止向执行层回调业务逻辑。业务代码只从 `app.extensions` 使用公开扩展。

### 2. 接口与调用责任

#### 2.1 业务与部署接口

后端挂载目录就是服务根，下文以仓内 `backend/` 为例。`APP_ENV` 由进程选择 `local`、`test` 或 `production`，只加载服务根下相应环境文件，同名进程变量优先。`AGENT_RUN_TOKEN_LIMIT` 加入 `CONFIG_KEYS` 和带中文说明、单位、非敏感标识的 `.env.example`。沿用测试配置隔离，不读取父目录配置，不把私有文件或预算值写进构建清单。以下接口都不增加用户请求字段。

| 接口 | 约定 |
| --- | --- |
| `AGENT_RUN_TOKEN_LIMIT` | 未设或空白表示不限额。非空必须为十进制正整数，能以有符号 64 位整数保存。非法值在启动时指出配置项并拒绝启动。与模型单次最大输出、任务 06 的窗口设置和超时分别解析。 |
| `RunHooks.token_limit: int \| None = None` | 同步 `BusinessApp.bind(run)` 按次声明，使用同样的正整数范围，拒绝布尔值。沿用 `validate_run_hooks` 在首次执行前校验，非法配置使该运行失败。只取已设置上限中的较小值，绑定后固定。 |
| `RunHooks.audit_fields: Callable[[ToolAuditView], AuditFields \| None] \| None = None` | 默认空。可信业务代码可根据本次运行上下文和调用描述显式选取获准字段。同步、无外部 I/O，不参与授权。 |
| `BusinessApp.mcp_result_meta_aliases` | 默认空的只读映射。沿用远程工具的 `(服务名, 工具原名)` 键，值为受信契约声明的单个顶层字段名，例如 `metadata`。仅在 MCP 成功结果使用别名时声明，见 §6.3。 |
| `current_tool_call() -> ToolCallRef` | 仅在当前本地或直连工具的有效调用作用域返回只读 `run_id`、`invocation_id`。线程和异步任务沿用任务 05 的可撤销绑定，离开作用域后读取报错。禁止把标识塞入模型可填的参数。 |

`AgentService.middlewares` 校验 `RunHooks` 后把 `audit_fields` 绑定到本次 `Attempt`。`agentscope/tool_access.py` 按 `invocation_id` 为每次调用构造只读 `ToolAuditView`，包含阶段、发起方、可信来源与工具名、授权分类及已知执行状态。分别在执行前和结束时调用钩子，阶段为 `prepare` 和 `finish`。预检拒绝只进入结束阶段。保持现有 `Run.call_*` 和工具函数签名。

业务可用 `bind` 闭包按调用号关联自己掌握的单号。对 MCP 等需要从回执选取业务单号的调用，仅在结果复核通过、业务代码原本就有权读取该结果时，允许 `finish` 钩子通过 `view.receipt` 临时读取同次调用的业务回执，其他情况为空。该值只在业务适配层可用，禁止对整个视图做序列化。观测层只接收显式选出的 `AuditFields`，不接收回执、原始入参、凭据或异常。并发调用不得用工具名或返回顺序配对。

`AuditFields` 只接受可选的 `action`、`object_type`、`object_id`、`policy_id`、`business_no`。仅允许非空、无控制字符的短标识，单项最多 255 字符。结束时只补空项，不能改写身份、授权、调用标识和已有值。类型错误、越界、冲突或回调抛错时丢弃本次可选补充并记录安全分类，必要审计仍须成功，不能重做业务操作。业务方负责确认这些标识允许留存。

**与服务脚本协作。** `settings` 提供一个无 I/O 的上限解析函数。`scripts.listener` 和 `_runtime_settings` 均传入按上述优先级加载的值，不在 PowerShell 或 Bash 重写规则。

- **启动与重启。** 从服务根使用 Windows [`.\service.ps1`](../../backend/service.ps1) 或 Linux [`bash service.sh`](../../backend/service.sh)。两端均支持 `local` 和 `test`。`run`、`start`、`restart` 通过 `scripts.listener` 解析监听参数，在常规分支输出前校验预算。成功时监听程序仍只输出主机、端口、健康地址三行。非法值只提示配置键，非零退出。`restart` 在停止旧进程前完成校验，失败时保留原进程及启动记录。
- **Linux 生产预检。** 业务源码和正式源码包均用 `bash service.sh check production`。`run production`、`start production`、`restart production` 先自动预检，再解析监听参数。预检与应用启动分别经 `check_production`、`lifespan` 调用 `_runtime_settings`，上限随 `_RuntimeSettings` 传给 `Runs`。预检不建表、不写审计、不发模型请求。Windows 不提供生产入口。
- **探测。** `scripts.listener --check-bind` 只检查端口，`--check-health` 只探测记录中的地址。两条分支均跳过预算解析，确保新配置有误时 `status` 仍可查询原后台实例。健康检查保持原有公开字段。

#### 2.2 框架内部接口

`UserRuns.dispatch` 在任务 05 的 `for_run` 之后，按可信归属和新 `run_id` 创建 `RunObservation`。随 `Active` 保管，经 `AcceptedRun.observation` 传给 `Attempt`。只传协议，不把对象序列化到消息、成功快照、权限清单或公开事件。

| 调用者使用的接口 | 必须遵守的顺序和错误语义 |
| --- | --- |
| `obs.configure(token_limit)` | 沿用 `AgentService.middlewares` 已有的 `attempt.tool_rules is None` 一次性绑定，在 `validate_run_hooks` 成功后执行。工具目录在入队前已创建。 |
| `obs.model(meta) -> ModelCall` | 每个真实请求独立持有对象。调用 `check_budget()`、`sent()`、`progress()`、`usage(input, output)`、`await close(outcome)` 的职责见 §5。额度阻断和未发送的试算不增加请求数。 |
| `obs.tool(ref) -> ToolAudit` | 使用既有调用号。执行路径等待 `await prepare(decision, fields)`，取得许可并完成最后复核后调用 `dispatched()`。所有路径以 `await finish(outcome, fields)` 结束，`outcome` 含实际判定、派发状态和结果，也能直接表达未经 `prepare` 的拒绝。最终状态不可倒退。 |
| `await obs.step(record)`、`await obs.end(committed_status)` | 提交内部步骤与资源，或按已提交状态结束观测。可选写入按 §4.1 限时回收。私有原因由终态事务保存，观测收尾不再判定。 |

预算和状态转换均为进程内计算，不增设远程调用。存储接缝由归属限定的 `RunStore` 提供，`save_observation(snapshot, step)`、`prepare_audit(record)`、`finish_audit(record)` 均为异步方法，内部复用现有连接和短事务。SQL 适配器用实际 SQLite 与 PostgreSQL 分别验证。MCP 复用现有传输接口和可控端点，模型及外部 HTTP／SDK 复用现有客户端测试替身。暂不为未来的 Langfuse 引入通用事件总线。

## 数据结构

### 3. 记录的身份、字段与状态

#### 3.1 标识和可见范围

| 标识 | 产生与用途 |
| --- | --- |
| 应用与 Agent | `app_name`、`app_version` 取 `PROJECT` 的名称和版本。服务根有 `application.json` 时用应用清单，`template_version` 按 `TEMPLATE_VERSION` 读清单基线，缺省用 `template.json`。没有应用清单时沿用模板默认名称和版本。`agent_id` 取 `service.agent_id`，同时是 `Owner.app_id` 和库内 `created_by` 的作用域。不得用展示名、宿主版本、目录名或 SDK 账号代替身份。 |
| 会话与运行 | 日志和跨端使用现有公开 `session_id`、`run_id`，对应 `session_no`、`run_no`。仅在库内用整数行标识关联。重试沿用原始运行关系，新建观测对象。 |
| 模型请求 | 每次实际调用独立生成 `model_call_id`，另有运行内递增序号。模型返回的响应 ID、SDK 回复 ID 和调试打印序号都不能充当去重键。 |
| 工具调用 | 复用 `Invocation.invocation_id`。按原有 SDK 调用绑定关联当前模型请求，业务预查允许没有父模型请求。SDK 的调用名、参数和复用的调用 ID 都不足以识别一次实际执行。 |
| 用户与授权 | 仅受限审计复制 `Owner.kind` 和已验证的 `Owner.user_id`。开发身份照实记录。授权依据使用受信判定类别、目标来源和显式允许的规则标识。不得复制 `Permit`、`scope_ref`、`delegation`、`session_ref` 或权限清单。 |

统一日志使用专用 JSON 输出器，每条一行。允许字段限于时间、级别、事件、可信的应用和 Agent 标识、会话与运行号、步骤或调用号、可信工具与服务标识、阶段、状态、耗时、错误分类。没有可信名称时省略。内部计量与业务扩展字段只进相应存储。禁止直接序列化请求、异常、SDK 事件、消息、工具对象或整份日志上下文。排查超时保留 `run_id`、`stage`、`elapsed_ms`。

在应用生命周期安装一次专用控制台处理器，关闭时移除，避免向 Uvicorn 重复传播。运行、工具与超时日志使用白名单，保留 MCP SDK 原始帧过滤。`tools/catalog.py` 与 `tools/policy.py` 在静态及 Nacos 目录匹配时只采用受信绑定中已核验的名称。未注册、名称非法或契约不匹配时只记安全分类和已核实的来源，禁止拼接端点返回的名称、清单和异常原文。无效 Skill 和服务名同样处理。启动与第三方日志可保留原格式。显式模型调试仍限本地开发身份，其原始输出不参与采集或验收。

前台、后台、systemd 与容器复用标准输出和错误输出。后台日志位置、轮转与跟随由部署环境或已有脚本管理，观测模块不另开日志文件，不依赖 `.runtime/`、PID 文件或控制台可用性。

#### 3.2 应用数据库

在现有 `t_run` 上增加可空的 `internal_reason`，仅允许 `budget_exceeded` 或 NULL。该列是私有终态原因的唯一存储位置。内部汇总按运行行号关联读取，避免两份原因不一致。它随运行删除，禁止写入会话事件、公开响应、成功快照或独立工具审计。

新增三张表，均在 `agent_app`，沿用 `row_id`、`audit()`、`json_type` 和应用账号。标识使用有长度限制的字符串，数量和毫秒用非负整数，累计值用大整数，时间使用 UTC。可缺失的用量、版本、耗时和请求号允许 SQL NULL，不能以 0 或占位字符串伪造已知值。

| 表与主查键 | 数据 | 约束与生命周期 |
| --- | --- | --- |
| `t_run_observation`，唯一 `run_id` | `session_id`、应用名与版本、模板基线、Agent 标识、开始和结束时间、`duration_ms`、有效 `token_limit`、`model_calls`、已知 `input_tokens`／`output_tokens`、`usage_state`、`revision`、`details_complete` | 每次运行至多一行，使用内部会话与运行行号。终态以 `t_run.status` 为准。按 `(session_id,id)` 批量删除。 |
| `log_run_step`，唯一 `(run_id,step_id)` | 内部 `session_id`、`kind`、`parent_step_id`、`seq`、`revision`、起止和耗时、`status`、安全错误分类、首次有效响应耗时、输入和输出 Token、`resources` | 模型步骤以模型调用号为键，业务工具步骤以调用号为键，其他步骤独立编号。按 `(run_id,seq)` 查询、`(session_id,id)` 删除。 |
| `log_tool_audit`，唯一 `(created_by,invocation_id)` | `run_no`、应用和 Agent、`owner_kind`、`owner_id`、发起方、可信工具与来源、服务和版本、已校验的 Skill 名／发布版／脚本相对标识、授权判定与依据、派发和执行状态、`reason`、耗时、MCP 的 `request_id` 和 `upstream_state`、允许的业务标识 | 按 `(created_by,run_no,id)` 核对。不依赖会话或运行行，不级联删除。没有公开查询投影。 |

`resources` 只保存 §5.4 的标识和版本。审计列以 §2.1 为限。受限表由后端应用账号写入。排查人员仅在部署方授予相应数据库读取权限后查看对应范围。业务管理员、会话所有者、模型和宿主均不因其身份自动取得查询权限。模板不新增审计查询角色、跨用户接口、自动过期或独立管理页面。

#### 3.3 状态与一致性

- **计量完整性。** `none` 表示没有实际请求，`unknown` 表示有请求但无任何已知值，`partial` 表示仅部分字段或请求已知，`complete` 表示每次请求的两项均已知。各列独立累计，从未上报的列保持空。显式报告的 0 计为已知。明细是否落库完整另用 `details_complete` 表达，不能借明细写失败重新放开预算。
- **并发与去重。** 运行对象在事件循环中同步更新每个请求的最新快照及绝对汇总，随后才提交可选写入。每份快照带递增修订号。明细按步骤键幂等更新，同一步骤拒绝较旧修订和已结束后的覆盖。汇总只接收更高修订的绝对值，不能在 SQL 中对重送请求重复加数。并行写入时旧汇总可跳过，旧请求自己的明细仍需保存。
- **审计分维度记录。** `authorization` 取 `not_checked / allowed / denied / unavailable`。`dispatch` 取 `not_sent / uncertain / dispatched`。`outcome` 取 `pending / not_executed / success / failed / unknown`。另记安全的 `reason`，如 `invalid_arguments`、`timeout`、`cancelled`。调用超时与业务结果未知同时成立。展示状态沿用原 `output_status`，不能改写执行结果。

### 4. 事务、清理与迁移

#### 4.1 写入顺序和隔离

1. `Store.for_owner` 绑定 `_OwnerStore`。运行观测和新建审计复用 `_write`，按 `_locked_run` 的顺序先锁会话、再锁运行，校验应用、用户、会话、运行和墓碑。PostgreSQL 的可选观测写入用有依赖的锁定 CTE 在同一条语句中完成检查、汇总与步骤更新，减少远端往返。SQLite 和必要审计仍调用 `_locked_run`，SQLite 沿用 `BEGIN IMMEDIATE`。支持对已提交终态的本次运行补写观测，不能借此重新开启运行。写事务内不得等待授权、外部执行、业务回调或模型流。审计收尾见 §4.2。
2. 观测快照与步骤用独立短事务写入。模型发送、用量变化、流关闭、`obs.step` 和 `obs.end` 共用同一限时策略。记录先在内存更新。运行中由 `RunObservation` 管理有界的在途写入，模型读流与必要交付不等待可选数据库操作。每笔从调度起限时 1 秒，覆盖获取连接、等锁和写入。容量已满直接标记缺口，禁止无限排队或重试。
   - 写入失败或超时，回滚并释放连接，回收任务，保留内存计量，下次快照带最新绝对值和 `details_complete=false`。仅隔离观测自身的故障，外部取消、停止、撤权和必要保存失败继续传播。
   - 实际终态确认后，`obs.end` 先回收在途写入，再用更高修订号提交含缺口标记的最终汇总。两步共用最多 1 秒，不延长单笔期限。超时则取消并回收，不能逐笔重新计时。进程关闭时同样释放任务和事务。限时为内部默认值，测试可缩短。必要审计、正文、终稿和运行终态沿用各自的提交规则。
3. 执行前单独提交 `pending + uncertain` 审计记录，提交明确成功且最后复核通过才交给执行器。提交失败或确认丢失一律不执行，不能把发现同号旧记录当作新的执行许可。复核失败时以同一调用号改记未发出。验证期已拒绝的操作直接插入未执行终态。若库完全不可写，仍阻止执行并输出脱敏故障日志，不能声称已有持久记录。
4. 执行结果通过同号条件更新落库。只允许从待核实到终态，同一终态重复通知无副作用。结果写入失败时不清除先前记录，查询时将遗留的 `pending + uncertain` 视为待核实。执行前提交与外部操作之间存在失联窗口，不能仅凭预写证明已经发出或未发出。不得为补审计重新执行。已收到明确回执的调用不因审计更新失败向 SDK 发出可重试错误，交付仍按原有授权和结果规则决定。
5. `RunStore.finish` 增加可选关键字 `internal_reason`。存储在同一事务内先处理已提交终态、停止竞争和交付校验，再写入实际状态、错误和私有原因。只有因预算阻断而最终提交 `failed` 时写 `budget_exceeded`，其余一律为空。重复提交直接返回库内状态，不能改写原因或追加事件。`run.ended` 的存储载荷保持原状。

#### 4.2 恢复与删除

- `Recovery.restore` 仍先清理墓碑，再中断本应用遗留的活动运行。另按应用查找未收尾汇总或在途步骤。终态已提交时只补观测收尾，保留 `t_run.status` 和 `t_run.internal_reason`，不重提终态、不发布事件。未结束的模型步骤标记中断，保留已知用量，未知耗时留空，缺失明细标为不完整。即使整行汇总缺失，仍可按运行查到私有原因。禁止根据 Token 阈值、公开提示或当次异常反推原因，禁止补造零用量。
- `Store.purge` 沿用墓碑、分批删除及 SDK 工作区清理。按内部会话行号先删步骤、汇总、上下文片段及事件，再删运行和会话。已删除会话拒绝迟到观测。排除独立审计，只允许同应用、同归属、同运行号与调用号的已有在途审计条件更新。无法核实的记录保持待核实，禁止重新插入、推定成功或补发操作。
- 用户查询、列表、SSE、历史补读、成功快照和权限复用均不读取新增表。应用内部排查以公开运行号定位 `t_run.run_no`，再按内部行号核对汇总和步骤。删除后按应用及审计表的 `run_no` 独立核查。

#### 4.3 迁移与回退

1. **当前基线。** `0006_context_fragments` 已合并 `0005_session_access` 和 `0005_context_fragments` 两条历史。新增 `0007_run_observation`，唯一父修订为 `0006_context_fragments`。同一修订新增 `t_run.internal_reason` 和三张表，已有运行的原因保持 NULL。不重写历史，不再建合并修订，不对旧运行回填用量。
2. **PostgreSQL。** 在 `agent_app` 从四张扩到七张表，同步元数据、约束、索引和单头检查。`permissions.py` 对汇总和步骤检查 CRUD，对审计检查 SELECT、INSERT、UPDATE，三张表的序列都加入权限检查。保留启动迁移锁、SDK 与业务迁移顺序。覆盖新库、单独停在任一 0005 的库和已有 0006 的库，最终都只有新头。
3. **SQLite。** 现行 `FORMAT_VERSION` 为 5，本次升为 6，同步校验运行私有列和三张新表。沿用 [ADR 0009](../../docs/adr/0009-agent-storage-selection.md) 的旧文件保护，格式 5 的文件原样拒绝，提示备份后另行初始化，禁止静默覆盖。重启验收使用同一格式 6 工作区。
4. **部署。** 若实施前编号已占用，在实际新头之后重新编号并同步测试。按 ADR 0022 在生产使用 PostgreSQL，生产预检和实际启动均强制校验。停旧写者、备份后，由实际启动执行迁移、权限检查及恢复，验证已就绪后再接流量。回退须匹配备份、镜像或源码包及配置，保留升级后审计供核查。无新增常驻服务、依赖或独立部署进程，新增成本是短事务与长期审计存储。

## 关键流程

### 5. 运行、模型与用量预算

#### 5.1 一次运行的生命周期

1. 在 `bootstrap.create_app` 的生命周期内构造不含密钥的应用描述和部署上限，传给 `Runs`。一次受理确认后，从 `UserRuns.dispatch` 绑定时开始用单调时钟计时，作用域覆盖 SDK 排队、推理、工具、必要回调及运行终态提交。重试只沿用原有业务和对话起点，不能继承计数器、权限或上次预算。
2. `AgentService.execute` 将契约放入 `Attempt`，由已有的总线绑定交给 SDK 任务。保持任务 06 的 Skill 副本、工具发现与任务 05 的身份核验、`bind_remote_access`，在第一次可执行的业务中间件之前完成 §2 的绑定。每次尝试只构建一次业务钩子。未装配必要审计适配器的路径不得默许业务操作。
3. `Attempt` 只持有本运行的活动请求、工具和资源信息。计时使用单调时钟差值，UTC 仅供查询。整次运行耗时不能用并行步骤累加。工具从实际调用尝试开始到收到执行结果或明确中止，脚本包含其执行等待。模型首次响应和总耗时各从请求发起计，压缩耗时包含选批和生成，嵌套的摘要请求仍只计量一次。
4. `UserRuns.finish` 只在 `BudgetExceeded` 确认导致失败时向 `commit_with_retry` 传入私有原因，存储按 §4.1 裁决。返回后先在 `Active` 记下已确认的真实终态，再等待 `obs.end(committed_status)`。停止或保存失败可能改变预期结果，只有实际成功才推进追问起点。`Runs.close` 只对尚未确认终态的取消任务沿用原中断兜底，确认后取消只回收观测。不得因观测失败重新提交终态或发布第二个 `run.ended`。
5. 受理确认丢失时 `Recovery.admit` 可能未经过 `dispatch`，不得要求一定存在观测对象。`UnconfirmedOutput` 沿用原有待恢复处理，不主动改写状态。若终态已经落库而 `obs.end` 尚未执行，启动时按 §4.2 收口。

#### 5.2 模型适配器只在真实请求上计量

| 位置 | 必须执行的动作 |
| --- | --- |
| `agentscope/model.py` 的 `EnvironmentModel._call_api` | `measure_only` 直接返回试算结果。沿用窗口检查、`retention.before_send` 和权限复核。只有真实请求才构造调用对象，发送前再检查活动性和预算。此处也覆盖绕过普通中间件的摘要。 |
| `start_request` 与 `active_request` | 在请求作用域关联调用对象，交给 HTTP 传输时执行一次 `sent()` 并启动计时，连接失败也有步骤。`ModelBudget` 继续管理网络超时，沿用 `max_retries=0`。在传输之前失败或被阻止不计请求。 |
| `_parse_stream_response`、`completed_chunks` | 解析器构造时捕获同一对象。先读原始块的用量，再判断 `choices`。沿用 `has_text_delta` 和合法工具增量触发首次 `progress()`。心跳、空帧和仅用量帧不计首次有效响应。 |
| 流结束、异常、取消 | 首次出现 `finish_reason` 后仍读取末尾用量帧。在响应上下文退出时结算，建流失败由请求方结算。SDK 返回异步迭代器时不能提前结束。作用域退出要关闭尚未消费完的流，已结算对象重复关闭无副作用。 |

**只读取模型端实际报告的字段。** 当前锁定的 AgentScope 2.0.12 对流式请求已启用 `include_usage`。OpenAI 适配器可能补零，`MODEL_CALL_END` 也可能填零。使用原始块中实际存在的 `prompt_tokens` 和 `completion_tokens`，逐字段识别显式非负整数，缺失、空值或无效值均不能伪造零。仅有总数时不反推两列，缓存和推理明细不重复加到总量。

用量快照按字段取最新已知值，后续缺失不抹掉已知值。以新旧值之差更新运行汇总，先在内存记账再交回控制权。`sent()` 登记一次在途快照，此后仅在用量变化和流关闭时提交明细。写入与回收均按 §4.1 执行，网络计时不包含观测写库。首笔记录提交前退出，不能从缺行断言请求未发出。首个有效响应前失败时，首响应耗时为空，保留已观测的总耗时和失败阶段。

**压缩计时。** `context/window.py` 的 `compress` 可能只裁减可选候选和旧阅读页就返回，此时不产生历史压缩记录。实际进入摘要选批才开始压缩计时，覆盖 `history.summarize` 的多批处理、放弃、异常及结束。每次真实摘要请求用 `parent_step_id` 指向这次压缩，压缩步骤本身不加 Token。`summary_calls.get() is not None` 只标识用途，不能替代实际发送判断。

**例子。** 一次主推理报告输入 800、输出 100，压缩请求报告输入 300、输出 50，最后一次推理只报告输入 200。即使回复又附带前两次的累计值，汇总依然是三次请求、已知输入 1,300、已知输出 150、预算已计 1,450，完整性为 `partial`。相同末帧重读和 SSE 补读都不能改变它。

#### 5.3 预算阻断与正常交付

- **逐次检查。** 在 `RunToolBinding.on_model_call` 和实际模型发送前读取同一运行的最新总量。压缩、纠错和能力发现后的下一轮也检查。同一次整理中的多个摘要逐次裁决，已达标就不发下一个摘要或主请求。预算异常保留在 `Attempt.failure`，不能被无效摘要的降级分支吞掉。`append_usage`、窗口试算和候选裁减不扣预算。
- **等待流结束。** `TOOL_CALL_START` 可能早于用量末帧。先关联标识，不据此授权执行。流收齐后，预算用尽且本批要求业务操作时，逐个将本批尚未执行的业务工具和脚本记录为未发出。不能因第一项被阻止而漏掉同批其他调用。在执行前许可处再次检查，防止 SDK 的不同分派路径漏过。前面已发出的请求不撤销、不自动重做。
- **内部工具。** 模型只要求继续发现、回读或阅读资料且还需下一轮推理才能交付时，按无法完成处理，不进入新一轮，也不补造业务工具审计。单纯命中候选不构成业务调用。混合批次中每个实际提出的业务操作仍需各自结算，不能借内置工具绕开预算。
- **继续交付。** 达标本身不设置失败。没有模型新提出的业务操作时，普通回答走既有保存和回调。可信内置终稿工具仍按 `StructuredRun` 的实例、调用身份和 Schema 校验，同名业务工具不能豁免。终稿合法时允许 `verified_structured`、`reply.saved`、必要归档和最终提交。`after_result` 等既有交付回调发起的必要操作按可信业务来源判断，仍须逐次授权和审计。不得把模型未完成的调用改挂到业务回调，也不允许继续模型推理。
- **确定失败原因。** 确实还需下一次模型请求、纠正格式或执行业务操作才会被预算阻断。通过内部 `BudgetExceeded` 和 `Attempt.failure` 传回运行层，避免被 SDK 当成可重试的工具错误。在 SDK 没有再次发起请求就结束时，任务 04 的“缺少必要终稿且仍需补全”也要判断预算。流截断、权限失效、超时、停止、保存失败和业务归档失败继续走原有处理，不因碰巧达到阈值改写原因。
- **对外投影。** 预算失败沿用 `failed` 和通用 `agent_error`，文本为“本次任务已达到执行限制，请缩小问题范围后重试。”私有原因只写入 §3.2 的运行列。`t_run.error_code` 和内部事件保留原错误分类。`public_run` 仅放行 `access_revoked` 和 `access_unavailable` 两类访问错误码，实时与补读 `run.ended` 仅投影状态和错误提示等既有字段。预算失败不公开错误码、用量或内部原因。沿用正文封存、失败不交付对象和原成功起点。

#### 5.4 资源使用记录

- 模型请求记录请求模型名、用途和能核实的服务端版本，别名不能当作部署版本。业务推理沿用 [ADR 0012](../../docs/adr/0012-system-prompt-ownership.md) 的提示词来源，并按 [ADR 0020](../../docs/adr/0020-intent-based-capability-discovery.md) 关联最终提供的能力范围。静态来源随模板或应用版本，独立版本无法核实时留空。压缩请求单独标明摘要模板来源。
- 在 `Attempt.update_prompt` 的业务要求生效时增加运行内更新序号，初始为 0。以每次真正发送时使用的版本为准，试算、重复组装提示词和只变更业务数据不能伪造新提示词版本。按请求保存来源与序号，不保存内容。
- `Capabilities.discover` 的 `list`、`find` 只记录内部操作类别、状态和耗时。检索词、候选清单和权限范围不进入日志或审计。仅在本次 `RunToolkit` 已核准且请求实际提供的范围内识别调用，保持 `sent_tools` 与既有实例校验。发现返回后产生的模型往返按 §5.2 逐次计量。
- `skills/catalog.py` 将启用清单的可选 `release` 随 `Package` 固定。`SkillReader.view` 读取成功就记主说明使用，即使下轮未发送也保留。保留本次页键 `(reply_id, call_id)` 到 Skill 的对应关系，根据最终消息中存留的页，在 `start_request` 确认发送时再关联该次请求。`sent_selected` 是发送前更新的累计集合，不能直接作为单次请求证据。
- `SkillReader.read` 和业务 `Run.read_skill_asset` 成功后记录各自来源及已校验的包内相对标识。业务读取不伪造模型已选用，也不改变后续权限。脚本另记独立审计。不得保存内容、宿主路径或临时目录。版本以本次副本为准。
- 本地工具记录实际注册名、应用版本和业务可提供的声明版本。在 `BusinessApp` 增加默认空的只读映射 `local_tool_versions: Mapping[Callable, str]`，按可信函数对象匹配，未声明留空，不能据此自动注册或授权。远程工具按最终复核的静态或 Nacos 绑定、服务名、工具原名及实际可得版本记录。未执行的候选只保留尝试状态，不记为已使用。

### 6. 工具调用与跨服务关联

#### 6.1 谁负责一次调用

`tools/audit.py` 的 `Invocation` 继续拥有调用号、发起方、来源和耗时起点。原同步 `audit()` 不能承担提交确认。将创建与绑定集中在本次 `RunTools` 的工厂中，`agentscope/tool_access.py` 注入 §2.2 的准备和结束回调。把需等待的写入移到异步调用点，禁止用无人等待的后台任务代替必要提交。

| 路径 | 绑定、许可与结束位置 |
| --- | --- |
| 模型工具 | `Attempt._receive` 和 `RunToolkit` 按已绑定实例、请求实际提供的能力及 SDK ID 分流，`RunTools.model_event` 给业务尝试分配调用号。沿用事件去重，不跨推理轮次复用绑定。实际执行器优先结算，`TOOL_RESULT_END` 和 `finish_model_calls` 只补无人接手的调用。 |
| 预检失败 | `TemplateAgent._handle_error_tool_call`、`RunToolkit.check_tool_available` 与 `call_tool` 共用已有绑定。SDK 在 acting 前拒绝也留痕。找不到可信工具时只记未知来源，不能把客户端输入冒充注册名称。 |
| 本地工具 | `agentscope/results.py` 的 `call_local` 在可能拒绝的检查前绑定尝试。`execute_local` 保持现有的先校验和 `authorize_function`、后派发顺序，在中间加入预写和复核。生成器按实际迭代结束，覆盖 `checked_stream` 中途失败或关闭。 |
| HTTP／SDK 直连 | `agentscope/direct.py` 的 `execute` 在调用函数或交给线程前，以最终许可建立作用域。同步函数进入线程后再次检查作用域。保留受限 HTTP 客户端的发送前复核。先固定实际执行结果，再做结果复核与 `public_result` 转换。 |
| 静态与 Nacos MCP | `RunTools._call` 沿用来源、参数和动态策略检查。`MCPTransport.call` 在实际会话内核对契约后，`before_send` 完成授权、审计和复核，返回这一笔调用的元数据。一次许可只调用一次 `session.call_tool`。 |
| Skill 脚本 | `RunSkillScript.invoke` 在校验后固定包名、版本及脚本相对标识。`allow_scripts` 不能代替 `authorize`。预写并复核后才创建进程。`skills/process.py` 中的引导进程等待标准输入，进程创建不等于业务执行。沿用进程树托管，在放行输入前再核对活动性和授权。 |

#### 6.2 授权、派发和回执

1. 绑定后先区分参数错误、应用工具范围、用户授权与核验异常。把已核实的判定类别写入审计，例如开发身份、本地策略、获准公共范围、受限许可或已启用脚本。明确拒绝和核验依赖异常分开，不能因缺少许可而虚构规则号。
2. 在最后可阻止执行的位置等待 `prepare` 提交，未确认不得派发。提交后按同一可信来源、发起方和规范化参数调用 `BoundAccess.recheck(sending=...)`，再次核对活动性与工具绑定。许可失效或无法核验时按原流程收尾。预算只阻断模型新提出的操作，业务交付回调按 §5.3 处理。
   - 直连与 MCP 必须取得与本次调用匹配的最终许可。受限许可还须重新检查 `delegation` 非空，缺失则拒绝，公共调用不携带委托。作用范围未变不能证明旧委托仍有效。
   - `authorize_function` 的首次检查不再预先绑定直连凭证。预写期间委托从 A 轮换到 B 时，异步 SDK、同步线程和待构造的 HTTP 请求都用最终许可 B 建立 `tool_identity`。HTTP 请求构造后若再轮换，发送钩子拒绝发送，不改写请求。MCP 只把最终委托交给本次 `before_send`。
3. 真正进入受信函数、交给 MCP 传输或向脚本引导进程放行输入时才标记派发。记录的是模板已交出操作，不能证明业务已提交。脚本在启动或输入交接期间取消时，等待受保护的创建任务并回收进程树。不能确认是否已放行时保留待核实。明确回执先固定执行事实，再复核使用结果的权限，按 §2.1 补充字段并结束审计。复核失败仍要结算，业务钩子拿不到回执。展示失败不能覆盖实际结果。
4. 业务主动调用也要在 `finally` 中结算，不能仅靠模型活动列表处理取消。`AgentService.execute` 收尾先停止未结束脚本并回收资源，再等待剩余调用结算，最后释放绑定。拒绝、未发出、失联、晚到线程和重复 SDK 通知按 §3.3、§4.1 处理。迟到结果不能重新派发、覆盖已确认终态或发布内容。
5. `discover_capabilities`、内部终稿、Skill 阅读、受控回读、历史压缩仅产生运行步骤，保留既有私有事件屏蔽。`Run.authorize_data` 只证明数据访问许可，不代表发生了一次外部操作。绕过模板的实际访问仍由业务自行审计。脚本始终按业务操作处理。

#### 6.3 MCP 单次调用契约

本次核对 MCP 模板 `main`（`c79ff6f`）。父仓固定的 `67588fd` 早于 MCP-05/06，不能据此判断已部署服务具备相应能力。以下契约在 Agent 仓内即可实施，不依赖相邻仓库。04 用可控端点验证，08 再按实际部署版本做 J01。

| 单次调用 | 约定 |
| --- | --- |
| Agent → MCP 追踪 | 每次实际 `tools/call` 通过 `meta` 写入 `params._meta` 两个平级键 `app/run_id`、`app/invocation_id`。由框架生成，满足 `[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`。同一运行多次调用共用运行号，每次新建调用号。握手、发现及 `tools/list` 不附带这些键。 |
| Agent → MCP 委托 | 受保护调用只使用 `app/delegation`，值来自最终有效的 `Permit.delegation`。缺失则本地拒绝，`Permit.public` 为真时省略。替换 Agent 原有 `agent-service/delegation`，不双写、不回退。沿用业务授权策略提供的委托与 MCP-05 验证器，不引入签发服务。接入凭据和追踪字段都不代替用户委托。 |
| MCP → Agent 成功 | 默认读取同次返回的 `structuredContent.result_meta.request_id`（客户端 `structured_content`）。已声明别名时只取 `structuredContent[别名].request_id`。不改业务结果结构或扩大可见范围。 |
| MCP → Agent 失败 | `isError` 时从同次响应 `_meta["app/tool_error"]`（客户端 `is_error`、`meta`）分别提取 `request_id`、`code` 和 `execution_state`，先于异常转换和结果筛选。缺失或非法字段各自留空，不采集消息、异常或 `business_code`。 |
| HTTP／SDK 直连 | 业务代码通过 `current_tool_call()` 获取本次标识，自行决定下游载体。模板不自动改变第三方请求或幂等键。 |

**成功结果的元数据。** 启动时校验并固定 §2.1 的别名映射。键为两个非空字符串，值为无控制字符的非空字段名，按单个键读取。只按最终核准的服务和工具原名选择一次，静态与 Nacos、业务预查与模型调用一致。别名声明不要求开启模型结果展示，也不对工具授权。若约定字段缺失、结构不符或请求号非法，留空。禁止遍历正文寻找同名字段，禁止拿 HTTP `X-Request-ID`、协议序号或其他调用的标识补值。

**失败原因。** 只将以下 MCP 标准 `code` 映射到现有 `reason`，映射值为 `mcp_` 加对应小写码，例如 `mcp_access_denied`。未知码不透传，仍可记录有效请求号、失败回执及源端状态。没有响应的本地超时沿用 `timeout`。

- 授权与操作校验包括 `UNAUTHENTICATED`、`ACCESS_DENIED`、`INVALID_ARGUMENT`、`CONFIRMATION_REQUIRED`、`CONFIRMATION_INVALID`、`OPERATION_CONFLICT`。
- 限制与依赖包括 `LIMIT_EXCEEDED`、`CONCURRENCY_EXCEEDED`、`DEPENDENCY_TIMEOUT`、`DEPENDENCY_UNAVAILABLE`、`DEPENDENCY_REJECTED`、`DEPENDENCY_INVALID_RESPONSE`。
- 结果及其他错误包括 `OUTPUT_TOO_LARGE`、`BUSINESS_ERROR`、`INTERNAL_ERROR`。

**三种事实分开记录。** MCP-06 为一次工具调用生成独立的 `request_id`，当前为 UUID 十六进制串。仅接受合法、有界的标识，复用上表的标识字符范围。HTTP 请求号可能复用。Agent 的 `dispatch` 描述有没有把请求交给 MCP。MCP 对源系统执行的证据单列为 `upstream_state`，仅接受 `not_sent / rejected / completed / unknown`。错误码不决定执行状态，也不能改写 Agent 本地授权判定。MCP 拒绝委托时，Agent 已派发、工具回执失败、源系统未发出。若操作已完成但结果转换失败，保留 `completed` 和交付失败两个事实。没有回执时结果未知，不自动重放。

**传输与复用。** 使用底层 `client.session.call_tool(..., meta=...)`，收到返回时先提取回执，再退出会话、复核权限并处理模型和公开结果。不得因预写、复核或结果记录错误将端点标为离线。仍按原规则释放 `_in_use`，审计成功不代表结果获准继续使用。并发调用分配独立租约，串行允许复用客户端。追踪和委托不能写入共享头、Cookie、缓存键或模型参数，不要求连接保活。

**范围。** 追踪不替代确认或幂等。任务 08 不构造 `app/operation_id` 或 `app/confirmation`，不因缺少确认而自动重试。04 实施时同步现行[业务接入说明](../../docs/business-agent.md)及元数据断言。真实联调用具备相应授权的公开工具和受保护只读工具验证，业务写入失联用受控计数工具复现。

## 测试设计

### 7. 从既有入口验证行为

按[规格的验收清单](spec.md#验收清单)逐项记录结果，沿用测试应用、`with_model`、`model_stream`、`wait_run` 和 `replay`。从现有 HTTP API、SSE 发起操作，保留真实 SDK 循环与持久化，用可控模型和工具端点记录实际收发。用不同标记区分公开信息、私有内容和凭据。用户侧只查既有投影，测试进程另读脱敏日志和有权访问的数据库记录，不加调试接口。

- **部署与公开入口。** 先在仅有后端的挂载目录验证，使用实际 `AGENT_API_PREFIX` 和带身份的既有路由。再按[宿主接入约定](../../docs/current/web-chat.md)对照普通请求与 fetch SSE，覆盖 Cookie、Bearer、`X-Chat-Viewer`、断线重新取凭据及切换用户。健康检查、应用信息、公开错误和历史均不新增观测投影。无需改动 `frontend-module/` 或添加页面。
- **请求对账。** 测试支持中的 `find_first` 会插入发现请求，内层模拟回复函数未必收到该次请求。用最外层传输记录完整发出次数，按需给流补充独立用量帧。直接回答、仅列目录、查找后调用、必用工具和候选淘汰分别核对。用受控延迟核对阶段，避免依赖精确毫秒。
- **跨端。** Agent 拒绝时允许握手和目录检查，只断言零次 `tools/call`。MCP 收到后拒绝则核对请求号、错误分类和源端状态。J01 只承接平台 JOINT-01.4 中任务 08 的调用关联、权限拒绝、超时和脱敏。关闭整项还需两种身份、空集、部分数据、权限变化及错误输入的源端、MCP、模型与公开详情对照。缺少获准服务时 J01 保持未勾选。

下表的故事、决策编号分别对应规格的 User Stories 和 Implementation Decisions。各工单逐项记录执行方法和结果，由标有“本单汇总”的工单负责人汇总跨路径证据。功能验收回填规格，I01–I06 回填本设计 §8。未执行或失败的项保持未勾选并写明原因。

| 验收 | 故事 | 决策 | 设计落点 | 重点核对 |
| --- | --- | --- | --- | --- |
| A01 | 1、2、3、5 | 1 | §1.3、§3.1、§5.1 | 默认接入，解析 JSON，按运行拆分两次同名调用与失败阶段 |
| A02 | 4 | 1 | §5.1、§5.2、§6.1 | 按受控延迟核对五项耗时，排除心跳、空帧和事后展示延迟 |
| A03 | 14、29、30 | 1、3 | §3.1、§5.3 | 公开详情、历史、实时与补读无内部字段，未注册工具名不进入日志 |
| A04 | 6 | 1、4 | §4.1、§5.1、§5.2 | 日志失败、明细抛错和持续阻塞时仍能交付，必要交付失败则不能成功 |
| B01 | 7、8 | 2 | §5.2、§5.3 | 发现往返、压缩、弃用摘要、工具前后推理与纠错的实收请求逐次对账 |
| B02 | 9 | 2、3 | §3.3、§5.2 | 显式零、尾帧、字段或整次缺报、全部缺报与四种完整性 |
| B03 | 10、11、15 | 3 | §2.1、§5.1 | 上限组合、外部提额拒绝、重试隔离、双端重启保护与生产预检 |
| B04 | 12 | 3 | §5.3 | 上限 10,000，已有 9,800，末次加 200 或 500，核对两种合法交付和已授权的归档回调 |
| B05 | 13、14、15 | 3、4 | §5.3、§6.2 | 仅摘要、缺终稿、需纠错、待工具或脚本，核对零新增请求、失败提示及追问起点 |
| C01 | 17 | 4 | §6.1、§6.2 | 遍历各来源和发起方，核对预查、脚本和仅记步骤的发现、阅读及回读 |
| C02 | 16、30 | 1、4 | §3.1、§6.2 | 区分应用清单名、Agent 标识与两位用户，检查并发冒用、授权依据与敏感标记 |
| C03 | 19 | 4 | §2.1、§6.2 | 同名并发回执错序也按调用号补充，省略、参数冒用与回调异常不改写可信字段 |
| C04 | 18 | 4、6 | §3.3、§6.2、§6.3 | 最终委托轮换与撤回，区分授权、派发、下游错误码、执行状态和展示 |
| C05 | 20、21 | 4 | §4.1、§6.2 | 工具和脚本分别注入预写与结果写入故障，实际执行次数分别为零和一 |
| C06 | 21 | 4、6 | §4.1、§6.3 | 写入后失联，保留核查线索，补读、查询与恢复均不重放 |
| D01 | 25、26 | 5 | §3.1、§5.4 | 两次真实请求间更新要求，核对应用、基线、模型用途和提示词序号 |
| D02 | 25、27、28 | 5 | §5.4、§6.1 | 区分索引、候选、已读未发、模型及业务取资料和脚本，查本地及远程工具来源和版本 |
| D03 | 23、24 | 6 | §2.1、§6.3 | 可控端点核对追踪、委托隔离、默认字段及声明别名、错误回执请求号和直连载体 |
| E01 | 5、22、31、32 | 7 | §4、§5.1、§5.3 | SQLite 同一工作区强退、恢复私有原因、删除、再次重启，独立审计仍可核对 |
| E02 | 5、22、31、32 | 7 | §4、§5.1、§5.3 | PostgreSQL 在获准测试库独立执行同组验证，单独留证 |
| J01 | 23 | 6 | §6.3、§7 | 在实际部署版本核对 JOINT-01.4 的任务 08 部分，D03 单独留证 |

### 8. 内部约束与实施顺序

以下检查均未执行。测试文件相对 `backend/tests/framework/`。脚本专项在服务根执行，见[验证与启停](../../backend/AGENTS.md#验证与启停)及 [Linux 生产运行与发布](../../backend/AGENTS.md#linux-生产运行与发布)。按[工单目录](issues/)分工，规格和工单保留各自的逐项验收记录。

- [ ] **I01 依赖与接入。** 扩展 `fast/test_imports.py`、`fast/test_environment.py`、`test_api_prefix.py` 和旧应用接入用例，验证挂载后无父目录依赖、配置隔离、合法及非法上限、缺省兼容、不可变扩展和公开边界。扩展 [test_service.py](../../backend/tests/framework/test_service.py) 的重启保护及健康探测用例。分别在 Windows 和 Linux 验证非法预算重启失败后，`status` 仍指向原 PID，启动记录及健康状态不变，错误不含输入值。用 [test_preflight.py](../../backend/tests/framework/test_preflight.py) 核对生产预检与启动同判，预检不发业务请求。
- [ ] **I02 计量与生命周期。** 新增 `fast/test_observation.py` 验证快照重复、乱序提交、重复结束、并发隔离和明细失败后的预算。扩展 `test_runs.py`、`test_timeouts.py`，覆盖建流失败、末帧迟到、取消、撤权及停止与终态提交竞争。注入持续慢写，核对超时回收、缺口标记及取消传播。在已确认终态后关闭服务，确认不再调用终态提交且仅有一条结束事件。
- [ ] **I03 上下文与交付。** 扩展 `test_capability_discovery.py`、`test_complete_budget.py`、`test_context_window.py`、`test_structured_results.py`、`test_local_skills.py`、`test_context_readback.py`。覆盖发现往返、裁减无摘要、摘要嵌套与弃用、届满后停止、同批工具被阻止、冒用终稿名、两种资料读取、校验后归档失败。
- [ ] **I04 审计与派发。** 扩展 `test_tool_access.py`、`test_local_tools.py`、`test_direct.py`、`test_tool_results.py`、`test_skill_scripts.py`。覆盖同步线程和异步 SDK 在预写期间委托轮换或撤回、已构造 HTTP 请求发送前轮换、确认丢失、业务主动调用取消、生成器关闭、线程迟到、引导进程已建但输入未放行。核对每个调用号最多派发一次，作用域已回收。
- [ ] **I05 跨端隔离。** 扩展 `test_catalog.py`、`test_mcp_transport.py`、`test_mcp_acceptance.py`。替换旧委托键和要求输出 `tool=extra` 的断言。验证未注册工具名脱敏、并发错序、串行复用、委托隔离、默认及别名请求号、业务同名字段、非法或缺失字段、未知码、同状态不同码及同码不同状态。取消与超时不污染其他请求，不切换端点或重放。
- [ ] **I06 数据库。** 扩展 `test_sqlite_storage.py`、`test_run_context_migration.py`、`test_store_migrations.py`、`test_store_postgres.py`、`test_store_purge.py` 和 `../check_restart.py`。验证两条旧历史、七张应用表及运行私有列、权限及删除与迟到写入竞争。强退覆盖模型已发首帧未到、工具预写后、派发后及终态提交与观测收尾之间。保留原 `committed` 成功断点和 `measurement` 窗口，另在失败与停止提交后强退。对照预算阻断、达标后归档失败和停止抢先提交，仅首例保留私有原因。

**实施顺序。** 获准实施后，01 先落地运行契约、存储、恢复与日志。02 模型计量和 03 本地及直连工具审计并行。03 完成后可开展 04 MCP 与 05 Skill。06 预算依赖 02、03，07 在 04、05、06 汇合后分别验证双库。08 只依赖 04 和具备相应能力的获准 MCP 服务。任务 09 可复用调用号，不在本次增加确认流程。

**验证入口。** 先查看已有证据。在 `backend/` 用 `uv run --locked pytest -q` 指定受影响节点或模块，覆盖后即停止。也可用 `.\service.ps1 test` 或 `bash service.sh test` 传入相同的 pytest 选择参数。仅当共享启动、配置加载或日志接管行为改变时，分别核对双端受影响的场景。按 [README 专项验收](../../README.md#专项验收)分别执行两种存储的 `uv run --locked python tests/check_restart.py`。PostgreSQL 指定获准的 `STORE_TEST_POSTGRESQL_URL`，单独跑数据库专项。按[验证范围](../../docs/contributing.md#验证范围)记录版本、命令、结果与未执行原因。D03 不能替代 J01。

## 待确认问题

本次已确定采用 MCP 模板现行字段，不维护旧委托键兼容分支。没有待裁决的产品行为。以下条件影响集成或专项验收。

- 06 按 §2.1 分别保留 Windows、Linux 的开发重启证据及 Linux 的生产预检证据，07 汇总集成版本结果。
- 任务 07 的知识检索与引用独立推进，不作为任务 08 的前置依赖。接入时沿用同一运行和真实请求计量。检索词、知识片段、原文地址和权限范围不进入日志或审计，观测记录也不充当引用或回读来源。若两项并行新增数据库结构，后合入方以目标分支实际迁移头和 SQLite 格式为准。
- J01 以获准环境里实际运行的 MCP-05/06 能力为准。仅下载到支持该协议的代码不能证明真实联调通过。缺少环境时保持未执行，并保留 D03 的独立结果。

### 实施前设计评审

| 项目 | 当前记录 |
| --- | --- |
| 评审人 | Codex，2026-12-22。初审对照 Agent `62d241d`、服务脚本 `11c333c` 与 MCP `c79ff6f`，修订时复核已合入脚本的 Agent `fbf7b23`。 |
| 评审结论 | 初审要求局部修订。七项意见已写入规格、设计与对应工单，实施及验收尚未开始。 |
| 工时 | 待填 |

修订沿用现有分层、服务根、迁移起点和 MCP-05/06 的追踪与委托键。下表记录每项意见的处理位置和后续验证责任。

| 工单 | 评审发现 | 设计修订与验收 |
| --- | --- | --- |
| 01、06、07 | [终态提交](../../backend/app/framework/db/store.py)后强退可能丢失原因。[详情](../../backend/app/framework/api/schemas.py)与[终态 SSE](../../backend/app/framework/api/events.py)的公开字段不同。 | §3.2、§4、§5.3 将私有原因与实际终态一并保存。A03、I06 用[强退断点](../../backend/tests/check_restart.py)对比三种结局。 |
| 01、02、05 | 可选慢写可能耗尽[运行时限](../../backend/app/framework/runtime/runs.py)。 | §4.1、§5.2 统一限时和回收。A04、I02 覆盖模型和 Skill 步骤，必要审计仍须确认。 |
| 01、04 | [目录匹配](../../backend/app/framework/tools/policy.py)与[旧断言](../../backend/tests/framework/test_catalog.py)保留未注册工具名。 | §3.1 省略不可信名称。A03、I05 用私有标记和换行复验。 |
| 03 | [调用作用域](../../backend/app/framework/agentscope/tool_access.py)捕获首次委托，[复核](../../backend/app/framework/runtime/run_access.py)不保证委托非空。 | §6.2 使用最终许可。I04 验证同步线程、异步 SDK 及 HTTP 的轮换与撤回。 |
| 04 | 错误可共用同一执行状态，成功元数据允许别名。 | §6.3 约定白名单和受信别名。C04、D03、I05 分别核对原因、执行状态和请求号。 |
| 06、07 | 仅在运行时校验会错过停服前的检查。 | §2.1 由 [listener](../../backend/scripts/listener.py) 与 [运行时](../../backend/app/bootstrap.py) 共用解析函数。B03、I01 按现行服务入口验证重启保护。 |
| 08 | [J01](issues/08-mcp-joint-verification.md) 只覆盖平台 JOINT-01.4 的部分场景。 | §6.3、§7 限定任务 08 的联调结论，按实际部署版本留证。 |

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-20 | 初稿，明确按请求计量、执行前审计、独立保留及验收对应关系 | 落实任务 08 规格，衔接任务 05、06 和 MCP-06 |
| 2026-12-22 | 在主线重新设计，接续当前迁移，细化能力发现、脚本放行、恢复与服务配置，统一 MCP 委托和追踪协议 | 任务 05、06 和分轨交付已合入，原 ADR 编号已占用，0023 预留给任务 07，MCP 两端协议已可核对 |
| 2026-12-22 | 记录实施前设计评审意见和对应工单 | 区分存储定稿、工具接入、服务脚本汇合和真实联调各阶段的前置条件 |
| 2026-12-22 | 按七项意见修订设计、规格及八张工单，更新服务脚本基线 | 明确终态恢复、慢写隔离、日志脱敏、最终委托、回执解析、双端重启与跨端验收范围 |
| 2026-12-22 | 同步 #30 的服务入口、预检顺序与测试位置 | Windows 和 Linux 共用开发命令，Linux 另支持生产预检与启动 |
