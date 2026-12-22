# 02: 模型用量与资源追溯

Status: done

Blocked by: 01 运行观测与持久化

## 交付目标

研发人员可以逐次核对一次运行用了哪些模型、哪一版提示词、等待了多久、消耗了多少 Token。关闭预算时同样统计，缺报的用量不会被误认为零。

## 分工与接口

02 实施者把 01 的请求契约接到实际模型请求和流关闭处，按请求关联运行内序号、模型用途、来源及更新序号。实际发出时尽力保存一条在途记录，流结束后确认用量和耗时。在途、用量变化和关闭时的可选写入均由 01 限时管理，先更新内存计量。沿用首次有效响应的超时判断。历史压缩单独计时，计量只取模型返回的原始用量字段。向 06 提供运行内最新已知总量和每次真实发送前的预算检查位置。

用既有工具、可控模型和小上下文窗口独立验收，无需等待 03。按最外层传输的实收请求对照明细和汇总，避免遗漏测试支持或按需发现额外发出的请求。向 05、07 说明如何关联本次请求真正携带的 Skill 阅读页。

**规格依据**　[故事 3、4、5、6、7、8、9、25、26、28、29、31](../spec.md#user-stories) · [决策 1](../spec.md#1-模板自动采集普通用户沿用原有入口) · [决策 2](../spec.md#2-以实际模型请求为单位计量) · [决策 4](../spec.md#4-独立工具审计与故障处理) · [决策 5](../spec.md#5-追溯实际使用的资源) · [决策 7](../spec.md#7-保存恢复和删除) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.2 框架内部接口](../design.md#22-框架内部接口) · [3.3 状态与一致性](../design.md#33-状态与一致性) · [4.1 写入顺序和隔离](../design.md#41-写入顺序和隔离) · [5.2 模型适配器只在真实请求上计量](../design.md#52-模型适配器只在真实请求上计量) · [5.4 资源使用记录](../design.md#54-资源使用记录) · [8 内部约束与实施顺序](../design.md#8-内部约束与实施顺序)

## 验收

本单汇总 A04、B01、D01。结合 01 的日志、步骤故障与本单模型写入证据验证 A04。向 06 交接缺报、并发快照与中断证据，向 07 交接各阶段耗时。

- [x] **B01、I03 · 每次发送只计一次**　对比普通问答、分页列目录、按任务发现、必用工具、历史压缩、弃用摘要和终稿纠错。逐次核对模型实收。发现前后的推理分别计量，本地检索、容量试算、流片段、回复累计值和 SSE 补读均不重复入账。
- [x] **B02、I02 · 完整性**　覆盖无请求、全缺报、部分缺报、显式零、仅有总数、重复末帧及独立尾帧。并发提交时旧快照不得覆盖新汇总，旧请求的明细仍应保留。按字段更新累计快照，缺失不覆盖已知值，框架补零不当成上报。核对汇总和明细完整性分别记录。
- [x] **A02、I02 · 耗时与中断**　分别延迟有效正文、推理、工具增量及后续生成，核对首响应、请求总耗时和压缩耗时。空帧、心跳和用量帧不算首次进展。建流失败、取消、异常退出或重复关闭后，已知用量仍只计一次。仅淘汰候选或阅读页不产生压缩耗时。多批摘要按一次压缩和多次实际请求分别计时。
- [x] **D01 · 版本追溯**　在两次发送间更新业务要求，再单独更新业务数据。对照应用版本、模板基线、模型名与用途、可得版本、提示词来源和更新序号。没有版本时保留来源，不保存完整提示词。
- [x] **A04、I02 · 写入故障**　分别注入日志故障、明细抛错及持续慢写。覆盖在途、用量更新和流关闭。验证读流和必要交付不等待写库，任务限时回收，下一次可写快照保留已知总量并标记 `details_complete=false`。停止与撤权仍生效。另令必要终稿保存失败，运行不得误报成功。

## 验证记录

2026-12-22，Windows、Python 3.13.9、AgentScope 2.0.12、SQLite。实现版本 `42b373a` 基于 `0866ace`。从工作树 `backend/` 用主仓 `.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q` 运行关联离线测试。以下文件相对 `tests/framework/`。

- **B01、I03**　用 `test_model_observation.py`、`test_capability_discovery.py`、`test_context_readback.py`、`test_context_window.py`、`test_complete_budget.py` 对照 HTTP 实收、受限记录和 SSE 补读。普通流、必用工具、目录翻页与查找、回读、多批及弃用摘要、终稿纠错均逐次对应。摘要、无效终稿和纠正请求各一次，合计输入 9、输出 13。发现与回读按原调用键关联父模型，步骤不重复计量。
- **B02、I02**　超窗未发送为 `none`，缺报或只有总数为 `unknown`。独立尾帧、重复帧、部分字段、显式零、负数、布尔、字符串和浮点均按字段核对。三次请求含缺报的累计为输入 10、输出 4、`partial`。复用 01 在 `1345042` 的 `fast/test_observation.py` 和 `1a91015` 的 `test_store_observation.py` 的重复关闭、并发请求及乱序快照证据。
- **A02、I02**　`test_timeouts.py` 用延迟正文、推理、工具增量、心跳、空帧和独立用量帧核对首次进展及总耗时。建流失败、截断、取消和中间件放弃未消费迭代器均结算。中断用例初跑一次未在等待期内观察到流关闭，单独复验及模块复验均通过。多批摘要共享一次压缩，按各次请求独立保留耗时和用量。联跑另含 `test_local_skills.py::test_small_window_removes_read_pairs_only_and_allows_rereading_the_run_copy`、`fast/test_imports.py` 和下述控制台故障用例，首次合计 93 项、49 个子测试通过，1 项发现仅裁减候选后仍有压缩步骤。将计时移至近期历史核算完成且需要选批后，复验上述发现、窗口、预算与 Skill 模块的 `-k "optional_definition or oversized_history or without_net or summary_then or recent_target or small_window_removes or summary_failure"`，11 项通过。
- **D01**　必用工具前后更新要求、再仅更新业务数据，版本序号为 0、1、1。压缩期间另行更新要求，已组装请求仍对应原序号。核对应用清单、模板基线、模型名、用途、提示词来源和最终工具范围，资源记录中无提示词正文。当前 OpenAI 兼容接口没有可核实的部署版本，保留配置来源并使版本为空。
- **A04、I02**　`test_runs.py::RunTests::test_broken_observation_console_does_not_block_answer_delivery` 验证控制台失效。`test_model_observation.py` 在途、用量更新、流关闭分别抛错和持续慢写，另在慢写时停止及撤权，8 项通过。必要交付不等待写库，任务限时回收，后续汇总保留已知值并标记 `details_complete=false`。`test_structured_results.py::IncompleteRunTests::test_final_result_save_failure_skips_the_callback_and_delivery` 和 `test_generation.py::GenerationTests::test_debug_output_matches_discovery_and_tool_steps` 另跑 2 项通过，必要终稿写入失败未交付。

- **与 03 交叉复验**　在 `5141d2b` 已合入集成分支 `46d8fce`。复验 `test_required_tools_and_prompt_updates_follow_the_actual_requests`、`test_summary_then_structured_correction_stays_private_and_uses_own_ids`、`test_reused_sdk_call_id_in_one_reply_keeps_each_result_and_audit`、`test_multiple_calls_to_same_local_function_keep_each_result`、`test_pure_object_reply_completes_without_public_text`、`test_read_one_whole_record_now_and_on_followup_without_public_calls`、`test_browse_does_not_activate_and_guessed_package_is_denied`，7 项通过。两次同名工具复用模型返回的原始编号时，两个步骤分别对应各自父请求和审计号。终稿初稿在 SDK 预检被拒，实际进入内置工具的纠正调用关联到纠正请求。

## 接口交接

- 03、05 按 `attempt.model_parents[(reply_id, sdk_call_id)]` 关联父模型。05 在 `model_call(attempt, model_name, messages, tools)` 使用最终消息中的阅读页键，与成功读取的页映射核对。跳过摘要及已裁减页，单次请求的资源只随 `sent()` 入账，不使用累计的 `sent_selected`。
- 06 通过 `attempt.observation.check_budget()` 读取同一份内存累计，在 `RunToolBinding.on_model_call` 补前置检查。传输前的 `start_request` 已按次执行 `check_budget()`，包含绕过中间件的摘要，额度异常经 `Attempt.failure` 保留。07 可按 `step_id`、`parent_step_id`、`resources.model_call_seq` 核对压缩、发现、回读与模型步骤，以 `first_response_ms` 和 `duration_ms` 区分阶段。
