# 03 原登录复核、受限输出与旧确认

Status: done

Blocked by: 无。直接使用模拟 AccessPolicy。

## 交付目标

验证[规格 A3、A4](../spec.md#testing-decisions)和[运行边界](../design.md#运行和工具)。按原登录管理在途工作，继续按应用和成员管理本人历史。

## 分工与接口

运行负责人独占 `backend/tests/framework/test_foundation_runtime.py`。先用失败用例定位，按需改 `backend/app/framework/runtime/{runs,events,run_access,output,operations}.py`。复用现有定时复核、失效通知、结果复核和确认冲突处理。既有 [TestAccess](../../../backend/tests/support/access.py) 按成员生成引用，本单在局部替身区分同一成员的 A、B、重登 A2 和另一成员 C。用事件屏障协调，不依赖长时间休眠。

## 验收

- [x] A、B 分别提问并订阅各自会话，暂停在派发前，退出 A 后推进复核。A 的订阅关闭且不再派发，B 继续。换成 C 后直访 A 的详情、事件、重试、停止、删除和决定均拒绝。A2 可看本人既往回答。
- [x] A 在第 0 小时、B 在第 2 小时登录。第 71 小时 A 断线补读，到第 72 小时 A 运行、订阅结束，B 仍有效。停用后全部失效，再启用不能复活旧登录。撤助手准入拒绝历史和订阅，其他业务不受影响。核验超时停止受影响任务，无自动恢复。
- [x] 同成员保留两条独立任务，仅撤台账权。分别在发包前、源端返回前和受限正文交付前撤权。依次验证零派发、迟到结果不进入模型、未交付正文不出现在预览或事件补读及详情，无关任务继续。本人可读已交付内容，重新取数被拒，`reuse` 缩权丢弃受限快照，复核异常停止。
- [x] 仅测试中装入需确认的写工具。同次登录重连可决定一次。A 退出、A2 在定时复核前提交旧确认，即使带新标记也不能消费或执行。另测已同意后派发前撤权，模拟源端零写入，审计能区分决定与未发出。保留同次重复决定幂等及他人访问隔离。

## 验证记录

2026-12-27，Windows，Agent 子模块 `main` 工作树，起点 `2d4d140`。新增 [运行用例](../../../backend/tests/framework/test_foundation_runtime.py)。仅用进程内 HTTP、临时 SQLite 测试夹具、模拟身份策略及模型传输。用事件屏障控制派发和交付，替身时钟推进至 71、72 小时，直接触发活动运行的 `BoundAccess.recheck()`，不等待真实到期。

### 先复现

- A 登出后，同一会话的 B 订阅收到 `access.closed`。A2 带自己的有效网页标记决定旧确认得到 200，停止旧运行得到 202。两者都应为 409。
- 撤权或核验异常后，迟到正文仍可在事件和详情读到。批次排队期间撤权也会落库。重建分支把失权的原回答和衍生回答交回模型。
- 连接恢复时仍能读到未落库的预览。将 SDK 保存块替换为未审核值后，详情覆盖了已复核的正文和工具输出。
- 修复过程中另用屏障停在派发被拒、终态尚未提交的窗口，复现同次登录重复同意误报冲突，改为仅查询已作出的决定。

### 逐项核验

| 验收 | 用例和结果 |
| --- | --- |
| 单退、换人、重登 | `test_one_logout_stops_only_its_dispatch_and_subscriptions` 与确认用例。A 不派发，B 只派发一次，B 订阅 A 的同一会话也能看到终态。C 直访均为 404，A2 能回看已交付回答。 |
| 原登录有效期和准入 | `test_admission_lifetime` 覆盖固定到期、停用再启用、撤应用准入、仅撤助手准入及单登录核验超时。B 于第 2 小时登录，A 到期不影响 B。撤助手准入后业务接口仍返回 200。恢复后原失败任务不重启。 |
| 受限结果 | `test_revoke_during_query`、`test_pending_preview_rechecked_when_joining_live_stream`、`test_protected_history_uses_reviewed_events_even_if_sdk_has_more` 和 `test_revoked_answers_are_readable_but_never_sent_back_to_model` 覆盖派发、结果、预览、批量落库、从头和按游标补读、SDK 覆盖、独立任务、历史回看、追问及两类重试。拒绝时工具未再发出，复用异常时没有模型请求。 |
| 写入与确认 | `test_confirmation_belongs_to_initiating_login` 覆盖同次决定幂等、不同登录冲突、确认后撤权。核对原确认仍待处理，失效后不执行。已同意但撤权时记录 `approved`，工具审计为 `not_sent / not_executed`，源端零写入。 |

在 `backend/` 执行以下命令。19 个本单用例和 10 个关联回归通过，合计 29 passed，1 warning，耗时 76.52 秒。所改运行层文件的 `git diff --check` 通过。只复核本单工作树的规范与规格，不代替正式评审。

```powershell
.\service.ps1 test -q -p no:cacheprovider --tb=short --disable-warnings --show-capture=no `
    tests/framework/test_foundation_runtime.py `
    tests/framework/test_confirmation_flow.py::test_owner_reconnect_race_and_private_history `
    tests/framework/test_history_access.py::test_revoked_scope_rebuilds_the_selected_branch_from_delivered_turns_only `
    tests/framework/test_history_access.py::test_old_delivery_survives_schema_and_rule_changes_without_granting_a_new_query `
    tests/framework/test_history_access.py::test_reuse_outage_blocks_model_and_follow_up_resumes_from_last_success `
    tests/framework/test_history_access.py::test_revoked_inflight_http_cannot_fill_either_stream_or_saved_history `
    tests/framework/test_committed_stream.py::CommittedStreamTests::test_revocation_disables_late_preview_replay_while_output_is_backpressured `
    tests/framework/test_committed_stream.py::CommittedStreamTests::test_lost_batch_ack_retries_frozen_source_and_publishes_once `
    tests/framework/test_live_stream.py::LiveStreamTests::test_continuous_previews_do_not_postpone_review_or_override_its_result `
    tests/framework/test_live_stream.py::LiveStreamTests::test_preview_before_commit_and_join_after_first_piece
```

### 范围

运行层复用既有登录与权限判定。受限事件只附内部布尔标记，公开 SSE 和详情字段保持原样。独立工具或数据范围产生的轮次及其衍生轮次在混合快照失效时整轮排除。沿用 ADR 0019 对同一来源运行、同一对象范围的已交付结论的既有处理。无台账名称、业务开关或登录引用写入事件。

本单未运行真实服务、外部数据库、真实模型、网页组合、整套离线测试或正式评审。01 和 02 的业务装配及跨仓联验由 05 与平台另验。

## 第一轮评审修复（2026-12-27，待复验）

Agent 内嵌 `main` 工作树，沿用上方基线。按[评审记录](../review.md)的 R01–R03 先复现再修复，仅改运行层 `events.py`、`runs.py`、`run_access.py` 和本单测试。沿用现有 HTTP 流中断、持久化格式和授权时限。

- [x] **R01** `test_r01_cancel_blocked_preview_for_both_logins`。两个登录订阅 A 的同一运行，在两个 ASGI `send` 均卡住未落库的预览时，分别撤数据权限、单退 A、让数据复核超时。修复前均有 B 收到迟到预览。现按正在交付的运行号中断受阻发送，三种情况下两端均未收到预览，历史没有未提交正文，B 准入有效且独立运行完成。原单退测试仍覆盖 B 空闲订阅接收终态。
- [x] **R02** `test_r02_structured_only_result_needs_reuse_even_without_answer_events`。在 `run.started` 后获取数据范围，仅交付结构化终稿。修复前拒绝复用后，追问及重试的重建输入均含旧终稿。现在重建时从本轮起点或成功分支的直接后继读取对应来源清单，清单缺失或含独立受限范围时跳过该轮。本人仍可回看，追问、重试和后续再次重建均不含旧终稿，无关轮次保留。
- [x] **R03** `test_r03_delivery_and_persistence_share_no_queue_budget`。同一登录两个对话，预算 450 毫秒，每个决定延迟 100 毫秒。修复前无订阅均通过，一个对话启用 live 后两者均失败。仅串行化知识范围登记，其他复核按原登录和原预算独立执行。两组现在均完成，另测数据复核真实超时，只终止依赖该数据的运行，预览和正文未发出。

在 `backend/` 运行以下两组，分别通过 38 项和 1 项，共 39 项。两次各有一条 Nacos 依赖的 Pydantic 弃用警告。运行层 `git diff --check` 通过。新增测试使用内存 SQLite、ASGI 和执行器替身。未连接真实服务、外部数据库或模型，平台另行复验及联验。

```powershell
.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no `
    tests/framework/test_foundation_runtime.py `
    tests/framework/fast/test_run_access.py `
    tests/framework/test_live_stream.py::LiveStreamTests::test_revocation_interrupts_a_blocked_http_send `
    tests/framework/test_live_stream.py::LiveStreamTests::test_continuous_previews_do_not_postpone_review_or_override_its_result `
    tests/framework/test_committed_stream.py::CommittedStreamTests::test_revocation_disables_late_preview_replay_while_output_is_backpressured `
    tests/framework/test_history_access.py::test_old_delivery_survives_schema_and_rule_changes_without_granting_a_new_query `
    tests/framework/test_history_access.py::test_revoked_scope_rebuilds_the_selected_branch_from_delivered_turns_only `
    tests/framework/test_history_access.py::test_reuse_outage_blocks_model_and_follow_up_resumes_from_last_success `
    tests/framework/test_history_access.py::test_revoked_inflight_http_cannot_fill_either_stream_or_saved_history
.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no `
    tests/framework/test_knowledge_auto.py::test_first_scope_timeout_cannot_block_other_libraries_or_periodic_rechecks
```
