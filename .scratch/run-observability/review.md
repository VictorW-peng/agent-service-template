# 评审记录

## 评审摘要

- 当前轮次　3 / 3，无追加轮次。
- 本次操作　2026-12-22，第 3 轮增量复验，仅检查 R01。
- 评审结论　**正式评审通过**，适用于 `codex/run-observability-integration` 的 `a7c22b6`。
- 未解决阻塞项　0 项。R01 已通过，R02–R09 沿用第 2 轮结论。无待复验项。
- 非阻塞建议　R10 已通过，无遗留建议。
- 必要验收　[规格](spec.md#验收清单)通过 21 / 21，[设计](design.md)内部检查通过 6 / 6。本轮仅复验 C04、I04 中与 R01 对应的场景。无待补证据、失败或明确取消项。
- 下一步　评审结束。

## 问题记录

状态按最近一轮更新。下表与首轮历史中的复现数据、源码行号对应 `59639cf`。修复后的代码位置和复验结果见[第 2 轮](#第-2-轮--增量复审)。

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | **同步直连的派发记录与实际执行不一致。** 第 3 轮已确认派发与实际执行一致。首次评审依据为 C04、C06、I04，设计 §6.2。[线程入口](../../backend/app/framework/agentscope/direct.py#L134)只在派发前检查作用域。[派发](../../backend/app/framework/tools/audit.py#L54)先同步写[控制台日志](../../backend/app/framework/runtime/observation.py#L253)，之后才设置 `dispatched` 并进入函数。阻塞期间主协程可超时并按未发出结算。 | 从 HTTP 入口调用超时 100 ms 的同步计数工具，仅让 `tool.dispatched` 的标准错误写入阻塞 450 ms。约 450 ms 时函数仍执行 1 次，审计却为 `not_sent / not_executed / timeout`。据此重试可能重复业务操作。 | 在 `test_direct.py` 用屏障分别触发超时和停止，再释放线程。若已按未发出结算，执行计数须为 0。另验证确已交出但无回执的操作记为未知，迟到结果不改终态。检查最终作用域复核、派发与结算之间没有阻塞日志造成的竞态。 |
| R02 | P1 | 已通过 | **MCP 失联被当作明确拒绝。** C04、C06、I05，规格 §4。[传输层](../../backend/app/framework/tools/mcp_transport.py#L278)将所有 `MCPError` 转成端点拒绝，[调用层](../../backend/app/framework/tools/runtime.py#L252)据此将 `unknown` 改为 `failed`。锁定的 MCP 2.3.0 在等待回执时遇到 EOF 或请求超时也会抛此异常。 | 让可控端点接收操作后分别抛 `CONNECTION_CLOSED`、`REQUEST_TIMEOUT`，两次各实收 1 次，审计均为 `dispatched / failed` 且原因空。无法区分未收到回执和端点已明确报错。 | 扩展[失联用例](../../backend/tests/framework/test_mcp_acceptance.py#L1142)，覆盖两个 SDK 错误码、已有 `ConnectionError` 与明确错误回执。前两项须保留 `dispatched / unknown`，区分传输异常和 `timeout`，恢复后实收仍为 1。明确回执按原规则分类。 |
| R03 | P1 | 已通过 | **本地工具结果转换失败覆盖执行事实。** C04、I04，设计 §6.2。未配置 `ToolResultRule` 时，[模型调用](../../backend/app/framework/agentscope/results.py#L510)通过 [`definition.call`](../../backend/app/framework/agentscope/results.py#L452) 同时执行函数和 AgentScope 的结果转块，返回后才记录成功。 | 计数函数正常返回，只有返回对象在 SDK 转为文本时抛错。实测执行 1 次，审计为 `dispatched / failed`。正常字符串对照为 `success`。 | 在 `test_tool_access.py` 让无规则的模型本地工具正常返回，仅令 SDK 转块失败。核对安全错误、执行 1 次、审计仍成功。另保留函数本身抛错、明确错误块和生成器中止的分类。 |
| R04 | P1 | 已通过 | **旧运行收尾期间误关新追问的 SSE。** A03、A04、I02，ADR 0019、设计 §5.1。[终态提交](../../backend/app/framework/runtime/runs.py#L196)后先通知并等待观测完成，直到 [`finally`](../../backend/app/framework/runtime/runs.py#L328) 才解除旧权限回调和周期复核。此间旧资源撤权仍会[关闭会话全部订阅](../../backend/app/framework/runtime/events.py#L157)。 | HTTP 首轮访问 A08 后失败，阻塞其最终观测写入。同会话不引用 A08 的新追问已收到对应的 `stream.ready`，此时仅撤销 A08，订阅即收到 `access.closed / access_revoked`，新运行实际为 `completed`。 | 在 `test_history_access.py` 按此顺序复验。终态确认后旧运行的单项资源复核不应影响新追问。新订阅须收到自身结束事件。在途运行真的撤权、登录失效仍须按原规则中止。 |
| R05 | P1 | 已通过 | **排队快照丢失明细缺口标记。** A04、I02，设计 §4.1 第 2 项。[入队时冻结快照](../../backend/app/framework/runtime/observation.py#L76)，前笔失败后 `_gap()` 只改内存，后笔获得写锁时仍用旧的完整性标志。 | 连续提交发送、用量、关闭模型和发现步骤。第 4 笔关闭写入失败后，第 5 笔成功写入的 `details_complete` 仍为真，内存已为假。最终第 6 笔再失败，库中保留了错误的完整标志。 | 在 `fast/test_observation.py` 预先排队后注入上述失败，检查第一次恢复写入及最终写失败后的库内值均为假。保留各笔修订号和绝对量，输入 4、输出 2，不重复计量。 |
| R06 | P1 | 已通过 | **观测收尾的 1 秒上限未覆盖取消清理。** A04、I02，设计 §4.1 第 2 项。[收尾与最终写](../../backend/app/framework/runtime/observation.py#L95)直接等待被取消任务退出。超时只能发出取消，驱动清理和 `gather` 仍可能越过共同截止时间。 | 使用实际 `sqlite+aiosqlite` 内存连接和[可选事务](../../backend/app/framework/db/observation.py#L14)，仅最终写模拟 1.3 秒不可即时中断的查询，`obs.end` 实耗约 1.30 秒。终态已提交，但运行任务及等待它的服务关闭会被拖延。 | 分别在在途写和最终写模拟延迟取消，检查收尾总等待受同一时限约束，连接和任务受控回收，无重复终态。区分 SQLite 锁等待与驱动正在执行的查询，保留正常写入及外部取消用例。 |
| R07 | P1 | 已通过 | **运行期目录日志不是独立 JSON 行。** A03、I05，设计 §3.1。[目录状态变化](../../backend/app/framework/tools/catalog.py#L174)仍走 [`uvicorn.error.mcp_audit`](../../backend/app/framework/tools/audit.py#L10)。[现有测试](../../backend/tests/framework/test_catalog.py#L450)解析的是格式化前的 `record.getMessage()`。 | 按服务的 `AgentServer` 默认配置，在观测生命周期触发运行期 `offline`，实际标准错误行以 `INFO:` 开始，整行 `json.loads` 失败。依赖逐行 JSON 的采集会漏掉这类状态变化。 | 直接捕获服务配置下的 stderr，核对运行中 `offline`、`contract_changed` 及恢复事件逐行可解析、无重复、无原始标记。仅检查模板自己的事件，启动和第三方日志仍沿用原约定。 |
| R08 | P1 | 已通过 | **Skill 索引与实际提供的候选无法区分。** D02，[ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md#L41)、设计 §5.4。[发现与裁减](../../backend/app/framework/agentscope/capabilities.py#L90)已确定 `sent_skills`，[提示词](../../backend/app/framework/agentscope/prompt.py#L40)会发送名称，但[请求资源](../../backend/app/framework/agentscope/model.py#L117)仅留通用 `Skill` 工具名和已读页。发现步骤只有模式。 | 实测索引含 one、two、three，模型实收 one 和 two，仅读 one。受限记录能追到 one 及发送页，无法区分已提供的 two 与仅入索引的 three。 | 扩展 `test_local_skills.py` 对照索引、真实请求与受限资源记录，覆盖候选被裁掉、读取未发送和已发送。仅保留区分阶段所需的受信标识，不能把候选算作已使用，普通日志及独立审计不写候选清单、检索词或权限。 |
| R09 | P1 | 已通过 | **自定义压缩提示词的来源遗漏。** D01，规格 §5、设计 §5.4。[摘要组装](../../backend/app/framework/agentscope/context/history.py#L69)使用业务可配置的 `compression_prompt` 并追加模板说明，[计量](../../backend/app/framework/agentscope/model.py#L105)始终只记模板基线。 | 在隔离测试中设置应用版本 1.9.8、模板 0.2.0 并覆盖压缩提示词。端点收到业务内容，摘要步骤却只有 `compression=0.2.0`，无法辨认业务来源及版本。 | 在 `test_context_window.py` 用不同应用与模板版本，对照默认和自定义提示词的实际摘要请求及资源。保留模板追加说明和业务配置的各自来源，可核实才填版本，不保存原文。 |
| R10 | P2 | 已通过 | **非法用量尾帧可能使完整回答失败。** [流处理](../../backend/app/framework/agentscope/model.py#L243)已按字段忽略无效值，原始块仍交回 AgentScope 2.0.12。B02 要求缺报不阻断，未明确要求容忍上游协议类型错误。 | 实测正文正常结束，末帧输入为 `"N/A"` 或 `7.5`、输出为 3，观测为 `None / 3 / partial`，但 SDK 校验 `ModelCallEndEvent` 失败，整次运行失败。输入为空的对照正常。 | 可在 `test_model_observation.py` 为上述两类尾帧补充兼容性用例。若决定容忍，保留合法列并避免将非法列补零。此项不要求随本轮修复。 |

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本　目标 `main` 与共同祖先均为 `b7e486a`。评审 `main...59639cf` 共 113 个文件。后端集成版本 `10539a8` 之后仅调整任务文档和联合验证脚本，J01 验证版本 `8419188`。检查工作区及未跟踪文件，现有工作流、术语与知识检索文档改动未改变本次运行时代码。
- 检查范围与证据　对照规格、设计、ADR 0019、0022、0024 及 8 张工单，从 HTTP、SSE、AgentScope 模型流与工具调用追到存储、恢复和控制台。`git diff --check main...HEAD` 通过。使用项目锁定环境、可控模型与 MCP 会话、隔离 SQLite、内存存储和真实 SDK 做定向复现。未启动外部服务，未重跑真实 PostgreSQL、MCP、浏览器、双端脚本或全量离线测试。
- 结论与依据　R01–R09 存在可复现的交付问题，评审未通过。R10 仅涉及非法上游类型的兼容性。下表按验收编号去重，反例只影响对应路径。

| 复核结果 | 编号 | 证据与范围 |
|---|---|---|
| 规格通过 13 项 | A01、A02、B01–B05、C01–C03、C05、D03、J01 | 复用工单 01–07 的默认观测、耗时、计量、预算、授权、审计、标识及控制端点证据。工单 08 使用真实设备 MCP 模板 `c79ff6f` 和模拟源端，11 条 Agent 审计、10 次 MCP 实收、7 次源访问。J01 的两种超时与 R02 的 SDK 异常并非同一路径。 |
| 规格有反例 6 项 | A03、A04、C04、C06、D01、D02 | A03 对应 R04、R07，A04 对应 R04–R06，C04 对应 R01–R03，C06 对应 R01、R02，D01 对应 R09，D02 对应 R08。 |
| 设计检查通过 2 项 | I01、I03 | 复用独立挂载、Windows 与 Linux 重启保护、生产预检、上下文裁减、压缩、预算与交付行为。资源来源的缺陷另计入 D01、D02。 |
| 设计检查受阻 3 项 | I02、I04、I05 | I02 对应 R04–R06，I04 对应 R01、R03，I05 对应 R02、R07。 |
| 待补证据 | E01、E02、I06 | [工单 07](issues/07-integrated-recovery.md#强制退出和恢复)已记录 SQLite、PostgreSQL 各 8 个强退窗口。成功 [`committed` 窗口](../../backend/tests/check_restart.py#L449)核对公开终态、追问起点及唯一结束事件，未直接核对私有原因和观测收尾。[新增窗口](../../backend/tests/support/restart_observation.py#L112)验证用量和私有原因，未对照重启前后的资源标识与版本。两库分别补成功后 `internal_reason` 为空、未完观测按规则收口，以及一个已落库资源的恢复前后对照即可。未发现实际丢失资源的证据。 |

### 第 1 轮 · 实施方修复交接

2026-12-22，修复版本 `e72d16a`，增量范围 `59639cf...e72d16a`。以下均为实施方验证结果，保留首次评审结论，交设计方复验。

| 编号 | 修复及验证结果 |
| --- | --- |
| R01 | 同步线程在短锁内复核并登记交付，日志返回后再查作用域和截止时间。通过 `test_direct.py` 的 `test_sync_worker_cannot_resume_execution_after_timeout_or_stop` 和 `test_blocking_sdk_stop_and_deadline`。交付前阻塞记为未发出，交给线程后无回执记为未知。两处分别超时、停止后释放屏障，工具均未进入。已进入函数的对照执行一次，迟到值未改写审计或流。 |
| R02 | `test_mcp_acceptance.py` 的 `test_failed_business_call_is_not_replayed_on_recovery` 覆盖连接异常、SDK 连接关闭及 SDK 超时。均为 `dispatched / unknown`，前两种为 `transport_error`，后一种为 `timeout`，恢复后各只实收一次。`test_explicit_mcp_protocol_rejection_is_a_known_failure` 与标准失败回执对照均通过。 |
| R03 | 在 SDK 转块前固定普通返回的执行事实，生成器在迭代中结算。`test_tool_access.py` 的 `test_unfiltered_local_audit_precedes_sdk_result_conversion` 通过。仅转块失败时执行一次，审计成功，模型收到安全错误。函数抛错及明确错误块记失败。另核对生成器异常、中止和结果筛选。 |
| R04 | 终态提交后立即解除该次权限失败回调并取消周期复核。`test_history_access.py` 的 `test_completed_access_checks_cannot_close_follow_up_during_final_observation` 通过。旧资源撤权时新追问收到自己的结束事件。在途撤权与同登录失效对照通过。 |
| R05 | 排队快照取得写锁后继承已发现的缺口。`fast/test_observation.py` 的 `test_queued_step_carries_gap_even_when_final_snapshot_fails` 通过。另用 SQLite 注入第 4、6 笔失败，第 5 笔成功后和最终写失败后均读到修订 5、输入 4、输出 2、`details_complete=false`。 |
| R06 | 在途写、最终写与取消清理共用截止时间，对同一任务只发出一次取消。通过 `test_store_observation.py` 的两项 `test_observation_deadline_includes_*` 和 `fast/test_runtime.py` 的关闭用例。另以默认 1 秒时限阻塞 SQLite 查询 1.3 秒，两个收尾分别约 1.01 秒返回。驱动仍短暂占用连接，约 1.31 秒完成清理，引擎可复用，未重复提交终态。 |
| R07 | 在应用生命周期接管目录状态与诊断日志，结束后恢复日志设置。`test_catalog.py` 的 `test_catalog_changes_are_json_lines_under_server_logging` 直接解析默认 AgentServer 配置下的 stderr，契约变化、恢复、离线、失败、恢复共 5 行，顺序一致、无重复或私有标记。 |
| R08 | 受限步骤分别记录索引名称与发布版本、检索命中、实际提示词候选、成功读取及随请求发送的页。`test_local_skills.py` 的 `test_only_successful_reads_count_and_each_request_tracks_its_pages` 与 `test_skill_match_trimmed_before_sending_is_not_offered_or_used` 对照实收请求通过，另验证读取后预算阻断，候选未计作使用。 |
| R09 | `test_context_window.py` 的 `test_summary_tracks_template_and_business_prompt_sources` 两组通过。实际压缩提示词与 SDK 默认值不同时，另记 `business_compression=1.9.8`，模板追加说明仍记 `compression=0.2.0`。默认情况只记模板来源，未落提示词原文。 |
| R10 | `test_model_observation.py` 的 `test_independent_usage_frames_report_only_present_fields` 通过。非法列不补零，观测与预算仍按合法列计量。SDK 聚合跳过含非法列的该帧用量，正常正文仍可交付。覆盖字符串、非整数及反向缺失的输入输出列。 |

**联合复验。** 在 `backend/` 的 Python 3.13 锁定环境执行下列选例，26 项及 9 个子测试通过。仅见已有 Nacos SDK 的 Pydantic 弃用警告。`git diff --check 59639cf...e72d16a` 通过。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -q --tb=short --show-capture=no `
tests/framework/fast/test_imports.py tests/framework/fast/test_observation.py tests/framework/fast/test_runtime.py `
tests/framework/test_capability_discovery.py tests/framework/test_catalog.py tests/framework/test_context_window.py `
tests/framework/test_direct.py tests/framework/test_history_access.py tests/framework/test_local_skills.py `
tests/framework/test_mcp_acceptance.py tests/framework/test_model_observation.py tests/framework/test_store_observation.py `
tests/framework/test_tool_access.py `
-k "test_repository or test_queued_step_carries_gap or test_shutdown_keeps_slow_final_rollback or `
    test_catalog_changes_are_json_lines or test_summary_tracks_template or test_sync_worker_cannot_resume or `
    test_completed_access_checks or test_only_successful_reads_count or test_skill_match_trimmed or `
    test_explicit_mcp_protocol_rejection or test_observation_deadline_includes or test_unfiltered_local_audit_precedes or `
    test_failed_business_call_is_not_replayed or test_independent_usage_frames_report or test_blocking_sdk_stop_and_deadline or `
    test_browse_does_not_activate"
```

**E01、E02、I06 双库补证。** 在 `e72d16a` 分别运行 `python -B tests/check_restart.py --window committed`。SQLite 不设置专项变量，PostgreSQL 仅向专项进程注入获准配置的 `STORE_TEST_POSTGRESQL_URL`。两次均由子进程核对实际方言，完成创建、强退、首次和第二次重启，均返回 `PASS committed`。

- [数据库核对](../../backend/tests/support/restart_observation.py#L57)在成功终态已提交、观测未收尾时读取私有记录。强退前和两次恢复后状态均为 `completed`，`internal_reason` 均为空。强退前汇总尚无结束时间，恢复后沿用运行结束时间，明细标为不完整，未补造耗时。
- 两次重启都与强退前已落库的同一模型步骤对照，步骤 ID、模型名 `restart-check`、提示词来源及应用和模板版本完全相同。无法核实的模型版本始终留空。没有重复请求或第二条结束事件，追问沿用已提交上下文。仅补跑有缺口的窗口，其他窗口沿用工单 07 证据。

### 第 2 轮 · 增量复审

- 比较基准与交付版本　2026-12-22，目标 `main` 和共同祖先仍为 `b7e486a`。对比 `59639cf..e72d16a`，共 1 个修复提交、26 个文件。规格、设计及工单未变。工作区另有本评审记录及原有流程、术语、知识检索文档变动，无额外实现差异。
- 检查范围与证据　核对 R01–R10 和双库补证。在 `backend/` 的 Python 3.13 锁定环境运行相关 pytest 选例，30 项及 9 个子测试通过，仅有 Nacos SDK 既有的 Pydantic 弃用警告。覆盖交接中的修复用例，以及终态关闭、取消回收、在途撤权、工具流和生成器异常。`git diff --check 59639cf HEAD` 通过。另从 HTTP 入口独立对照同步直连函数的实际进入次数与持久审计。
- 结论与依据　**评审未通过**。R01 重新打开，R02–R10 已通过。没有新增问题编号。保留第 1 轮的事实及实施方交接，以下为本轮判定。

#### R01 · 重新打开，剩余问题为派发记录过早

[设计 §6.2 第 3 项](design.md#L224)以真正进入受信函数作为本地派发边界。[线程包装函数](../../backend/app/framework/agentscope/direct.py#L141)先调用 `dispatch`，此时已[设置派发标志并写日志](../../backend/app/framework/tools/audit.py#L64)。日志返回后，`check_worker()` 仍可以因超时或作用域失效阻止进入 `fn`。因此启动框架线程并不能证明已经调用业务函数。

本轮通过 `POST /api/runs` 在 `after_saved` 调用超时 100 ms 的同步计数工具。用同一业务函数分别控制日志写入和函数返回，等待测试客户端回收线程后核对计数。

| 对照场景 | 业务函数进入次数 | 实际审计 | 判定 |
|---|---|---|---|
| 仅将 `tool.dispatched` 的 stderr 写入延迟 400 ms，最后检查拒绝执行 | 0 | `dispatched / unknown / timeout` | 应为 `not_sent / not_executed / timeout`。旧版迟到执行已消除，审计仍误报派发。 |
| 已进入函数，等待返回时超时 | 1 | `dispatched / unknown / timeout` | 通过。C06 的已执行但回执未知场景成立。 |
| 正常返回 | 1 | `dispatched / success` | 通过。 |

[新增用例](../../backend/tests/framework/test_direct.py#L473)在两种屏障下均断言业务调用数为 0，却对日志阻塞分支要求 `dispatched / unknown`，所以测试通过仍会漏掉本例。运维人员会把已确定未进入业务函数的操作当成需要去下游核实的调用。

**复验要求**　将派发状态与最后放行决定对齐，避免在登记派发与进入业务函数之间穿插可阻塞的日志或仍会拒发的检查。分别在最后放行前触发超时和停止，核对零次进入、未发出、原因准确，释放线程后也无迟到执行。保留[已进入函数后超时或停止](../../backend/tests/framework/test_direct.py#L478)及正常返回对照，核对审计、日志和实际调用次数一致。C04、I04 仅剩此边界。

#### 已通过项与验收证据

| 编号 | 复验结果 |
|---|---|
| R02、R03 | SDK 连接关闭、请求超时均保留未知结果及对应原因，明确拒绝仍记失败，未重放。普通本地返回在 SDK 转块前固定结果，单纯转换异常保留执行成功，函数抛错、显式错误块、生成器异常及中止分类正确。 |
| R04、R05 | 旧运行终态确认后解绑权限回调并取消周期复核。同会话新追问正常收到结束事件，在途撤权仍生效。第 4、6 笔写入失败时，第 5 笔继承缺口及输入 4、输出 2。 |
| R06 | 在途与最终写均按共同期限结束等待，关闭时没有重复提交终态。内存 SQLite 延迟查询 1.3 秒，两个场景分别约 1.01、1.00 秒结束等待，驱动约 1.30 秒释放连接。清理期间仍短暂占用连接，之后任务归零，连接可复用。 |
| R07 | 默认 `AgentServer` 日志配置下直接解析 stderr，契约变化、就绪、离线、诊断和恢复共 5 条 JSON 记录，无重复和私有标记。 |
| R08、R09 | 受限记录可区分索引、检索命中、裁减后实际提供的候选、主说明读取和页面发送。默认与自定义摘要请求对照通过，自定义提示词的业务版本与模板说明版本分别保留。 |
| R10 | 非法用量尾帧不再导致完整回答交付失败，合法列保留并参与预算。 |
| E01、E02、I06 | 核对实施方在 `e72d16a` 的 SQLite 和 PostgreSQL 各一次 `PASS committed` 专项记录及[新增断言](../../backend/tests/support/restart_observation.py#L57)。[强退前](../../backend/tests/check_restart.py#L374)及[两次重启后](../../backend/tests/check_restart.py#L461)对照成功终态、空私有原因、观测收尾、模型步骤标识及提示词来源与版本。原缺口已补齐。 |

其余已通过项沿用前轮有效证据。本轮未重跑真实 PostgreSQL、MCP 联调、浏览器、双端脚本及全量离线测试。

### 第 2 轮 · R01 修复交接

2026-12-22，基于 `e72d16a` 的未提交工作区。同步直连工具在锁内完成最后一次作用域和截止时间检查，确认放行后登记派发，通过 `loop.call_soon_threadsafe` 将派发通知排入事件循环。工作线程随即调用业务函数，中间不再同步输出日志或再次拒发。其他调用路径保留原有通知方式。

仅运行 `backend/tests/framework/test_direct.py` 中以下三个用例，3 项及 4 个子测试通过。出现已有 Nacos SDK 的 Pydantic 弃用警告。受影响的三个代码和测试文件通过 `git diff --check`。

| 定向用例 | 结果 |
|---|---|
| `test_sync_worker_cannot_resume_execution_after_timeout_or_stop` | 放行前超时或停止，函数执行 0 次，无派发日志，审计为 `not_sent / not_executed`，原因分别为 `timeout`、`cancelled`。 |
| `test_sync_dispatch_log_cannot_delay_function_entry` | 派发日志等待函数进入时，函数仍能执行 1 次并正常返回，派发通知与审计按调用号一一对应，结果为 `dispatched / success`。 |
| `test_blocking_sdk_stop_and_deadline` | 进入函数后超时或停止，执行 1 次，派发日志 1 条，审计为 `dispatched / unknown`。迟到返回不改变审计或事件。 |

### 第 3 轮 · R01 最终复验

- 比较基准与交付版本　目标分支 `main` 与共同祖先仍为 `b7e486a`。仅复核 `e72d16a` 之后 R01 的两处实现和对应的 `test_direct.py` 改动。复验通过后按用户要求提交为 `a7c22b6`。
- 检查范围与证据　仅运行上方 R01 修复交接的三个用例，3 项及 4 个子测试通过。放行前超时或停止，执行次数与派发日志均为 0，审计为 `not_sent / not_executed`。进入函数后超时或停止，执行和派发各 1 次，审计为 `dispatched / unknown`，迟到返回未改写结果。
- 原反例复验　从 HTTP 入口将同步工具超时设为 100 ms，仅延迟派发日志的标准错误写入 400 ms。函数实际进入 1 次，同号派发日志 1 条，审计为 `dispatched / success`。日志写入不再阻塞工作线程进入函数。
- 结论与依据　R01 已通过，C04、I04 的剩余场景通过。其余结论与证据沿用第 2 轮，不扩大验证范围。正式评审通过。
