# 评审记录

## 评审摘要

- 当前轮次　2 / 3，无追加轮次。
- 本次操作　2026-12-24 增量复审，仅复验 R01～R06 及关联的 E02 补证。
- 评审结论　**正式评审通过**。适用于 `feat/tool-operation-confirmation` 的 `568ebb3` 加本轮核对的 20 个未提交修复与测试文件。首次评审结论见历史。
- 未解决阻塞项　0 项。R01～R06 均已通过。
- 非阻塞建议　0 项。
- 必要验收　[规格清单](spec.md#验收清单) 25 / 25 通过。复用首次评审认可的 18 项，本轮确认 A06、B05、C05、D03、D04、E01 和 E02，无取消项。
- 下一步　按项目约定完成合入前验证和 `/doc-sync tool-operation-confirmation`，关闭规格并归档本记录。

## 问题记录

代码位置相对 `backend/app/framework/`，行号按 `568ebb3`。所有补充验证均使用隔离测试数据和模拟下游，计数指测试中的派发或接收次数。

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P0 | 已通过 | C05、[设计 §10](design.md#10-从请求到实际交接)、[ADR 0003](../../docs/adr/0003-nacos-sdk-subscriptions.md)。`agentscope/mcp_operations.py:46–49,51–73,85–87` 仅在等待前调用 `check_registration`。等待期间 Nacos 撤下绑定，注册中心仍可读但监听未通知，端点工具定义不变。 | 同意后只复核内存目录和用户权限。实测新增配置读取 0 次，仍签发 1 次、发送 1 次，审计为 `dispatched`。应用已撤下的写入仍可能到达源端。 | 用 `write_agent` 的 Nacos 夹具，在待决定时移除设备绑定，分别送达和省略监听通知。批准后必须重新确认有效绑定，撤下时零签发、零派发，审计 `not_sent`。保留未变绑定只写一次和队列顺序的对照。 |
| R02 | P1 | 已通过 | D03、[设计 §9 第 6 项](design.md#9-迁移部署和回退)。升级保留的旧运行有已派发、结果未知的工具审计，尚无操作标识或写入关联行。`db/operations.py:136–159` 只读新操作表，`runtime/operations.py:272–296` 将空结果当作首次办理。 | 重试同一低风险直写时，未核实旧操作即分配新编号。内存夹具显示未核实记录 0 条、查询 0 次、累计派发从 1 次变为 2 次，可能重复办理。 | 以 `WriteReconciliationTests` 构造旧格式审计，失败后重试，再以 PostgreSQL 0008 升 0009 的存量数据验证。旧写入风险无法排除时提示人工核实，零新增派发。保留已证明未发出、普通只读和另行提问对照。 |
| R03 | P1 | 已通过 | D03、[设计 §8.2](design.md#82-持久化布局)。同一工厂生成两个仅业务调用的直连函数，业务命名空间不同，模块名、限定名相同，均无可选版本。`runtime/operations.py:282–290` 和 `agentscope/tool_access.py:23–25,265–289` 用相同来源和版本匹配原回执规则。 | 报修丢响应后重试改调通知，通知适配器收到了报修的操作号。其 `not_sent` 结论被记到报修，放行了后续通知。原报修从未得到正确核实。 | 用两个工厂实例经 Agent API 重试，记录各自收到的查询号及写入次数。仅允许能唯一匹配原业务声明与版本的适配器核实。无法定位时保持未知，另一工具查询和写入均为零。 |
| R04 | P1 | 已通过 | D04、E01、I05、[设计 §11.3](design.md#113-进程中断与删除)。派发已预留、结算未提交，运行结束后先删除会话再重启。`db/store.py:136–151` 清除会话和运行，`db/operation_recovery.py:9–27` 恢复独立审计仍要求两者存在。 | 内存 SQLite 连续恢复两次，保留会话时为 `uncertain / unknown`，已清理时仍为 `uncertain / pending`。无迟到回执时审计一直显示尚在办理。 | 双库覆盖结算回滚、运行结束、物理清理、两次重启，确认原审计可独立判为结果未知，身份和决定保留。另验清理与迟到结算竞争，已有可信终态不被覆盖，不重建会话。 |
| R05 | P1 | 已通过 | B05、[设计 §7](design.md#7-任务-10-对接契约) 与 §8.3。需确认的读取已消费同意，结算未提交且运行结束。`db/operations.py:119–134` 仅对带操作标识的已消费请求处理未知结果，读取没有操作标识。 | 同一故障下写入历史显示 `unknown`，读取历史在运行失败后仍显示 `pending`，直至服务重启。已结束的运行看起来仍在执行该操作。 | 用 `ReadOnly` 确认调用注入结算失败，结束运行后立即读取运行详情和会话快照。保留同意，执行状态为未知。再验证迟到结算、重复恢复及未派发分支。 |
| R06 | P1 | 已通过 | A06、[设计 §10 封锁与反馈](design.md#10-从请求到实际交接)。模型调用没有结果筛选规则的本地写工具，用户拒绝。`agentscope/events.py:265–292` 把 SDK 的错误文本当工具输出，`runtime/content.py:94–102` 又允许从 SDK 块回填。 | 实测零写入，但 SSE 出现 `tool.output`，运行详情的 `output` 为“用户已拒绝本次操作。”。模型反馈被展示为未执行工具的返回值。未观察到原始参数泄露。 | 扩展 `test_model_rejection_is_explained_and_blocks_a_different_business_write`，核对模型能收到原因，公开确认历史保留拒绝，SSE 没有该次工具输出，详情和回放的 `output`、`output_status` 均为空。兼顾过期、受阻及未筛选正常流式结果。 |

## 评审历史

### 第 1 轮 · 首次评审

**比较基准与交付版本**　`main` 和共同祖先均为 `4743ae3`。核对 `git diff main...HEAD` 的 134 个文件、`git diff HEAD`、未跟踪文件及分支历史。评审开始时工作区干净。`568ebb3` 仅记录开发自审和补验，无既往正式评审。`git diff --check main...HEAD` 通过。

**检查范围**　对照[八项决策](spec.md#implementation-decisions)、[设计验收对应表](design.md#15-用户可观察行为与覆盖关系)、[ADR 0025](../../docs/adr/0025-tool-operation-confirmation.md)、[ADR 0026](../../docs/adr/0026-write-operation-identity.md)及既有结果、授权和审计约定。从模型和业务主动调用追到策略绑定、等待、决定、派发、回执、历史、删除与恢复。

| 验收归属 | 本轮认可 | 新增失败或待补证 |
|---|---|---|
| [01 工具声明](issues/01-tool-policies-and-results.md#验证记录) | A01、A03、A04、A05 | 无 |
| [02 运行控制](issues/02-run-confirmation-and-dispatch.md#验证记录) | A02、B01～B04、C01～C04、C06 | A06 对应 R06，B05 对应 R05，C05 的动态绑定撤下场景对应 R01 |
| [03 查重与恢复](issues/03-write-reconciliation-and-recovery.md#验证记录) | D01、D02 | D03 对应 R02、R03，D04、E01 对应 R04。E02 原有专项有效，需补 PostgreSQL 的旧审计重试和先删除再恢复场景 |
| [04 MCP 联调](issues/04-mcp-confirmed-writes.md#验证记录) | D05、J01 | 静态真实联调覆盖签发和回执。R01 涉及动态绑定复核，按 C05 计一次 |

**复用证据**　SQLite 格式 8、PostgreSQL 17.12 升级与八个中断窗口、JOINT-01.5 的 14 条调用审计及 4 笔独立模拟设备写入均有对应记录。本轮未重新连接 PostgreSQL、真实 MCP 或 Nacos。设计 I01～I06 已有验证记录，修复时重点补 I01 的旧数据、I02/I06 的动态绑定、I04 的派发及 I05 的恢复组合。

**本轮复验**　Windows 在 `backend/` 运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short`，指定下列节点，10 项通过。仅有 Nacos SDK 的既有 Pydantic 弃用警告。新增边界复现独立于这 10 项，使用同一环境的内存 SQLite、测试客户端、固定模型和模拟注册中心。各项实际结果见问题记录。

- `test_confirmation_flow` 的本人重连竞争、条件变化后重新确认，`test_local_operations` 的模型拒绝与后续写入限制。
- `test_operation_retries` 的报警换序与重新生成，`test_operation_recovery` 的终态重启与删除并发迟到回执。
- `test_mcp_operations` 的静态和 Nacos 正常批准，`test_confirmation_audit` 的确认与直写结算回滚。

**结论与依据**　R01～R06 尚未解决。开发自审记录中已覆盖的正常路径仍可复用，新增反例须按编号复验。本轮只新增评审记录，规格、设计、工单与实现保持原状。

### 第 1 轮修复交接 · 2026-12-24

**修复版本与范围**　以下六项均基于 `feat/tool-operation-confirmation` 的 `568ebb3`，修复位于当前未提交工作区。勾选表示实施方已验证，正式结论沿用首次评审结果，等待设计方复验。

- [x] **R01 · C05**　`agentscope/mcp_operations.py` 在等待确认后及签发后重新核对动态绑定。用 `test_nacos_approval_cannot_dispatch_a_withdrawn_binding` 模拟撤下绑定。监听送达或漏报均为零签发、零派发，签发期间撤下为一次签发、零派发，审计均为 `not_sent`。绑定不变时只派发一次。
- [x] **R02 · D03、E02**　`db/operations.py` 与 `runtime/operations.py` 在原运行重试链内检查升级前无法分类且可能已派发的审计。无法核实时提示人工处理，并阻止本轮后续写入。用 `test_write_reconciliation` 的两个 `test_legacy_*` 用例验证无新增派发、业务归档写入受阻，明确未发出、读取和另行提问不受影响。PostgreSQL 实测旧审计升级后仍被识别。
- [x] **R03 · D03**　`runtime/contracts.py`、`runtime/operations.py` 与 `agentscope/operations.py`、`agentscope/tool_access.py` 在匹配本地与直连回执时校验业务命名空间、注册状态、函数名及版本。`test_business_direct_factory_does_not_borrow_another_namespace_receipt` 覆盖同工厂函数和已注册的同名候选，其他工具查询与派发均为零，原操作保持未知。
- [x] **R04 · D04、E01、E02、I05**　`db/operation_recovery.py` 允许在原运行已物理清理后独立恢复审计。SQLite 和 PostgreSQL 均覆盖结算回滚、先删除再恢复两次及迟到回执竞争。无回执时为 `uncertain / unknown`，保留身份与决定，已有可信终态不被覆盖，会话未重建。
- [x] **R05 · B05**　`db/operations.py` 依据同意是否已消费处理未完成的读取。`test_uncommitted_confirmed_read_is_unknown_in_both_snapshots_before_restart` 验证运行完成和失败时，无需重启即可在运行详情与会话快照看到 `approved / unknown`。双库验证未消费的同意仍为 `not_sent`。
- [x] **R06 · A06**　`agentscope` 的工具和事件处理与 `runtime/content.py` 区分未执行原因和工具输出。拒绝、过期及后续受阻时，模型可收到原因，SSE 无这次调用的 `tool.output`，详情和回放的 `output`、`output_status` 均为空。正常未筛选流式结果仍可见。

**验证环境与方法**　Windows，Python 3.13，在 `backend/` 使用项目虚拟环境。以下为分组结果，存在重复执行的节点，未累加为全量统计。

- `./service.ps1 test -q -p no:cacheprovider --tb=short` 指定 `tests/framework/` 下的 `test_write_reconciliation.py`、`test_operation_retries.py`、`test_mcp_operations.py`、`test_operation_store.py`、`fast/test_imports.py`、`test_mcp_receipts.py`，85 项和 41 个子测试通过。模拟 Nacos 与 MCP，未重跑真实服务联调。
- 同一命令指定 `test_operation_recovery.py`、`test_confirmation_audit.py`，16 项通过。对 `test_local_operations.py`、`test_direct.py` 以 `-k "model_rejection or skipped_direct_operation or stopping_unfiltered or model_stream_settles"` 复跑，5 项通过。仅见 Nacos SDK 既有的 Pydantic 弃用警告。
- PostgreSQL 17.12 专用测试库，使用 `STORE_TEST_POSTGRESQL_URL` 和 `unittest` 按节点执行。`ObservationMigrationTests.test_upgrade_preserves_unverified_legacy_handoff` 在隔离 schema 内从 0008 升至 0009，验证后回滚并确认 schema 已移除。`OperationRecoveryTests` 的 `test_restart_after_purge_closes_rolled_back_settlement`、`test_purge_racing_late_receipt_preserves_only_matching_audits`、`test_read_approval_only_becomes_unknown_after_consumption` 使用隔离应用数据。以上 4 项均通过。

## Standards

修复差异的开发自审未发现强制约定违规。回执查找参数偏多，已复用 `BoundCall` 传递调用信息。导入检查另发现原 MCP 签发路径跨层引用超时实现，已复用运行控制层的 `hook` 并通过导入检查。

## Spec

开发自审发现两处遗漏。R02 识别旧审计后还须立即封锁本轮后续写入，R03 查找原声明时还须排除已注册的同名候选。均已补充实现和回归验证。

开发自审合计，Standards 1 项可维护性建议，涉及回执查找参数。Spec 2 项，风险较高的是旧操作未核实时仍可继续写入。上述问题均已处理，未增加正式评审轮次。

## 第 2 轮 · 增量复审 · 2026-12-24

**范围与版本**　沿用首次比较基准 `main` 和共同祖先 `4743ae3`。`git diff 568ebb3 HEAD` 为空，`git diff HEAD` 涉及 12 个框架文件和 8 个测试文件，另有本评审记录。`git diff --check HEAD` 通过。仅核对六项修复，规格、设计与工单未变。

| 编号 | 复验结论 | 核对结果 |
|---|---|---|
| R01 | 已通过 | 模拟 Nacos 在等待或签发期间撤下绑定。监听通知送达或漏报均无法派发，审计为 `not_sent`。 |
| R02 | 已通过 | 升级前可能已交接的旧记录阻止重试链继续写入，明确未发出、只读和新提问对照通过。 |
| R03 | 已通过 | 不同命名空间及已注册同名候选均未借用原回执，未核实时无新增派发。 |
| R04 | 已通过 | 清理会话后连续恢复两次，独立审计为 `uncertain / unknown`，保留原决定，迟到结算未重建会话。 |
| R05 | 已通过 | 已消费同意的读取结算失败后，运行与会话立即显示 `approved / unknown`。未消费分支仍为 `not_sent`。 |
| R06 | 已通过 | 拒绝、过期或受阻的原因可反馈给模型，未被公开为工具输出。核对了事件、详情和历史。 |

**复跑**　Windows，在 `backend/` 使用项目虚拟环境执行以下命令，21 项通过，77 项未选中，仅有 Nacos SDK 既有的 Pydantic 弃用警告。

```powershell
.\service.ps1 test -q -p no:cacheprovider --tb=short tests/framework/test_mcp_operations.py tests/framework/test_write_reconciliation.py tests/framework/test_operation_retries.py tests/framework/test_operation_recovery.py tests/framework/test_confirmation_audit.py tests/framework/test_local_operations.py tests/framework/test_direct.py -k "nacos_approval_cannot or test_legacy_handoff or test_legacy_unsent or business_direct_factory or restart_after_purge or purge_racing_late or read_approval_only or uncommitted_confirmed_read or model_rejection_is_explained or skipped_direct_operation or model_sees_safe_failure"
```

**复用证据**　核对第 1 轮修复交接中的 PostgreSQL 17.12 专库 4 项通过记录及对应断言，覆盖 0008 升 0009、清理后恢复、迟到结算竞争与确认读取，E02 补证充分。本轮未重跑真实 PostgreSQL、MCP 或 Nacos，未执行合入前完整离线测试。

**结论**　正式评审通过，阻塞项和必要验收缺口均为 0。规格关闭与归档另行执行。
