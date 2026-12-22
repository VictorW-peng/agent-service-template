# 04: Agent 自主检索与业务主动检索

Status: done

Blocked by: 03 自动检索与模型输入

## 交付目标

助手取得报警代码后能发现并调用统一检索工具。业务代码也能主动查手册，读取获准结果，并通过一次选材回调决定哪些片段供模型使用。

## 分工与接口

04 实施者复用 03 的运行记录，接入能力发现、业务调用和模型调用。只在自主或组合模式且存在可读范围时提供 `search_knowledge` 候选。向 06 提供按步骤记录的补查结果和必查状态。验收以实收请求和工具进度为准，无需等待 05 的公开引用。

**规格依据**　[故事 8、11–15、17](../spec.md#user-stories) · [决策 2](../spec.md#2-运行策略和三个检索入口) · [决策 3](../spec.md#3-当前访问范围) · [决策 5](../spec.md#5-知识引用和后续对话) · [验收清单](../spec.md#验收清单)

**设计依据**　[业务接口](../design.md#4-业务接口) · [本轮状态](../design.md#1-本轮状态) · [三个入口与运行观测](../design.md#2-三个入口与运行观测) · [实际模型输入](../design.md#3-实际模型输入) · [内部约束与专项](../design.md#3-内部约束与专项)

## 验收

- [x] **B02 发现与选库**　先浏览再发现工具，浏览期间没有 WeKnora 请求。只有该工具时也能发现。省略选库使用本次获准范围，指定子集只查该子集。空选、越权选库、同名遮蔽、伪造调用和额外身份参数均不能扩大权限。
- [x] **B03 三路检索**　同一运行先预查规范，再由业务按报警代码查手册，最后由 Agent 补查。对照三次出站范围、返回来源和后续模型请求，验证相同片段共用编号，未选且未由其他入口提供的片段不进入模型。
- [x] **B03 业务选材**　不传回调或返回空选时只向业务代码返回本批只读结果。选择本批编号后从下一步生效。非法编号或回调异常不部分提交，运行结束后不能继续查询。
- [x] **B04 多步输入**　在小窗口下重复命中和补查，检查必查优先、同优先级新补查优先、去重及计量。模型只能使用实际送达的候选，SDK 工具回执仅包含安全状态与数量。
- [x] **C02 补查与撤权**　发现后缩小权限再调用，按派发时的权限重新核验。已使用的范围失效后停止交付，迟到结果不得进入工具历史、压缩、回读或下次运行。
- [x] **预算与审计**　区分业务与模型发起方。每次逻辑调用只记一笔，发现只做观测。核对拒绝、审计预写失败、模型用量尾包触达预算、停止和已发出但结果未知的场景，未获准不派发，未知结果不自动重放。

## 验收记录

本单受测代码见 `68cd10e`。

2026-12-23，Windows PowerShell，在工单工作树的 `backend/` 使用主仓虚拟环境运行以下命令。基线包含 03 和 05。23 项通过，其中本工单 17 项。两个 HTTP 边界均为离线模拟，未连接真实服务。

```powershell
../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short --show-capture=no --disable-warnings tests/framework/test_knowledge_agentic.py tests/framework/test_knowledge_auto.py::test_prequery_once_before_first_inference_even_with_discovery tests/framework/test_knowledge_auto.py::test_numbered_chunks_deduplicate_before_limits_and_reject_conflicting_text tests/framework/test_capability_discovery.py::test_find_by_intent_and_switch_candidates_without_cross_grant tests/framework/fast/test_imports.py::ImportPolicy::test_repository tests/framework/test_knowledge_delivery.py::test_later_model_step_cannot_cite_evidence_lost_to_window tests/framework/test_knowledge_delivery.py::test_mixed_scope_preserves_business_tool_and_callback_failure_discards_citations
```

- **B02**　`test_browsing_only_knowledge_does_not_search_or_activate_it` 核对仅有检索工具时先浏览再发现，不出站、不产生工具审计。缩权用例核对目录和模型工具只列当前可读库。伪造调用、空选、越界、身份参数、同名本地或静态 MCP、改写原始参数和 ToolChoice 禁用均未派发。
- **B03 三路检索**　`test_combined_search_shares_numbers_and_selects_only_on_next_request` 对照预查两库、业务查手册、模型补查手册的四次 HTTP 请求和三笔工具审计。三步送达编号依次为 `[1]`、`[1, 2]`、`[1, 4, 2]`。重复手册片段沿用 2 号，3 号未选，最终只交付 2 和 4 的真实出处。
- **B03 业务选材**　`test_business_limits_immutable_batches_atomic_selection_and_lifetime` 核对只读值、单段与合计字符限制、无回调及空选、混入旧编号、布尔值、回调中途异常、超长或越界输入及结束后拒绝调用。关闭时返回 disabled。
- **B04**　`test_small_window_prefers_required_and_recent_hits_without_repeating_arguments` 在 3000 Token 窗口预留 1000，按实收请求检查必查优先、补查优先、去重、超量裁剪和检索参数隔离。派发用例核对 SDK 回执仅有数量与状态，公开进度没有原始增量。
- **C02**　`test_dispatch_uses_current_scope_with_safe_model_receipt_and_progress` 核对整库缩到单文件后出站只带文件 ID。`test_late_result_is_unknown_never_replayed_or_recalled` 在派发后撤权或停止，迟到片段未进入任何模型请求、事件、快照和下一轮。失败运行不保存追问起点，未产生可供压缩或回读的片段。必查库无权与权限核验异常分别提示，均无发现入口或请求。
- **预算与审计**　`test_no_dispatch_on_prewrite_failure_or_budget_tail` 核对审计不可写与用量尾包达到限制时只记录一笔未发出。停止及撤权后无可用结果的派发记为 unknown，未自动重放。三路和拒绝用例核对发起方、调用标识及工具进度。

## 后续工单接口

06 沿用 `RunKnowledge.successful`、`outcomes` 及 05 的 `step`、`available`。业务和模型补查共用上述记录。知识工具进度的来源为 `knowledge`，回执按回复和调用 ID 加入 `Attempt.internal_calls`，保存时成对排除。仅发现不会登记在用授权。
