# 06 第六批验收修正 · 运行与审计

Status: done

基线为 Agent 内嵌 main 的 ec9c523。按[规格 A2、A3](../spec.md)与[运行和工具边界](../design.md#运行和工具)，复查全量验收中分配到本单的 21 项。仅用本地测试替身和隔离的 SQLite，不接外部服务。local_skills 和 skill_scripts 另单处理。

## 验收

- [x] 受限工具审计预写时撤权，派发为零，审计终态为 denied、not_sent、not_executed。并发取消不遗留 pending，不重试不确定的提交。
- [x] 追问、历史回读、预算与知识重启用例保留原断言，隔离工作区能完整运行。
- [x] 同一轮隐藏预查、压缩、重复工具调用的日志、观测与审计逐项匹配，沿用原时限。

## 复现

在 backend 用 service.ps1 test 逐节点串行执行。首次在仓内长 --basetemp 复现 19 项失败，另两项单跑通过。长路径下 SDK 在模型调用前的 get_toolkit → list_skills → _equip_partition 失败，工作区下还会追加会话编号、技能分区及临时副本名。短路径对照中 complete_budget、context_provenance、knowledge_required 各一项通过。诊断探针已移除。

## 定位与修正

- **工作区** 同一基线改用系统 TEMP 下独立短目录，原 21 项串行全过。保留重启时使用的原存储、权限与历史校验。Windows 全量验收也需预留 SDK 临时目录和 pytest 并发子目录的路径长度。本单没有改变 SDK 或生产工作区布局。
- **审计** 原失败显示工具已结束，审计仍为 pending。在台账测试中让取消分别落在错误处理和等待审计时，修复前普通撤权通过，双重取消复现相同的 pending。运行层现在只启动一次错误收尾，使用 asyncio.wait 等待该任务，在写入结算后继续传播取消。不增加派发、重试或超时，不改变正常调用、判权和审计内容。
- **观测** 原失败有三次工具审计，但缺少中间的工具步骤，并记录 observation.incomplete。SQLite 可选写入有独立锁等待上限。单进程未复现丢步，锁竞争为推断。仅在该完整关联用例复用现有 single_connection 测试选项，让独立写入排队，新增 details_complete 断言，保留全部关联、耗时和次数校验。

## 核验

在 backend 使用 `./service.ps1 test -q --tb=short -p no:cacheprovider --show-capture=no`，每组附带独立的 `--basetemp` 短路径和指定节点，不使用 xdist。下表每行省略 tests/ 前缀和参数后缀。

| 文件 | 节点 |
| --- | --- |
| business/test_foundation_ledger.py | test_revoke_after_audit_before_dispatch |
| framework/test_knowledge_required.py | test_unverified_text_never_becomes_restart_history |
| framework/test_complete_budget.py | test_previous_answer_readable_when_summary_overhead_exceeds_window |
| framework/test_context_provenance.py | test_recheck_each_delivered_page_for_followup_summary_and_retry、test_identical_prose_prefix_never_hides_required_field_after_offload、test_delivered_array_has_its_own_reference_and_exact_rows |
| framework/test_knowledge_structured.py | test_restart_exposes_only_corrected_business_object_and_historical_sources |
| framework/test_context_readback.py | test_restart_does_not_publish_interrupted_failed_or_stopped_fragments、test_smaller_window_offloads_unsummarizable_delivered_object_as_whole_rows、test_array_reference_empty_missing_and_malformed_ranges |
| framework/test_context_window.py | test_one_run_links_hidden_prequery_compression_and_repeated_calls |
| framework/test_knowledge_delivery.py | test_restart_uses_delivery_even_without_citations_or_short_term_events |
| framework/test_knowledge_history.py | test_restart_and_authorization_rebuild_explain_only_delivered_sources、test_regular_tool_arguments_cannot_carry_knowledge_into_later_turns |

修正后先跑台账撤权、context_window 及下列相邻回归，共 13 项通过。覆盖旧审计未确认不重放、停止后不写入、撤权结果不外泄和可选观测挂起时仍能中断。

- business/test_foundation_ledger.py::test_late_revoked_query_cannot_contaminate_concurrent_run
- framework/test_direct.py::DirectTests::test_missing_audit_confirmation_never_dispatches_or_replays
- framework/test_direct.py::DirectTests::test_stop_after_approved_preflight_blocks_the_write_even_during_cleanup
- framework/test_foundation_runtime.py::test_revoke_during_query
- framework/test_model_observation.py::test_stop_or_revocation_interrupts_a_stream_even_when_usage_write_hangs

补强双重取消确实送达的断言后，表中 21 个原节点及新增的双重取消场景共 22 项通过，用时 130.29 秒。两组各有一条 Nacos 依赖的 Pydantic 弃用警告。三处代码与测试的 git diff --check 通过。未跑全仓、高并发、外部数据库、真实模型或真实服务，平台另行验收。
