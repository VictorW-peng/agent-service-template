# 06: 必查知识库与强制依据

Status: done

Blocked by: 04 Agent 自主检索与业务主动检索、05 正文引用与持久化

## 交付目标

判断设备是否停机时，助手能区分普通库不可用、必查安全规范库未查成功和没有有效依据。强制依据模式下，用户先看到进度，核验通过后才看到结论。

## 分工与接口

06 实施者合并 04 的三路查询记录和 05 的正文交付规则。分别判定必查是否完成、引用是否有效。首版把本轮结论视为依赖所声明的必查库，不逐句推断业务依赖。向 07 提供同一套必查状态和按生成步骤核验编号的规则。

**规格依据**　[故事 13、17–21](../spec.md#user-stories) · [决策 2](../spec.md#2-运行策略和三个检索入口) · [决策 3](../spec.md#3-当前访问范围) · [决策 4](../spec.md#4-必查知识库与回答交付) · [决策 5](../spec.md#5-知识引用和后续对话) · [验收清单](../spec.md#验收清单)

**设计依据**　[业务接口](../design.md#4-业务接口) · [本轮状态](../design.md#1-本轮状态) · [对外交付](../design.md#2-对外交付) · [必查、引用核验与交付时机](../design.md#4-必查引用核验与交付时机) · [可观察行为](../design.md#2-可观察行为)

## 验收

- [x] **D02 多库与必查**　让维修案例命中，分别令普通库和必查规范库超时。前者保留有效结果并提示缺口，后者不交付停机结论。正常空结果满足已查询条件，但不能单独证明结论有依据。
- [x] **D02 自主补查**　自主模式未发起必查时无隐式预查，未决期间只见进度。补查成功后只放行新步骤生成的正文，不能补发早先结论。最终仍未满足时仅说明原因或追问。
- [x] **D03 核验前后**　用可暂停模型并行检查实时预览、已保存增量、断线补读、运行详情及会话快照。强制模式下核验前均无候选正文，核验后终答只出现一次。辅助且必查已满足时保持流式。
- [x] **D03、D04 有效依据**　分别提供有效编号、伪造编号、之后才送达的编号及未选片段。强制模式下无有效依据或有伪造标记时只交付原因或追问。多入口重复命中的同一片段只交付一条出处。
- [x] **C02、E01 异常交付**　在核验或交付期间撤权、停止或触发必要步骤失败。不得把异常包装为成功说明。检查重启后的公开结果和下一次模型输入，受抑制的草稿、未交付的编号和迟到结果均不可见，失败运行不推进追问起点。

## 验收记录

本单受测代码见 `23a91e7`。合入 08 后的复验版本为 `5c6c3c8`。

2026-12-23，Windows PowerShell，在工单工作树 `backend/` 使用主仓虚拟环境执行以下命令，22 项通过，其中本工单 16 项。使用真实 AgentScope 流程和临时 SQLite，在模型与 WeKnora 的 HTTP 边界模拟响应，未连接真实服务。

```powershell
../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short --show-capture=no --disable-warnings tests/framework/test_knowledge_required.py tests/framework/test_knowledge_agentic.py::test_unreadable_required_scope_has_no_discovery_and_explains_gap tests/framework/test_knowledge_agentic.py::test_combined_search_shares_numbers_and_selects_only_on_next_request tests/framework/test_knowledge_delivery.py::test_partial_markers_hold_only_the_number_and_reject_unsent_sources tests/framework/test_knowledge_delivery.py::test_later_model_step_cannot_cite_evidence_lost_to_window tests/framework/fast/test_imports.py::ImportPolicy::test_repository
```

- **D02 多库**　`test_required_search_is_independent_of_hits_and_ordinary_failures` 对照三次维修案例命中。普通手册超时保留案例出处，必查安全规范超时仅说明缺口，正常空结果允许辅助回答并提示未命中。另复验必查无权、权限核验异常两种提示。
- **D02 补查**　`test_agentic_required_search_releases_only_subsequent_steps` 记录四次模型请求发出时累计查询次数为 0、0、0、1。未查仅提示必查缺口，补查后只交付新步骤正文。两种模式均通过 `test_business_lookup_after_reasoning_cannot_validate_earlier_draft`，生成后才完成必查时请用户重新提问。
- **D03 时机**　`test_visibility_during_verification` 在编号跨增量时暂停模型。对照正在接收的 SSE、新建补读订阅、详情和快照。强制模式可见工具进度，未出现正文，辅助模式已能预览结论。恢复后两个订阅和普通 SSE 的已保存正文均恰好组成一次终答，详情和会话一致。
- **D03、D04 依据**　`test_strict_rejects_unverified_answer_as_a_whole` 核对业务未选片段、无效编号、未闭合编号、无引用、空结果共五例，事件、业务回调和详情只有说明，无正式出处。`test_strict_only_accepts_final_answer_after_last_investigation` 核对预查与补查重复命中、先写后送达的编号、终答未引用时不能借用调查草稿引用。另回归组合检索选材、跨增量编号和窗口挤出。
- **C02、E01 异常**　`test_unverified_text_never_becomes_restart_history` 依次覆盖暂停后撤权、停止和核验通过后必要回调失败。前两项不交付正文，后一项仅保留已公开的合规正文。三项均无正式引用，重启后快照和下一次模型输入无草稿、伪造编号及迟到正文，追问基于上一次成功运行。

合入 08 的 `9005173` 后，复验 `test_knowledge_required.py::test_unverified_text_never_becomes_restart_history` 和 `test_knowledge_history.py::test_current_checks_and_retry_use_fresh_grants_evidence_and_numbering`，共 4 项通过。核对历史出处保留原运行编号，当前必查和重试仍按本次授权独立编号，未交付正文不会进入追问。

## 后续工单接口

07 在结构化工具校验时使用 `RunKnowledge.step_ready` 判断本次生成开始时是否已满足必查，`required_met` 表示当前是否全部查过，`strict` 表示强制依据。`available` 按本步实际送达的字符串编号映射到整数编号和出处。不要从后续查询追认先前的字段。`finalize_text(reply, start, saved_text)` 仅筛选正文，返回已交付全文和仍须发送的部分，内部结构化工具不截断正文。纯对象的字段核验、引用合并和必要的纠错由 07 完成。

07 需同步调整 `tests/framework/test_knowledge_auto.py::test_compression_and_correction_never_run_an_extra_prequery_or_send_summary_evidence`。该用例启用了知识检索，模型模拟仍给 `structured_call` 传裸业务对象。接入外层后将错误和纠正两次参数按新契约包装，保留压缩、纠错、预查次数及实际送达编号的断言。
