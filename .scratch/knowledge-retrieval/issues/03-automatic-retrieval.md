# 03: 自动检索与模型输入

Status: done

Blocked by: 02 知识检索与权限控制

## 交付目标

工程师提问后，助手在首次推理前自动查阅获准的资料。业务方可补充已获准的设备信息、缩小本次选库或关闭检索。用户能分辨未命中、权限问题和服务故障。

## 分工与接口

03 实施者建立每次运行独享的检索记录。策略按部署、应用和本次运行依次收窄。向 04 提供同一查询、选材、复核和审计入口，向 05 提供编号、来源及每步真正送达模型的编号集合。自动检索先独立跑通，不依赖自主工具、终稿引用或记忆扩展。普通运行请求保持不变。

**规格依据**　[故事 1、8–10、13–15、17、26、19](../spec.md#user-stories) · [决策 2](../spec.md#2-运行策略和三个检索入口) · [决策 3](../spec.md#3-当前访问范围) · [决策 4](../spec.md#4-必查知识库与回答交付) · [决策 5](../spec.md#5-知识引用和后续对话) · [决策 6](../spec.md#6-长期记忆扩展) · [验收清单](../spec.md#验收清单)

**设计依据**　[业务接口](../design.md#4-业务接口) · [本轮状态](../design.md#1-本轮状态) · [绑定、授权和 WeKnora Adapter](../design.md#1-绑定授权和-weknora-adapter) · [三个入口与运行观测](../design.md#2-三个入口与运行观测) · [实际模型输入](../design.md#3-实际模型输入) · [历史、原文与长期记忆](../design.md#5-历史原文与长期记忆) · [内部约束与专项](../design.md#3-内部约束与专项)

## 验收

- [x] **B01 触发时机**　按时间核对检索和模型 HTTP 请求。默认用当前问题，可用已授权型号补充查询。仅自动或组合模式在首次业务推理前预查一次，估算、压缩、后续工具步骤和纠错不重复预查，不额外调用改写模型。本轮关闭后无请求。
- [x] **B04 编号与容量**　输入重复、冲突、过长和超量片段。相同片段编号稳定，冲突项不能改指旧编号。核对小窗口内实收请求的条数、单段及总长度、出处与输出预留，截短或放不下时明确提示。试算和摘要不登记送达。
- [x] **C01 来源与隔离**　对全库和限文件两人提问，核对出站范围。混入越权标记和文档内的工具指令，越权内容不进入模型、事件或回答，文档内容不改变工具权限。
- [x] **C02 使用中复核**　首次无权或核验异常时不发对应库请求。在派发后、送模型前和交付前撤权或令复核超时，受影响的运行及订阅停止交付，迟到响应不进入历史。在用范围不进入跨轮复用清单。
- [x] **D01 缺口提示**　分别模拟命中、未命中、拒绝、核验异常、超时与服务故障，检查用户实际收到的提示。普通文本未命中时可正常完成，其他获准来源仍可用。
- [x] **运行观测与留存**　按业务发起记录预查，审计预写失败不派发。受控进度不含检索词或片段。用唯一标记检查调试日志、审计、SDK 消息、摘要和卸载内容，临时片段仅出现于获准的本步请求。
- [x] **E02 组合回归**　03 与 09 中后合入的一方复用记忆工厂用例，交叉启停两个开关，检查实际模型请求中的临时片段不进入记忆。先合入的一方记录独立验证结果。

## 验收记录

本单受测代码见 `e3f8bfe`。

2026-12-23，`codex/kr-03` 已合并 `codex/knowledge-retrieval`，包含工单 02、09。Windows 工作树 `backend/` 复用主仓 Python，模拟 WeKnora 和模型 HTTP，保留 AgentScope 与临时 SQLite。以下关联测试 16 项通过，1 条警告。未连接真实服务。

```powershell
../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q tests/framework/test_knowledge_auto.py tests/framework/fast/test_imports.py::ImportPolicy::test_repository tests/framework/test_knowledge_search.py::test_trial_uses_only_the_callers_grant --tb=short --disable-warnings --show-capture=no
```

- **B01**　`test_prequery_once_before_first_inference_even_with_discovery` 记录两次模型 HTTP 请求前均只有一次检索。组合模式测试核对设备型号、业务选库与关闭本轮。声明测试覆盖应用关闭、仅自主、未知库、排除必查库和停用绑定。压缩纠错用例核对前后两轮各预查一次。
- **B04**　`test_numbered_chunks_deduplicate_before_limits_and_reject_conflicting_text` 检查相同前缀的冲突、重复、超量、页码和单段及合计长度。`test_window_prices_complete_rows_and_records_only_sent_numbers` 在 3000 Token 窗口预留 1000，分别仅送达 1 号、未送达任何编号，用户收到窗口提示。压缩请求没有登记送达。
- **C01**　`test_outbound_scope_and_untrusted_document_cannot_grant_tools` 比较两人实际出站的整库和限文件范围，越权标记未进入模型、事件或回答，文档内指令未获得工具。
- **C02**　撤权用例在派发后、模型返回时缩权或令复核异常，确认停止交付且快照没有迟到内容。实时订阅收到 `access.closed`。慢库首次核验与周期复核并行时，仅慢库报告异常。压缩用例检查复用清单为空。
- **D01**　`test_known_gaps_are_explained_even_when_the_model_omits_them` 核对拒绝、首次核验异常、未命中、超时和服务故障的模型输入、补读与用户回答。前两者不出站、不泄露库名。其他正常库仍可用。
- **运行观测与留存**　两库共用一笔业务审计，预写失败不派发。检索词和片段未进入进度、审计和调试输出。压缩纠错用例同时检查 SDK 成功快照、摘要请求及实际卸载片段。
- **E02**　`test_private_temp_messages_stay_out_of_real_memory_in_all_modes` 复用 `RecordingMemory`，交叉启停检索与记忆，四种组合均符合实收请求和中间件记录预期。

## 后续工单接口

- **04**　`attempt.knowledge` 关闭时为 `None`。启用后通过 `await attempt.knowledge.search(query, libraries=..., for_model=..., invocation=...)` 复用查询、授权、编号和审计。默认只返回本批结果，模型传 `knowledge.run.select_all` 和已有的模型调用 `Invocation`。不传调用对象则生成业务审计与进度。发现读取 `attempt.access.knowledge_scope(library_id, name)`，实际使用由查询入口登记。公开业务方法、输入和回调边界、业务返回的合计长度由 04 接入。只读值 `KnowledgeResult`、`Hit`、`Outcome` 和 `KnowledgeSource` 位于 `runtime/contracts.py`。
- **05、06**　`RunKnowledge.plan` 为解析后的策略，`selected[number].source` 提供来源，`sent[model_call_id]` 和 `current` 提供已送达编号。`successful` 保存成功查过的库名，`outcomes` 保存逐库最近状态。`notice()` 提供末尾缺口提示，当前在 `AgentService.execute` 确认回复后追加。05 接入交付值和引用核验时沿用此入口。06 修改结构化工具后同步调整本工单压缩纠错用例的内部终稿外层。
