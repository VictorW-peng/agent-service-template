# 06: 工具、终态与异常恢复

Status: done

Blocked by: [02 长回答与分阶段超时](02-long-answer-timeouts.md)、[04 实时出字与断线续接](04-live-answers.md)

## 交付目标

正文已经可读时，用户仍能依据运行状态和正确归属的工具结果判断业务是否完成。停止、超时、提交确认丢失或服务重启后，仍能从可靠的对话上下文继续追问。

**协作约定**　分别在正文已展示、保存尚未确认和业务步骤尚未完成时触发异常，核对运行结果和下一次追问的起点。保留原始运行、业务上下文和全部历史重试能力，不改变工具权限与业务幂等责任。

**规格依据**　[用户故事 10、11、12、14、15、16、17、18](../spec.md#user-stories) · [验收 08、09、10、11](../spec.md#验收清单)

**设计依据**　[1. 运行接收与保存](../design.md#1-运行接收与保存) · [订阅协议](../design.md#订阅协议) · [3. 终态、异常与恢复](../design.md#3-终态异常与恢复) · [4. 模型请求和分阶段超时](../design.md#4-模型请求和分阶段超时) · [5. 网页归并与绘制](../design.md#5-网页归并与绘制)

## 验收

- [x] 交错正文、同名工具、复用标识和业务主动调用。工具先提交再展示，实时、重连和最终详情的回复顺序、工具调用发起方、来源及公开结果一致。旧记录正确配对，私有内容不外泄。
- [x] 暂停必要的保存后处理，分别放行、拒绝和模拟可选步骤失败。正文仍可读，只有有效回复、SDK 状态和必要步骤均确认成功才推进追问起点。核对下一轮实际模型输入。
- [x] 在已有未保存正文时分别停止、截断、触发模型空闲和整体时限。放行写入后立即核对终态、末段和上下文。已提交停止优先，迟到停止不影响后续运行。
- [x] 分别模拟受理、正文提交和终态提交后回执丢失。核对已有记录后再决定是否补写，无重复输入、正文、终态、工具或业务步骤。确定的写入故障不能误报成功或无限重试。
- [x] 保留四个既有重启场景，补测首批已确认、下一批仅预览且 SDK 尚未保存时强制退出。连续重启后已保存部分完整，未确认运行转为中断，已提交终态不变，未保存末段允许丢失。
- [x] 离线验证后在专用库复测恢复。复跑旧轮重试和重新生成，核对原始运行、直接重试来源、业务对象及实际续问起点。检查运行关闭后没有残留任务或订阅。

**验证记录**　版本 `58c9c93` 和 `700c693`。在 backend 运行 `uv run --locked python tests/check_restart.py`，再将 `POSTGRESQL_DATABASE_URL` 指向已迁移的本机专用库，运行 `uv run --locked python tests/check_restart.py --postgres`。两组均通过 accepted、partial、preview、sdk-saved、committed 五个窗口，各重启两次。preview 中确认第一批 prefix 可查询、第二批 unconfirmed 只有预览，恢复后仅保留 prefix，未重派输入或归档。修复业务钩子吞取消后仍被判成功的问题。

在 backend 中设置 `PYTHONPATH=tests`，执行下列命令。首轮 116 项通过，强化断言再测 3 项通过。覆盖工具和正文丢失回执后不重复执行、同名及复用标识、主动调用与私有数据隔离、停止和超时排空、必要步骤失败与可选通知失败、实际追问输入、历史重试与关闭。

```powershell
uv run --locked python -m unittest framework.test_runtime framework.test_store framework.test_runs framework.test_agent_service framework.test_committed_stream framework.test_live_stream framework.test_stream_calls framework.test_tool_boundary framework.test_archive framework.test_timeouts framework.test_business_context framework.test_mcp_acceptance.AcceptanceTests.test_business_summary_is_the_only_public_mcp_result framework.test_mcp_acceptance.AcceptanceTests.test_live_and_resumed_tool_results_survive_lost_receipts_without_reexecution
uv run --locked python -m unittest framework.test_archive.ArchiveTests.test_saved_answer_waits_for_archive_but_survives_optional_notification_failure framework.test_committed_stream.CommittedStreamTests.test_close_cancels_outage_retry_and_stops_production framework.test_mcp_acceptance.AcceptanceTests.test_live_and_resumed_tool_results_survive_lost_receipts_without_reexecution
```
