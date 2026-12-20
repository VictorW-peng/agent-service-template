# 评审记录

## 评审摘要

- 当前轮次　2 / 3，无追加轮次
- 本次操作　第 2 轮增量复审，2026-12-16。比较 `343d3c7..46001c1`，详见[本轮复验](#第-2-轮--增量复审)。
- 评审结论　**正式评审通过**。适用于 `codex/chat-streaming-performance` 的 `46001c1`，目标分支为 `main`。
- 未解决阻塞项　0 项，待复验 0 项。P1 R01、R02 均已通过。
- 非阻塞建议　P2 R03 已通过，无未解决建议。
- 必要验收　11 / 11 通过。第 04 项本轮转为通过，06、07、09、10 的受影响路径复验通过，其余沿用首轮证据。无取消项、失败项或待补证据。
- 下一步　本特性正式评审结束。可进入合入流程，合入目标分支并验证后再按项目约定执行 `/doc-sync chat-streaming-performance`。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | [规格分阶段超时](spec.md#分阶段超时)、[设计流程 4](design.md#4-模型请求和分阶段超时)、[工单 02](issues/02-long-answer-timeouts.md)。模型响应已缓冲，连续处理无效帧时超时回调来不及执行 | 已过期限的正文或工具请求仍生效，运行可被标为成功并改变追问起点 | 分别在首段前、首段后耗尽预算，再送正文、工具请求或结束帧。检查错误阶段、保存内容、工具调用和下一轮输入 |
| R02 | P1 | 已通过 | [规格分阶段超时](spec.md#分阶段超时)、[设计流程 3](design.md#3-终态异常与恢复)、[自审 Spec 1](evidence/self-review.md#spec)。必要业务步骤同步占用事件循环，超过整体期限后立即申请新事务 | 最终虽然判为超时，业务 SQL 仍可在截止后开始执行 | 在 `after_saved` 中跨过截止点再申请事务或调用工具。核对业务入口被拒绝、SQL 和工具均未发起、已有回答可读、上下文未推进 |
| R03 | P2 | 已通过 | [订阅协议](design.md#订阅协议)。已交付直接回执后，慢连接队列溢出，重置帧沿用上次读库的旧游标 | 默认和实时订阅的 SSE ID 都可能回退。按约定重取快照的网页能恢复 | 让订阅先收到多个提交，再暂停至溢出。建议核对重置编号不低于已交付的有效游标，并保留非法游标重置用例 |

### R01　阶段切换会覆盖已耗尽的时间预算

[模型计时](../../backend/app/framework/agentscope/model.py#L38)在发送请求头时重设期限。[读取流](../../backend/app/framework/agentscope/model.py#L52)在 `anext` 返回后扣减用时，未检查剩余量就交付片段，正常结束甚至先于扣减返回。[有效增量](../../backend/app/framework/agentscope/model.py#L92)会立即重置预算。已缓冲的数据可以同步返回，`asyncio.timeout` 的取消回调此时可能尚未获得执行机会。

在 `backend/` 复用 [loopback](../../backend/tests/framework/test_timeouts.py#L54) 和 [model_stream](../../backend/tests/support/runs.py#L19)，通过 `POST /api/runs` 发起对话。首次响应和流空闲均为 250 ms。回环 HTTP 端点一次返回 gzip 压缩的 SSE 正文，包含 9,000 个仅有 `role=assistant` 的占位帧，随后送有效增量。用例只改变测试端点，另在调用原 `progress()` 前读取剩余预算。

| 输入顺序 | 交付版本实测 | 正确结果 |
|---|---|---|
| 占位帧、`late`、正常结束 | 首次响应预算剩余 −672.6 ms，`completed`，正文为 `late`，成功起点已推进 | `model_first_response` 超时，正文为空 |
| `start`、占位帧、`late`、正常结束 | 空闲预算剩余 −734.3 ms，`completed`，正文为 `startlate`，成功起点已推进 | `model_stream_idle` 超时，只保留 `start` |
| 占位帧、本地 `read_marker` 工具请求 | 未加计时观测的独立回放中，约 1,077 ms 后第二次请求已含工具结果，运行成功 | 首次响应超时，工具与第二次请求均不发生 |

另用可控传输把连接阶段设为 50 ms，在发送目标请求头前同步等待 120 ms，运行仍成功。修复时应在更换阶段、交付片段及接受正常结束前核对实际耗时。延续只累计等待上游时间的规则，排除 SDK 下游处理和工具执行。复验还应覆盖正常复用连接、及时到达的有效增量、超时阶段日志和公开失败结果。

### R02　整体期限到达后仍能开始新的业务事务

[运行期限](../../backend/app/framework/runtime/runs.py#L97)在执行返回时核对单调时钟。[业务钩子](../../backend/app/framework/agentscope/service.py#L142)在收到取消后撤销访问权，但 [Attempt.check_active](../../backend/app/framework/agentscope/events.py#L52) 只检查关闭和停止标志。[Run.transaction](../../backend/app/framework/extensions.py#L47) 的两次检查都可能发生在截止点之后、取消回调之前。

复用 [归档测试](../../backend/tests/framework/test_archive.py#L226) 和临时 SQLite，设 `RUN_TIMEOUT_SECONDS=1`。在测试连接上注册只递增内存计数的 SQLite 函数 `observe_business_entry`。让 `after_saved` 先执行 `time.sleep(1.25)`，随后立即进入 `run.transaction()` 并查询 `SELECT observe_business_entry()`。两次均进入事务，数据库函数分别在发起 POST 后约 1,718 ms 和 1,394 ms 执行。两次最终均为 `failed`，提示“本次请求超时。”，成功起点仍为空。未验证任何业务写入提交，独立的模拟 MCP 试验中远端调用数为 0。

建议让执行期的业务访问检查共用整轮单调截止时间，在进入新操作前拒绝已过期的运行。修复范围保留已接收正文的排空与终态写入，并保持已提交停止优先。复验沿用现有取消处理程序用例，加上同步跨时限后立即申请事务的用例，确认数据库函数计数为 0。

### R03　慢订阅的重置帧携带较旧编号

[直接交付](../../backend/app/framework/runtime/events.py#L86)更新 `sub.seq`，[重置帧](../../backend/app/framework/runtime/events.py#L206)取的却是之前的 `head.seq`。复用内存存储和两类订阅，从 `S:1` 接入，消费 `run.started` 和首批正文至 `S:3`。将测试队列上限缩至两帧，停止消费并提交三批。库中已到 `S:6`，两个订阅都收到 `id: S:1` 的 `reset`。建议生成重置帧时考虑已交付进度。现有[网页恢复流程](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/frontend/src/framework/chat/hooks/useSession.ts#L91)会关闭旧流并重取快照，此项不阻塞交付。

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本　目标 `main`、`origin/main` 与共同祖先均为 `e3527ac`。分支头 `343d3c7` 相对目标共 24 个提交，74 个文件。`d0822d4..343d3c7` 只收入设计、规格、工单、证据和 ADR 0008，运行代码与测试未变。评审核对 `git diff main...HEAD`、`git diff HEAD`、`git status --short --branch -uall` 和未跟踪交付材料。写入本记录前工作区干净。
- 检查范围与证据　核对[规格](spec.md)、[设计](design.md)、ADR 0004–0008、7 张工单的 39 个验收项及[开发自审](evidence/self-review.md)。沿网页和 HTTP/SSE 入口检查执行、模型解析、单运行批量写入、双协议、终态与恢复。沿用单进程和 PostgreSQL，未引入表迁移或历史清理。历史成功快照和重试、重新生成语义保持原范围。
- 交付回归　[联合验收](evidence/README.md#自审修复后联合验收)记录后端 229/229、浏览器契约 21/21、PostgreSQL 浏览器 101/101、五个强制退出窗口和远程专用库 4/4。本轮核对交付记录和原始样本，未重新启动 PostgreSQL、重跑整套浏览器或接入真实模型。
- 独立复核　`git diff --check main...HEAD` 通过。在 `backend/` 设置 `PYTHONPATH=tests`，执行下列后端命令，56/56 通过，耗时 45.902 秒。在 `frontend/` 执行下列两项检查均通过。另以同一 Python 环境从标准输入运行上文三个边界实验，未修改测试源文件。

```powershell
.\.venv\Scripts\python.exe -B -m unittest framework.test_committed_stream framework.test_live_stream framework.test_runtime framework.test_timeouts framework.test_archive framework.test_stream_calls framework.test_imports
```

```powershell
node scripts/check-imports.mjs
node node_modules/typescript/bin/tsc --noEmit
```

从仓库根目录执行 `backend/.venv/Scripts/python.exe -B -X utf8 .scratch/chat-streaming-performance/evidence/compare.py`，复算结果与[对照表](evidence/comparison.md)一致。每批慢写 50 ms 的 8 组正文可见延迟 P95 和末段滞后中位数均下降。新会话单窗口每 20 ms 一段时，慢写组 P95 从 3,900.1 降至 33.9 ms，末段滞后从 4,098.1 降至 29.0 ms，末段可见至终态由 18.4 增至 101.5 ms。正常写入同条件 P95 从 24.2 增至 33.7 ms。结论限于固定分片和测试环境。

| 规格验收 | 证据与本轮判断 |
|---|---|
| 01 首段与连续输出 | 通过。[持锁样本](evidence/verified.jsonl)中新提问和追问均在放行前显示两段，已提交游标未提前推进 |
| 02 专用 PostgreSQL 对照 | 通过。[分组对照](evidence/comparison.md)达到慢写门槛，密集输出每 100 段写 2–3 批，正文期间事件补读为 0 |
| 03 长回答 | 通过。[长流记录](evidence/README.md#自审修复后联合验收)中末段在约 100 秒可见，终态、刷新及续问一致 |
| 04 分阶段超时 | **失败**。[工单 02](issues/02-long-answer-timeouts.md)常规异步等待用例通过，R01、R02 补测未通过 |
| 05 网页阅读 | 通过。[工单 05](issues/05-reading-performance.md)覆盖三入口、跨片段格式、阅读位置、复制与后台恢复 |
| 06 订阅与会话隔离 | 通过。[工单 04](issues/04-live-answers.md)和定向复跑覆盖快慢订阅、切换与迟到消息。另见 R03 |
| 07 断线与兼容 | 通过。[兼容记录](evidence/README.md)和定向复跑覆盖补读、游标、重取快照与新旧版本组合 |
| 08 工具交错 | 通过。[工单 06](issues/06-outcomes-and-recovery.md)和定向复跑覆盖工具身份、公开范围及终稿 |
| 09 停止与失败 | 通过。既有停止、截断、触发超时后的正文排空与追问回归通过。R01 修复后复验迟到片段边界 |
| 10 成功确认 | 通过。既有归档成功、失败、回执丢失与上下文推进用例通过。R02 修复后复验业务访问边界 |
| 11 重启与既有能力 | 通过。[工单 06](issues/06-outcomes-and-recovery.md)与[联合验收](evidence/README.md)覆盖五个恢复窗口和历史重试 |

**结论与依据**　慢写提速达到规格门槛。R01、R02 违反已确认的时限要求，本轮评审未通过。R03 可单独处理。

## 实施方交接

第 1 轮修复分支 `codex/chat-streaming-performance`，基准 `343d3c7`，修复版本 `46001c1`。执行 `git diff 343d3c7...HEAD` 和 `git diff --check 343d3c7...HEAD`。仅改后端实现和回归测试，保留首次评审的判断。以下三项由设计方复验。

### R01　待复验 · `5b480be`、`46001c1`

修复前，可控传输在发出请求头前同步停顿 120 ms，能越过 50 ms 的连接上限。同步耗尽首段或空闲预算后，迟到的工具请求仍会调用本地工具。补测中，整轮先过期的回答为 `keptlate`，空闲超时后返回非法 JSON 则显示一般 Agent 错误。

修复后，切换阶段前检查原期限。请求交接及流读取在返回正文、工具、结束帧、流尾或异常时统一核对实际耗时与整轮截止点。仅累计上游等待，退出计时范围后再向 SDK 交付。保留 SDK 自身超时的原始异常链和外层取消语义。定向 6 项通过，覆盖上述路径、迟到的响应头及上游异常链。使用已保存正文和实际续问输入核对规格 04、09。

在 `backend/` 设置 `PYTHONPATH=tests` 和 `PYTHONDONTWRITEBYTECODE=1`。以下为定向复跑命令。第二条命令在开发过程中运行，所有用例已收录在最终版本。

```powershell
uv run --locked python -m unittest framework.test_timeouts framework.test_agent_service -k buffered -k expired_connect -k blocked_headers -k upstream_cause
uv run --locked python -m unittest framework.test_archive framework.test_committed_stream -k blocking_archive -k overflow_reset
```

另通过 `uv run --locked python -B -X utf8 -` 从标准输入执行首次评审的 gzip 回环实验。复用 `framework.test_timeouts.loopback`、`TimeoutTests.assert_timeout` 与 `support.runs.model_stream`，将可选前缀、9,000 帧 `role=assistant` 和最终帧拼接后一次性压缩返回，首段与空闲均为 250 ms。最终帧分别为正文、`read_marker` 工具请求和正常结束。6/6 通过。无前缀时均为 `model_first_response` 且正文为空，有前缀时均为 `model_stream_idle` 且仅保留 `start`。每轮只有一次模型请求，工具列表为空，成功起点未推进。再发追问时无失败轮的输入，追问成功。

### R02　待复验 · `e79d028`

整轮执行与业务访问检查使用同一个绝对截止点。在进入必要后处理、申请新事务、取得连接后交给业务代码前及发起业务 MCP 调用前检查有效性。保留停止优先级，正文排空与终态写入不受此检查阻断。

[归档回归](../../backend/tests/framework/test_archive.py)设置 1 秒整轮期限，`after_saved` 同步停顿 1.25 秒后尝试调用 MCP 和开启事务。修复前进入事务，SQLite 观测函数实际执行。修复后这两个入口均拒绝，工具调用、事务进入、SQLite 函数执行均为 0 次。日志为 `stage=run`，结果为 `failed` 和“本次请求超时。”，已保存的 `visible` 仍可读，成功起点为空。与 R03 的定向命令共 2/2 通过。

### R03　待复验 · `9882d84`

先校验客户端游标。非法游标仍按库中已提交的进度重置。对有效游标，重置编号取已交付序号与最近读取的数据库序号中的较大值，无额外查询。[订阅回归](../../backend/tests/framework/test_committed_stream.py)让默认及实时订阅先读到序号 3，再将队列限制为两帧，连续提交到序号 6。修复前均重置到 1，修复后重置编号均在 3 至 6 之间，发送后关闭。保留原有非法游标测试。

### 联合回归

- `9882d84` 首轮离线回归 235 项，跳过 5 项，1 项失败。测试发现 SDK 超时的原始异常链丢失，已在 `46001c1` 修复。
- `46001c1` 在 `backend/` 执行 `uv run --locked python -m unittest discover -s tests`。第一次工具分片计时用例得到 `failed`，预期 `completed`，当次没有足够日志确定原因。设置 `PYTHONPATH=tests` 后单独运行 `uv run --locked python -m unittest -v framework.test_timeouts.TimeoutTests.test_tool_deltas_reset_idle_and_execution_does_not_use_next_models_budget` 通过。未更改代码或时限，单独重跑全集 236 项，231 通过，5 项需专用库，耗时 147.403 秒。覆盖停止、截断、归档取消、上下文延续、两种订阅重置及无效游标。
- 远程 `ai_agent_test` 通过 `STORE_TEST_POSTGRESQL_URL` 显式启用，设置 `PYTHONPATH=tests` 后运行 `uv run --locked python -m unittest -v framework.test_store_postgres framework.test_business_database`。首次持锁读取用例报错，首轮日志未保留异常详情，原因未确定。以完整用例名 `framework.test_store_postgres.PostgreSQLTests.test_snapshot_and_replay_can_read_while_writer_holds_session_lock` 单独复跑通过，最终版整组复跑 10/10 通过，耗时 38.236 秒，覆盖离线跳过的 5 项。
- 本轮未更改前端、数据库结构、持久化格式、批次策略或启动恢复逻辑。未重跑浏览器性能矩阵、五个强制退出窗口或真实模型联调。原测量仍归属首轮交付版本。

## Standards

增量开发自审未发现明确违反仓库规范的改动。有两项可维护性建议。

1. `_call_api` 原先直接计算 `budget.remaining` 并判断超时。已在 `46001c1` 归入 `ModelBudget`，统一请求交接与增量检查。
2. SQLite 观测函数通过 `client.app.state.runs.service.engine` 获取测试引擎，依赖内部装配。该建议属于测试维护性，当前仅此一处使用，保留局部注册。

## Spec

增量开发自审提出两个与规格 04 有关的边界，均已复现并在 `46001c1` 补测修复。整轮期限早于模型空闲期限时，迟到正文不能加入已保存前缀。过期后遇到非法 JSON 时，仍应以阶段超时结束。详见 R01。

开发自审共发现 2 项规范建议和 2 项规格边界。前者主要涉及模型预算判断分散，后者主要涉及整轮过期后接收迟到正文。本记录不代替设计方复验。

## 评审历史（续）

### 第 2 轮 · 增量复审

**比较基准与交付版本**　2026-12-16，目标 `main` 与共同祖先仍为 `e3527ac`。按 `git diff 343d3c7 HEAD` 核对至 `46001c1` 的 4 个提交，共 6 个后端实现文件和 4 个测试文件。`git diff --check 343d3c7 HEAD` 通过，`git diff HEAD` 为空。`git status --short --branch -uall` 仅列出本地未跟踪的本记录，已核对其中新增的[实施方交接](#实施方交接)。规格、设计、相关 ADR、工单、前端及存储结构均未变。

**独立复验**　在 `backend/` 使用现有虚拟环境和隔离的测试数据。下列 93 项均通过，耗时 85.243 秒。另用相同环境运行 `.\.venv\Scripts\python.exe -B -X utf8 -` 从标准输入执行独立实验，复用首轮的 HTTP 回环端点、SQLite 观测函数与双订阅步骤，结果如下。

```powershell
$env:PYTHONPATH = 'tests'
$env:PYTHONDONTWRITEBYTECODE = '1'
.\.venv\Scripts\python.exe -B -X utf8 -m unittest framework.test_timeouts framework.test_agent_service framework.test_runtime framework.test_archive framework.test_committed_stream framework.test_live_stream framework.test_store framework.test_stream_calls framework.test_imports
```

| 编号及版本 | 复验结果 | 对应验收 |
|---|---|---|
| R01 · `5b480be`、`46001c1` | **已通过**。[模型计时](../../backend/app/framework/agentscope/model.py#L34)在阶段切换、请求交接与每次读取返回时检查期限。首轮 9,000 个占位帧的 gzip 回环实验覆盖有无前缀与正文、工具、结束三类末帧，6/6 通过。无前缀报首次响应超时，已有 `start` 则报流空闲超时。快照和已提交事件均只保留有效前缀，工具执行 0 次，未推进成功起点，后续追问成功且模型输入不含失败轮。连接、响应头、迟到流尾、解码错误、上游异常链和正常工具分片回归通过 | 04、09 |
| R02 · `e79d028` | **已通过**。[执行期限](../../backend/app/framework/runtime/runs.py#L132)传至[业务访问检查](../../backend/app/framework/agentscope/events.py#L54)。1 秒整体上限、钩子同步阻塞 1.25 秒的独立实验复跑两次，均未进入新事务，SQLite 观测函数执行 0 次，均报运行超时，成功起点为空。[归档回归](../../backend/tests/framework/test_archive.py#L263)同时验证工具入口未调用、已保存的 `visible` 可读。停止、取消、正文排空及必要步骤成功与失败路径均通过 | 04、09、10 |
| R03 · `9882d84` | **已通过**。[订阅初始化](../../backend/app/framework/runtime/events.py#L46)先校验来访游标，[重置帧](../../backend/app/framework/runtime/events.py#L211)保留已交付进度。复跑首轮两帧队列场景，数据库到 `S:6` 时，默认和实时订阅均从已交付的 `S:3` 重置到 `S:3`，没有回退到 `S:1`。无效游标、请求头优先、慢连接独立重置与断线补读均通过 | 06、07 |

**交叠时限补测**　设置整体上限 1 秒，收到 `kept` 后同步等待 1.25 秒再返回 `late`。空闲上限 0.1 秒时先记录 `model_stream_idle`，整轮收尾还会记录 `run`。空闲上限 4 秒时只记录 `run`。两次对外均为一次失败，已提交事件和运行详情只含 `kept`，未推进上下文。按运行标识统计时，同一次运行的两条阶段日志应归为一次超时。

**证据范围**　核对实施方在 `46001c1` 的后端全量复跑记录，236 项中 231 项通过，5 项依赖专用库，另有 PostgreSQL 相关组 10/10 通过，覆盖上述 5 项。交接中工具分片计时和持锁读取各有一次失败，原因未确定，同版本单项及整组重跑均通过。本轮独立复跑也覆盖工具分片计时。沿用首轮网页、性能对照与重启证据，本轮未独立运行 PostgreSQL、浏览器矩阵、强制退出或真实模型联调。首轮性能数据仍归属 `d0822d4`。

**结论与依据**　R01、R02、R03 均复验通过。第 04 项已满足分阶段超时要求，未发现修复引入的阻塞性回归。11 项必要验收均有通过证据，`46001c1` 正式评审通过。
