# 07: 结构化终稿引用

Status: done

Blocked by: 06 必查知识库与强制依据

## 交付目标

业务系统在不改变原输出对象的前提下，分别取得风险等级和停机建议的出处。即使没有正文，也能从字段路径查到正确依据。

## 分工与接口

07 实施者只对启用检索并要求结构化终稿的运行包装内部输出，复用原生校验、纠错和同一回复回执。核对完整内部结果后交付原业务对象和独立引用。以 06 的必查与依据规则验收，不要求先完成原文跳转。

**规格依据**　[故事 18、20–22、24](../spec.md#user-stories) · [决策 4](../spec.md#4-必查知识库与回答交付) · [决策 5](../spec.md#5-知识引用和后续对话) · [验收清单](../spec.md#验收清单)

**设计依据**　[业务接口](../design.md#4-业务接口) · [对外交付](../design.md#2-对外交付) · [落库与迁移](../design.md#3-落库与迁移) · [必查、引用核验与交付时机](../design.md#4-必查引用核验与交付时机) · [历史、原文与长期记忆](../design.md#5-历史原文与长期记忆)

## 验收

- [x] **D05 纯对象**　生成正文为空的合规报告，分别关联风险等级与停机建议。在最终序列化对象上逐级解析 JSON Pointer，验证同一出处可关联多个字段，运行详情与会话快照一致。
- [x] **D05 路径和编号**　覆盖转义字段名、数组下标、字段不存在、越界、未送达编号及缺失指定字段依据。辅助模式去除无效关联并提示。强制模式至少有一个有效字段关联且逐个覆盖指定字段，正文引用不能替代字段依据。
- [x] **D02、D05 纠错与失败**　必查未满足时拒绝依赖该库的对象。格式或依据可纠正时沿用既有迭代和预算。回执不符、耗尽纠错机会或无法提供合法对象时运行失败，说明文字不能代替终稿。
- [x] **D05 回调与提交**　检查结果回调只收到原业务对象、已交付正文与只读出处。必要回调失败、保存失败、停止或中断时没有正式对象和引用，原追问起点不变。
- [x] **E01 历史兼容**　重启并追问纯对象报告，确认成功状态和公开结果中没有私有包装、内部工具对或未交付草稿。关闭知识检索后，原结构化输出类型及校验行为保持兼容。

## 验收记录

本单受测代码见 `b2c404a`。

2026-12-23，`codex/kr-07` 合入 `codex/knowledge-retrieval` 的 `64cc5fc` 后，在 Windows 工作树 `backend/` 使用主仓虚拟环境分批运行 24 项关联测试，全部通过。模型和 WeKnora 在 HTTP 边界模拟，保留 AgentScope 执行、SQLite 存储及重启。未连接真实服务。

- **D05 纯对象**　`test_knowledge_structured.py::test_pure_report_merges_paths_and_preserves_original_object` 核对正文为空，风险和建议共享 1 号出处，建议还引用 2 号。重复编号去重，回调收到原对象和只读引用，详情与快照一致。
- **D05 路径和编号**　同模块 `test_assist_removes_only_invalid_field_links_on_serialized_result` 和 `test_required_evidence_can_be_corrected_within_same_run` 覆盖数组与转义、非法路径、越界、未送达编号、布尔值、额外字段和指定字段缺失。辅助模式去掉无效关联并提示，强制模式一次预查、两次推理后只交付纠正稿。另复验 `test_knowledge_delivery.py` 的正文出处与回调。
- **D02、D05 纠错与失败**　`test_exhausted_corrections_do_not_substitute_prose_for_required_object` 验证必查超时或缺少字段依据时，有正文引用也不能报成功。回执试验仅调换 SDK 保存的引用顺序，运行失败且不触发归档。自定义序列化返回空值后能纠正，Token 预算耗尽时不追加请求。`test_knowledge_auto.py` 压缩纠错用例核对原对象的默认值字段可以引用，摘要无临时资料且预查不重复。
- **D05 回调与提交**　`test_failed_delivery_never_replaces_last_report` 验证合规的同一步正文与对象一起交付。SDK 状态保存失败、归档失败和回调中停止时均无正式对象及引用，追问起点保留。复验 `test_structured_results.py` 的中断清理候选和 `test_store.py` 的重复恢复无引用。
- **E01 历史兼容**　`test_restart_exposes_only_corrected_business_object_and_historical_sources` 先用有引用的正文和不合规字段提交，再纠正为纯对象。检查成功状态、公开会话、SSE 和重启后的模型请求，无原始片段、草稿、内部工具及私有包装。追问带原对象和原运行出处。复验关闭检索时的纯对象和原参数严格纠错，以及 `fast/test_imports.py` 的仓库依赖检查。

**组合验证**　集成分支 `a4a4e21` 与 `b2c404a` 的 `backend/` 差异为空。在 07 工作树运行 `test_extensions.py`、三路检索 `test_combined_search_shares_numbers_and_selects_only_on_next_request`、强制交付 `test_strict_only_accepts_final_answer_after_last_investigation`、`test_visibility_during_verification`、压缩回读 `test_compression_and_readback_keep_only_public_knowledge_and_regular_tools` 和记忆隔离 `test_private_temp_messages_stay_out_of_real_memory_in_all_modes`。14 项和 6 个子用例通过，Nacos 依赖发出 1 条 Pydantic 弃用警告。
