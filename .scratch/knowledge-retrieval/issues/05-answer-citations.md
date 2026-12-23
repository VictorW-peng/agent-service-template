# 05: 正文引用与持久化

Status: done

Blocked by: 03 自动检索与模型输入

## 交付目标

用户能从流式回答的编号找到实际采用的文档和片段。运行详情、会话快照和重启后重读展示同一份正文与出处，不会把未采用的检索结果列为依据。

## 分工与接口

05 实施者用 03 的自动预查完成辅助模式引用交付，负责交付值、数据库迁移和查询投影。向 06 提供正文进入输出队列前的核验位置，向 07 提供字段关联的引用格式，向 08 提供按归属读取的私有来源定位信息。保留普通业务工具原有展示。

**规格依据**　[故事 9、13、15、17、21、24](../spec.md#user-stories) · [决策 4](../spec.md#4-必查知识库与回答交付) · [决策 5](../spec.md#5-知识引用和后续对话) · [验收清单](../spec.md#验收清单)

**设计依据**　[本轮状态](../design.md#1-本轮状态) · [对外交付](../design.md#2-对外交付) · [落库与迁移](../design.md#3-落库与迁移) · [必查、引用核验与交付时机](../design.md#4-必查引用核验与交付时机) · [历史、原文与长期记忆](../design.md#5-历史原文与长期记忆) · [内部约束与专项](../design.md#3-内部约束与专项)

## 验收

- [x] **D04 正文与出处**　构造同一片段重复命中、同一编号被多处引用及未采用候选。对照正文、运行详情、会话快照与结果回调，编号不重排，只列被采用的获准来源。公开引用不含原文、外部直链或凭据。
- [x] **D03 辅助流式**　分段输出跨增量的编号。普通文字及时可见，合法编号完整保留。伪造或本步未送达的编号不成为出处，给出缺口提示。未命中的说明可以正常结束且引用为空。
- [x] **C01 来源核对**　上游混入越权片段时，运行详情、工具展示、引用和会话快照均无该标记。没有来源位置时不推测页码。
- [x] **D04 成功与失败**　在必要业务步骤失败、停止竞态、事务回滚或中断时，未交付正式引用，追问起点不变。成功时正文、引用、追问起点与结束事件一并确认。零引用也能识别已交付的版本。
- [x] **E01 已交付版本**　让 SDK 候选正文与已交付正文不同，重启并模拟短期增量不可用后重读。公开结果始终使用交付值，旧运行保持原有读取方式，删除会话同步清理该记录。
- [x] **存储专项**　分别记录 SQLite 同版重启、旧格式文件保护，以及获准 PostgreSQL 测试库从现有迁移版本升级、旧行兼容与回退条件的验证。已有知识交付记录时不得回退到直接公开 SDK 候选的读取逻辑。

## 验收记录

本单受测代码见 `964c864`。

2026-12-23，`codex/kr-05` 合并 `codex/knowledge-retrieval` 后完成。Windows 工作树 `backend/` 使用主仓虚拟环境，按改动分批运行下列 25 项离线测试，全部通过。使用真实 AgentScope 流程和临时 SQLite，在 HTTP 边界模拟模型与 WeKnora。另用已获准的 PostgreSQL 实例执行 1 项隔离迁移测试，通过。

- **D04 正文与出处**　`test_knowledge_delivery.py::test_only_used_sources_reach_callbacks_run_and_session` 在未采用 1 号、重复命中 2 号、正文按 3、2、2 引用时核对回调、详情和快照，均只列 2、3 号。检查页码、空路径和原文、链接、凭据标记。
- **D03 辅助流式**　同模块 `test_partial_markers_hold_only_the_number_and_reject_unsent_sources` 暂停模型，核对普通正文先到，断点处无半个编号，续传后对比 SSE 补读与详情。伪造、未选入、零、负数及前导零编号被省略并提示。`test_later_model_step_cannot_cite_evidence_lost_to_window` 对照两步实收请求，第二步因设备日志挤出资料后只保留上一步的引用。另回归 `test_knowledge_auto.py` 中窗口和压缩纠错两例。
- **C01、D04**　`test_mixed_scope_preserves_business_tool_and_callback_failure_discards_citations` 混入未授权文档，事件、工具、回调、详情和快照均无越权标记。普通工具结果保留，无位置时不补页码。回调抛错后正式引用为空，追问起点仍是前一次成功运行。`test_store.py` 的 `test_invalidated_success_rolls_back_state_output_and_terminal_event`、`test_committed_stop_wins_over_all_online_outcomes`、`test_committed_partial_output_survives_idempotent_recovery` 分别核对最终事务撤权回滚、停止竞态和中断恢复。另验证 `fast/test_runtime.py` 的成功提交参数与 `fast/test_imports.py` 的依赖方向。
- **E01、SQLite**　`test_restart_uses_delivery_even_without_citations_or_short_term_events` 让 SDK 输出伪造编号，删除测试库短期正文增量后用相同工作区重启。有效引用、未命中零引用和缺口提示保持一致，追问不含伪造编号，删会话后记录同步清理。`test_store.py::StoreTests::test_sdk_final_replaces_only_matching_block_and_list_uses_sdk_title` 和 `test_run_context_migration.py` 核对旧运行及迁移兼容。`test_sqlite_storage.py` 的 `test_shared_file_and_connection_settings` 和 `test_unrecognized_file_format_preserves_history` 核对格式 7、旧版 6 等不兼容文件原样保留。
- **PostgreSQL**　`test_store_migrations.py` 核对应用迁移头、DDL、降版与权限预检。另通过 `unittest` 单独运行 `framework.test_observation_postgres.ObservationMigrationTests.test_knowledge_upgrade_and_guarded_downgrade`，仅向该测试进程传入已获准连接。随机 schema 内执行 0007 至 0008 升级，旧行正文保留、新列为空。无交付记录可回退，重新升级并写入零引用交付值后回退被阻止，版本及正文不变。回滚事务后确认临时 schema 已不存在。未改动业务表，未连接真实 WeKnora。

## 后续工单接口

- **06**　`Attempt._receive` 在 `answer.delta` 进入队列前调用 `RunKnowledge.verify_text(reply, index, delta)`。每个模型请求在 `delivered(step, numbers)` 固定已送达的编号和出处，`blocks` 按模型步骤、回复和文本块记录正文、有效来源与无效标记。强制模式和必查未决时须在此处暂缓输出。SDK 完成后在 `AgentService.execute` 选择可交付块，再计算正文、引用与缺口。
- **07**　`RunKnowledge.citations()` 生成只读 `Citation` 元组。`paths` 为 JSON Pointer 元组，正文引用默认为空，`public()` 输出数组。按通过核验的字段合并编号和路径后，沿用 `delivery(answer, citations)` 和 `RunResult.citations`。
- **08**　`delivered_state` 在 `Retention.save` 前仅替换本轮助手文字，保留普通工具。可在此处及历史重建时增加带原运行标识的公开出处。按归属调用 `store.run_snapshot(rid)`，成功知识运行的视图含 `knowledge_delivery`，按 `citations[].number` 取公开文档和片段，按 `origins[str(number)]` 取私有 `instance`（规范化 base_url）和 `library_id`。`runtime/content.py` 的公开投影移除私有交付值。打开原文前由 08 复核当前实例、绑定和用户权限。
