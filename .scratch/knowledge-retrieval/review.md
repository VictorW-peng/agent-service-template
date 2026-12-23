# 评审记录

## 评审摘要

- 当前轮次　已完成默认 3 / 3 轮和用户授权的额外专项复验 1 / 1 轮，合计 4 轮。
- 本次操作　专项复验 R08、R14 及直接对照。工单 10 继续暂缓，真实 WeKnora 联调不计为通过或取消。
- 评审结论　**正式评审通过**。适用版本为 `codex/knowledge-retrieval` 的 `2f4a68d` 加 2026-12-23 第 4 轮受审工作区。
- 未解决阻塞项　无。R01–R11、R13、R14 均已通过复验，P0、P1 均为 0。
- 非阻塞建议　R12 已采纳。零下标与成对反引号的正文保留用例通过。
- 必要验收　[规格验收清单](spec.md#验收清单)共 18 项，全部通过。D01–D03 经本轮专项复验通过，其他 15 项沿用有效证据。明确取消 0 项。
- 下一步　可进入 `/doc-sync knowledge-retrieval` 收尾。本轮未关闭规格。向 `main` 创建非纯文档 PR 前仍需按项目约定完成完整离线验证。

## 问题记录

下表代码位置相对 `backend/app/framework/`，状态按最近一次复验更新。R01–R12 保留首轮发现时的依据与 `844496f` 行号，R13、R14 分别使用第二、三轮受审工作区行号。R08 的后续反例见第 2、3 轮历史，R08、R14 的修复与复验结论见第 4 轮。

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P0 | 已通过 | 08 · E01，[ADR 0023](../../docs/adr/0023-knowledge-retrieval-and-citations.md#对历史与追问的影响)。`agentscope/service.py:96–111` 保留普通工具调用，`agentscope/context/readback.py:309–335` 只清理部分工具的参数。模型把本轮片段原句用作普通工具的查询参数，工具只返回 `OK`。 | 公开结果中没有该原句。随后撤销知识阅读权并关闭检索，普通工具仍可复用时，`runtime/runs.py:240–247` 恢复的历史把原句再次发给模型。 | 用 `Grants` 允许普通工具复用。预查后通过 `lookup(topic)` 查询，第二轮关闭检索并撤权。核对追问、重启及压缩的实际请求无私有标记，已公开的工具结果和回答仍可用。另测拒绝复用后重建历史。 |
| R02 | P1 | 已通过 | 03、09 · E02，设计第 194、198、230 行。`agentscope/service.py:177–179` 与 `agentscope/agent.py:97–100` 先运行记忆中间件，检索调用的参数和待核验正文在更晚的请求投影及保存阶段才清理。 | 自主检索时，`RecordingMemory` 收到原始查询词和未交付的工具前草稿。公开事件没有这些值。本例中临时检索结果正文没有进入记忆。 | 注册现有记录中间件，依次发现工具、携带草稿补查、生成有引用终答。检查每步委托前后的记录，不得含内部查询、受抑制草稿及临时片段。保留四种开关组合和普通业务工具用例。 |
| R03 | P1 | 已通过 | 04、07 · B02、B03、D05，设计第 165、188 行。`agentscope/model.py:269–297` 只固定调用身份，`agentscope/tools.py:143–149,236–238,406–427` 到 `on_acting` 才取得参数。业务 `on_reasoning` 委托返回后已能改写当前调用。 | 模型只给风险字段引用，中间件补上停机建议的引用后，报告仍成功且归档一次。另一次模型查询为 `A08`，实收请求变为 `A09`。 | 将现有 `test_acting_hook_cannot_supply_missing_field_evidence` 的改写时机提前到推理委托返回后。缺少必需引用的报告不得按补写值归档，改写后的检索词不得派发。保留原有执行阶段和合法参数对照。 |
| R04 | P1 | 已通过 | 06、07 · D02、D05，设计第 177、183–190 行。必查未决时第一步仅有草稿，业务主动查询在两次推理之间满足必查。`agentscope/service.py:324–350` 按 SDK 工具结果截取保存文本，业务补查没有该分隔。 | `knowledge/run.py:243–259` 用包含早期草稿的文本核对新步骤。第二步有合规正文和字段依据时错误报回答不完整，纯对象时成功却误附缺少依据的提示。 | 使用自主模式、必查安全库和强制报告。首次推理后仅补查一次，第二步分别返回带合法引用的正文及对象、仅带合法字段引用的对象。两者均应成功，且无早期草稿或虚假缺口。 |
| R05 | P1 | 已通过 | 05、06 · D03、D04，设计第 182–186 行。一次推理的合法 `[1]` 被一帧思考内容隔成两个正文块。`agentscope/events.py:204–214` 分配不同块序号，`knowledge/run.py:234–241` 为每块单独保存未闭合标记。 | 辅助模式交付 `answer].` 并报无效引用，强制模式拒绝整段合法正文。两种模式均丢失出处。 | 同次请求依次返回正文 `answer[1`、独立思考帧、正文 `].`。两种模式下应交付 `answer[1].` 和一条出处，思考内容不公开。不同推理步骤仍不得彼此补齐引用。 |
| R06 | P1 | 已通过 | 06、07 · D01、D05，设计第 164、177、188 行。自主模式要求必查库和结构化结果，首次阅读范围分别返回拒绝和核验异常。`knowledge/run.py:94–113,269–272` 记录缺口并拒绝对象，`agentscope/service.py:319–323` 在生成缺口说明前结束。 | 两次均未外查且正确失败，用户收到的却都是检查模型端点、凭据及工具支持的通用提示，无法区分无权和核验异常。 | 两种情况下均让模型重试提交无依据对象直至结束。SSE、详情和快照须给出相应的脱敏原因，均无终稿、正式引用或起点推进，不能透露未授权的库名。 |
| R07 | P1 | 已通过 | 02、05、08 · C03、D04，设计第 140 行。`knowledge/weknora.py:68–74` 只校验文本有效性，`runtime/contracts.py:71–86` 原样公开标题。当上游把文档地址用作标题时，即使有安全文件名也会优先采用地址。 | 未接入原文解析时，完整外部直链仍进入公开引用和下一轮历史。本次未访问该地址，不能据此判断外站是否允许匿名阅读。 | 分别把测试 URL 放入标题或备用文件名，覆盖有无安全名称。检查试查、模型实收出处、回调、详情、快照和追问无直链，只从重新鉴权的原文入口取得地址。 |
| R08 | P1 | 已通过 | 02、06 · D01、D02，设计第 158 行。`knowledge/weknora.py:119–138` 接受明确矛盾的响应。必查库返回成功、空数组，重排诊断却为 `outcome=ok` 且 `result_count=1`。`knowledge/run.py:174–175,230–232` 把它计入成功查询。 | 维修案例命中、安全规范响应异常时，仍交付只引用案例的结论，且提示未命中。 | 模拟上述双库响应，异常库应标明服务或协议异常，不能满足必查。对照真实空结果、诊断缺省和正常命中，保留其他库的有效结果。 |
| R09 | P1 | 已通过 | 02–04 · D01、业务结果与审计，设计第 108、166 行。`extensions.py:449–452` 过滤停用项但保留必查库，`knowledge/run.py:120–123,172–173,204–217` 在核权前返回绑定状态，未派发时又统一记为拒绝。 | 无权者主动查询停用的必查库，业务结果仍含逻辑名 `safety`。全部库停用时，自动预查在零次阅读判定、零次出站的情况下，公开进度和审计均报告权限拒绝。 | 覆盖全部停用、显式空选、停用必查及已失效绑定。不得派发，不得向未获准调用者返回库名。无授权判定时不能伪记拒绝。另验真正的拒绝和核验异常。 |
| R10 | P1 | 已通过 | 03、04 · 审计，[ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md) 第 63 行。`knowledge/weknora.py:113–118` 把读取回执时断连与 HTTP 错误统一为服务异常，`knowledge/run.py:204–210` 只将超时记为结果未知。 | 已派发后发生 `ReadError` 与已收到 HTTP 500 两者均记为 `dispatched / failed`，运维无法区分无回执和已知失败。 | 模拟接收端先记录请求再发生读错误，对照明确的 500 回执。前者应记为 `unknown`，后者记为 `failed`。每次只有一笔审计，不自动重放，用户只见脱敏故障信息。 |
| R11 | P1 | 已通过 | 03、04 · 预算，[业务指南](../../docs/business-agent.md) 第 477 行及 ADR 0024 第 29–35 行。`agentscope/service.py:173–176,365–405` 对交付回调沿用查询预算检查，`knowledge/run.py:180–182` 在创建调用记录前就抛出预算异常。 | 已获得完整答复，必要的 `after_result` 只做获准的归档复核。末次请求消耗 10，限额 11 时成功，限额 10 时回调进入后即失败，既无查询也无审计。 | 固定输入用量 6、输出 4，对照限额 11、10。允许已获准的必要归档查询及审计，不新增模型推理，仍须阻止达限后模型新提出的操作。 |
| R12 | P2 | 已采纳 | `knowledge/run.py:35–64` 将所有数字方括号视为引用，未区分代码与正文。 | 实测 `values[0]` 被改成 `values` 并提示引用无效。现有规格没有定义普通下标转义，暂不阻塞。 | 后续明确行内代码、数组下标与引用的书写约定，再增加普通下标与合法出处并存的示例。 |
| R13 | P1 | 已通过 | 05 · D03、D04，[设计第 182 行](design.md#4-必查引用核验与交付时机)。R12 改动后，辅助模式遇到单个未闭合反引号，`knowledge/run.py:46–60,75–86,273–281,362–363` 先按代码原样发送后续编号，结束时才检测到未闭合。 | 仅送达 1 号，未闭合反引号后的 `[99]` 在 SSE、详情、快照和回调中仍可见，末尾却声称已省略。若后面是合法 `[1]`，正文仍显示编号但正式出处为空。 | 仅送达 1 号，分帧发送下文两组输入。核对无效编号在公开前去掉，合法编号保留且有对应出处。对照成对反引号、零下标、无反引号、跨请求及强制模式。 |
| R14 | P1 | 已通过 | 05 · D03，[设计第 182 行](design.md#L182)。`knowledge/run.py:90–101` 在外层反引号内遇到不同长度的反引号，开始暂存所有后续文本。 | 辅助模式下，即使完全没有引用编号，实时预览和运行详情也会缺少已生成的后续文字，直到外层闭合或推理结束。 | 用下文代码块和普通说明分帧，在闭合前暂停。普通文字应及时可见。对照双引号、未确认的引用编号和强制核验模式。 |

R08 的诊断含义按设计选用的 [WeKnora v0.9.1 接口说明](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/04-api/01-api-overview.md)和[返回条数的赋值逻辑](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/application/service/session_knowledge_qa.go#L879-L886)核对。矛盾响应来自离线模拟，没有认定实际部署会发送该响应。

## 评审历史

### 第 1 轮 · 首次评审

- 2026-12-23，目标 `main` 和 `origin/main` 均为 `26f5399`，与 `codex/knowledge-retrieval` 的共同祖先为 `26f5399`。交付版本 `2f4a68d`。检查 `git diff main...HEAD` 和工作区，评审前 `git status --short` 与 `git diff HEAD` 均为空。`844496f..2f4a68d` 只更新规格和工单 10。此前记录为实施自审，没有正式评审历史。
- 对照[规格](spec.md)、[设计](design.md)、[外部知识库决策](../../docs/adr/0023-knowledge-retrieval-and-citations.md)及其引用的正文、工具结果、窗口、身份、发现和终稿规则，并核对 [ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md)。检查从启动、管理、运行绑定、模型和工具派发到 SSE、保存、重建与记忆的路径。工单 01–09 共 47 个勾选项，已核对其验收记录。实现仍由外部 WeKnora 承担知识库服务，未引入本地知识库。
- 本轮以 Windows 后端现有 Python 3.13.9 环境执行独立的进程内复现场景，复用 `with_model`、`ask`、`replay`、`audit_rows`、`RecordingMemory` 等测试辅助，保留真实 AgentScope 循环和临时 SQLite，模拟模型及 WeKnora HTTP。R01–R12 的实际值和对照条件见问题表。本轮未将临时实验写成仓库测试。`git diff --check main...HEAD` 通过。未重跑完整离线测试、真实 PostgreSQL 或 Linux 启动验证。
- 复用 01 在 Windows 及 Linux 的配置预检、05 的 SQLite 与获准 PostgreSQL 迁移记录。比较对应受测版本后，配置加载、监听预检及迁移实现无后续变化。07 的组合验证和 `844496f` 自审回归支持原场景，不能代替本轮新增组合场景。
- 结论为**评审未通过**。工单 10 的延期只适用于真实服务联调。R01–R11 都可离线复验。原工单的完成状态及规格勾选不代表本轮反例已解决。

#### 交付与证据对照

| 工单与受测版本 | 覆盖路径 | 本轮核对 |
|---|---|---|
| [01](issues/01-weknora-bindings.md#验收记录) `395f6ef` | 关闭、配置、目录及连接故障 | 沿用原有启动和管理证据。停用后的运行行为见 R09 |
| [02](issues/02-authorized-knowledge-search.md#验收记录) `947119a` | 双身份试查、限文件、异常与停用 | 补验 R07–R09 |
| [03](issues/03-automatic-retrieval.md#验收记录) `e3f8bfe` | 预查、模型窗口、复核、记忆组合、审计 | 预查与窗口原用例有效。补验 R01、R02、R09–R11 |
| [04](issues/04-agent-and-business-retrieval.md#验收记录) `68cd10e` | 发现、主动查询、多步选材、审计 | 补验 R02、R03、R09–R11 |
| [05](issues/05-answer-citations.md#验收记录) `964c864` | 正文、事务、重启与双库迁移 | 存储专项沿用。正文和来源补验 R05、R07 |
| [06](issues/06-required-knowledge-and-evidence.md#验收记录) `23a91e7`、`5c6c3c8` | 必查与强制依据、订阅与补读 | 补验 R04–R06、R08 |
| [07](issues/07-structured-result-citations.md#验收记录) `b2c404a`、`a4a4e21`、`844496f` | 纯对象、按字段核验、纠错、归档与失败 | 补验 R03、R04、R06、R11 |
| [08](issues/08-knowledge-history-and-originals.md#验收记录) `9005173`、`844496f` | 原文访问、历史恢复、压缩与重试 | 补验 R01、R07。保留原有同名换绑、重建和撤权证据 |
| [09](issues/09-application-memory-middleware.md#验收记录) `26aea9d`、`e3f8bfe` | 应用与用户作用域、四种开关组合 | 单步组合有效。多步自主检索补验 R02 |

#### 规格验收判定

按规格编号统计，扩展场景出错的编号暂不通过。内部约束另列，不重复计入 18 项。

| 编号 | 本轮判定 | 依据与复验范围 |
|---|---|---|
| A01、A02、A03、A04 | 保留通过 | 01、02、09 的关闭兼容、配置与管理授权、局部故障和停用证据 |
| B01、B04 | 保留通过 | 03、04 的首次预查、选材顺序、去重和窗口实收请求 |
| C01、C02 | 保留通过 | 02–04 的出站范围、异库片段过滤、首次核验、在用撤权和迟到结果。跨轮复用另见 E01 |
| B02、B03 | 待修复复验 | R03 的原始查询一致性，R09 的空选与业务结果 |
| C03 | 待修复复验 | R07 的引用直链与授权原文入口分离 |
| D01、D02 | 待修复复验 | R04、R06、R08、R09 的失败原因、必查与补查 |
| D03、D04 | 待修复复验 | R05、R07 的跨块编号和公开出处 |
| D05 | 待修复复验 | R03、R04、R06 的字段证据与交付时机 |
| E01、E02 | 待修复复验 | R01、R02 的普通工具历史与多步记忆隔离 |
| 设计专项 | 存储保留通过，另两项待复验 | 依赖与留存见 R01、R02、R07，预算与审计见 R09–R11。工单 10 暂缓 |

<!-- 实施方按编号写修复版本、验证结果和待复验状态，设计方追加复验结论。 -->

### 第 1 轮修复交接 · 2026-12-23

修复基准 `2f4a68d`，交付为 `codex/knowledge-retrieval` 当前未提交工作区，包含新增的 [test_knowledge_dispatch.py](../../backend/tests/framework/test_knowledge_dispatch.py)。下表为实施方回归记录。R01–R11 等待设计方正式复验，R12 已采纳。工单 10 继续暂缓。

| 编号 | 改动和边界 | 关联回归用例 |
|---|---|---|
| R01 | 本轮开启检索时，保存追问状态前移除普通工具参数，保留工具配对、获准复用的结果和已交付回答。覆盖撤权后关闭检索、重启压缩和拒绝复用后重建。未迁移分支旧版实验快照。 | `test_regular_tool_arguments_cannot_carry_knowledge_into_later_turns` |
| R02 | 记忆中间件的 `on_model_call` 只收到经过筛选的消息，委托时恢复原始工具交互。保留追加消息和收窄工具的能力。其他原生钩子仍属于受信业务代码，不能自行把 SDK 状态写入记忆。 | `test_memory_observes_regular_results_but_not_pending_knowledge_steps`、`test_memory_can_still_add_messages_and_narrow_tools_during_knowledge_run` |
| R03 | 在模型响应流按回复、调用 ID 和工具名合并原始参数。推理或执行中间件改写的检索词不能出站，补写的字段依据不能通过核验。 | `test_reasoning_cannot_supply_missing_field_evidence`、`test_search_matches_model_arguments_across_stream_frames`、`test_acting_hook_cannot_supply_missing_field_evidence` |
| R04 | 跳过必查满足前未交付的文本块，后续带正文及纯对象的终稿均按实际生成步骤核验。 | `test_report_after_business_lookup_excludes_the_earlier_unchecked_step` |
| R05 | 同一次模型请求的多个正文块共用编号解析状态，思考帧不打断编号，跨请求不补全。 | `test_marker_continues_across_thinking_blocks_of_one_step`、`test_marker_cannot_continue_across_model_requests` |
| R06 | 结构化纠正次数耗尽且必查仍未满足时，反馈脱敏缺口。无权与权限核验异常分开，保留预算中止优先级。 | `test_required_report_failure_explains_unreadable_scope`、`test_missing_field_evidence_cannot_bypass_token_budget` |
| R07 | 标题含直链时用安全文件名。缺少安全名称或 ID 含链接时丢弃该条，工作表名含链接时跳过该位置。原文入口须重新鉴权。 | `test_trial_requires_a_document_name_without_a_link`、`test_citations_keep_document_links_behind_the_original_endpoint` |
| R08 | 用本地去重前的返回条数校验上游提供的诊断计数，矛盾响应不能满足必查，正常空结果仍可满足。 | `test_trial_matches_rerank_count_before_local_deduplication`、`test_inconsistent_count_cannot_satisfy_a_required_library` |
| R09 | 核权后才向业务返回停用或失效库的名称。空选记为未检查、未派发，有权但不可用记为已授权、未派发，另验拒绝与核验异常。 | `test_all_disabled_prequery_and_empty_selection_are_not_denials`、`test_inactive_binding_diagnostics_require_read_access` |
| R10 | 派发后丢失回执记为结果未知，收到 HTTP 500 记为失败，两者均不重放。 | `test_lost_search_receipt_is_unknown_and_http_error_is_failed` |
| R11 | 完整回答后的归档查询仍检查运行状态、权限和审计，模型用量达限不妨碍回调。模型后续动作继续受限。 | `test_archive_search_after_final_usage`、`test_no_dispatch_on_prewrite_failure_or_budget_tail` |
| R12 | 保留反引号代码及标识符后的零下标。普通正文的正整数编号仍按引用处理，正下标用反引号标为代码。强制模式拒绝含未闭合代码和可疑编号的正文。 | `test_code_and_zero_index_survive_streaming_without_becoming_citations`、`test_strict_rejects_unverified_answer_as_a_whole` |

#### 验证记录

- Windows，在 `backend/` 执行 `.\service.ps1 test -p no:cacheprovider -q --tb=short`，使用临时 SQLite、真实 AgentScope 循环及模拟的模型和 WeKnora HTTP。首批选择 `tests/framework/` 下 `test_knowledge_{agentic,auto,delivery,dispatch,history,required,search,structured}.py` 八个模块、`test_memory.py`、`test_run_budget.py` 的完整回答归档与末帧达限阻断两个用例，以及 `fast/test_imports.py::ImportPolicy::test_repository`。花括号仅表示文件列表。
- 首批 134 项中 127 项通过，7 项在长路径下的工作区恢复场景失败。将临时目录移到 Windows 用户临时目录下的短路径并用 `--basetemp` 指向其中的独立子目录后，重跑上述 7 项均通过。覆盖交付值恢复、撤权重建、普通工具参数隔离、三种未交付正文以及结构化对象恢复。
- 自审修正后，按 R03–R07、R09、R11、R12 和依赖约束选跑 37 项，全部通过，包含新增的未闭合反引号对照。各批次有重叠，不累加。仅见 Nacos 依赖已有的 Pydantic 弃用警告。`git diff --check` 通过。
- 本次只做关联离线验证。未运行完整离线套件、真实模型、真实 WeKnora、PostgreSQL 或部署专项。不更新规格和工单的历史验收结论。

## Standards

- 规范缺口 1 项。`docs/contributing.md` 要求功能变化同步功能清单，已在[已有功能清单](../../docs/feature-catalog.md)和[业务指南](../../docs/business-agent.md#接入外部知识库)补充 R12 的书写约定。
- 可选重构 2 项。模型参数的采集与比对已共用 `Attempt.requires_model_arguments`。分帧模拟已提取到 `tests/support/runs.py` 的 `streamed_reply`，覆盖文本和工具调用的不同结束原因。

## Spec

- R07 原修复只处理标题与文件名。按设计“禁止……外部直链……进入引用”，已补验文档 ID、片段 ID 和工作表名。
- R12 原修复遇到未配对反引号可能跳过后续编号。按设计“出现伪造编号时只发原因或追问”，强制模式已拒绝这类未经核验的正文。
- R09 的审计疑点涉及已核权但绑定不可用的情况。按设计“拒绝与未发出也可核对”，已明确记录 `allowed / restricted` 及 `not_sent`，并加强断言。

开发自审合计 Standards 3 项，主要是功能清单同步。Spec 3 项，主要是引用字段残留外链。以上均已处理，正式复验另记。

## 第 2 轮 · 增量复验 · 2026-12-23

**评审未通过。** R08 重新打开，R13 为新增回归，均为 P1。首轮 P0 已通过。未启动下一轮。

### 本轮版本与验证

- 目标 `main`、`origin/main` 及共同祖先均为 `26f5399`。上轮交付及当前 HEAD 均为 `2f4a68d`，`git diff 2f4a68d HEAD` 为空。本轮核对 `git status --short`、`git diff HEAD` 的 19 个已跟踪文件、未跟踪的 [test_knowledge_dispatch.py](../../backend/tests/framework/test_knowledge_dispatch.py) 及本记录。修复均在工作区，不能只检出 HEAD 复验。`git diff --check HEAD` 通过。
- Windows 在 `backend/` 用 `.\service.ps1 test -p no:cacheprovider -q --tb=short` 和独立短路径 `--basetemp` 复跑 **47 项，全部通过**。包括修复交接表中的新增测试、推理与执行阶段改写、ToolChoice、预算尾包、预写失败、强制模式拒绝无效编号和依赖检查。仅见 Nacos 依赖已有的 Pydantic 弃用警告。
- 另用相同的 `with_model`、`ask`、`replay` 和 HTTP 模拟在进程内复验下列边界。实际运行 AgentScope 与临时 SQLite。未接入真实模型或 WeKnora，未运行全量离线测试。工单 10 继续暂缓。未修改实现、工单、规格或测试。
- 复用首轮保留的 A01–A04、B01、B04、C01、C02 及存储专项证据，未变更的部署、迁移与重启专项不重复执行。B02、B03、C03、D05、E01、E02 本轮复验通过。D01–D04 仍有下列反例，合计 14 / 18 通过。

### 已解决项与对照

| 编号 | 实际结果 |
|---|---|
| R01、R02 | 普通工具实收片段参数，撤权后追问、重启压缩和拒绝复用后的重建均未重发该参数。已授权工具结果仍可见。记忆 `on_model_call` 委托前后均无临时查询、草稿和片段，追加消息与限制工具仍生效。未要求迁移旧实验快照或隔离受信代码直接读取 SDK 的行为。 |
| R03 | 合法分帧查询只派发原词。推理后改写的查询被拒，额外补入字段依据未获归档。执行阶段改写仍受阻。 |
| R04–R06 | 业务补查后带正文和纯对象两类报告均排除了早期草稿。同次请求跨思考帧可组成编号，跨请求不能补齐。必查无权和核验异常在失败详情和事件中有不同提示，未交付终稿或推进起点。 |
| R07 | 标题、文件名和其他来源字段的直链对照通过，原文入口撤权后返回 403。 |
| R09–R11 | 空选、已核权但绑定不可用、拒绝与核验异常可区分。读取断连记为未知，明确的 HTTP 错误记为失败。末次用量达限时归档查询和审计可完成，模型新动作仍受阻。 |
| R12 | 普通 `values[0]` 与成对反引号内的下标保留且不产生出处。未闭合反引号见 R13。 |

### R08 · 重新打开 · 必查库仍接受相互矛盾的重排状态

[设计](design.md)第 158、177 行要求核对可用诊断，只有正常命中或空结果才满足必查。[WeKnora v0.9.1 的诊断定义](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/04-api/01-api-overview.md#L288-L300)区分了有结果与没有结果的状态。[返回条数赋值](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/application/service/session_knowledge_qa.go#L859-L886)本身不能证明状态与数据一致。

在 [双库用例](../../backend/tests/framework/test_knowledge_delivery.py#L81)中保持维修案例命中，安全库必查。模型只引用案例，返回“需要停机[1]。”。每组两次查库、一次模型调用。以下为模拟协议响应及实测交付，未推断真实实例会产生这些响应。

| 安全库 outcome | result_count | data 条数 | 实测结果 |
|---|---:|---:|---|
| `ok` | 1 | 0 | 首轮原反例已修。报告异常，阻止结论 |
| `ok` | 0 | 0 | 仍交付结论并提示未命中 |
| `no_candidates` 或 `all_below_threshold` | 1 | 1 | 两组都把矛盾行送给模型，交付只引用案例的结论 |
| `no_candidates` | 0 | 0 | 正常空结果，允许结论并说明未命中 |
| `ok` | 1 | 1 | 正常命中，允许结论 |

[weknora.py:136–146](../../backend/app/framework/knowledge/weknora.py#L136) 核对了条数，随后按数组是否为空判定成功。[run.py:199–201](../../backend/app/framework/knowledge/run.py#L199) 因此把上述异常响应计入必查成功。复验时检查明确矛盾的诊断不能满足必查，异常库不提供矛盾片段，其他有效库仍可用。保留正常命中、空结果和缺省诊断对照。

### R13 · 新增 · 辅助模式未闭合反引号影响正文引用

在 [现有强制用例](../../backend/tests/framework/test_knowledge_required.py#L184) 的基础上只送达来源 1，改用辅助模式，把编号拆到两帧。实测 SSE 补读、详情、会话快照和 `after_result` 正文一致。

- 输入 ``规程[1]。符号 ` 后需停机[99]。``。正文仍含 `[99]`，末尾提示“部分知识引用无效，已省略。”。正式出处只有 1，未伪造第 99 条出处。
- 输入 ``说明 ` 确认[1]。``。正文保留 `[1]`，出处却为空，同样提示已省略。
- 去掉反引号时，无效编号被去除，合法编号有出处。成对反引号内按代码保留。强制模式对第一组未闭合输入仅给出依据不足提示，未交付结论。

首轮版本对应的 `git show 2f4a68d:backend/app/framework/knowledge/run.py` 没有跳过反引号后编号的分支。本轮 [CitedText.append](../../backend/app/framework/knowledge/run.py#L58) 在闭合前就放行标记，结束检查已经无法撤回流式增量。按 [ADR 0006](../../docs/adr/0006-stream-before-persistence.md) 和设计第 182 行，复验要核对公开增量及最终正文，不能仅校验正式出处数组。

### 第 2 轮修复交接 · 2026-12-23

修复基于 `codex/knowledge-retrieval` 的 `2f4a68d` 及第二轮受审工作区。本次实施只处理 R08 和 R13，改动仍在同一工作区，未提交。两项均待正式复验，不增加评审轮次。

| 编号 | 实施结果 | 复验入口 |
|---|---|---|
| R08 | 在[适配器](../../backend/app/framework/knowledge/weknora.py#L179)过滤和去重前核对诊断。要求无候选和全部低于阈值时返回空数组，有命中时返回非空数组，仅保留首条时恰好一条。同时检查显式返回的候选数和结果数。矛盾响应整库记为异常，既不向模型提供该库片段，也不能满足必查。保留其他库的有效资料以及诊断缺省、正常空结果等对照。 | 原双库用例扩展为 [test_required_library_checks_rerank_diagnostics](../../backend/tests/framework/test_knowledge_delivery.py#L95)，配合 `test_trial_matches_rerank_count_before_local_deduplication` 和 `test_trial_checks_rerank_outcome_even_without_result_count`。 |
| R13 | [正文核验](../../backend/app/framework/knowledge/run.py#L24)在代码范围未确定时保留可能是引用的后缀，前面的普通正文继续流式显示。成对反引号内的内容原样保留，到 [MODEL_CALL_END](../../backend/app/framework/agentscope/events.py#L231) 仍未闭合的部分按本步可用编号核验。后续步骤不补认旧编号，强制模式仍等待终稿核验。 | [test_streamed_prose_checks_markers_before_delivery](../../backend/tests/framework/test_knowledge_required.py#L210)、`test_visibility_during_verification`、`test_unclosed_code_resolves_before_the_next_lookup` 及强制模式对照。核对实时预览、SSE 补读、快照、回调和运行详情。 |

#### 验证记录

- 修复前，R08 的关联测试 4 项失败，R13 原始两组输入均失败。修复后，“后需停机”后面的无效编号不再公开，合法 `[1]` 与正式出处同时保留。双库矛盾响应不再放行停机结论。
- Windows 在 `backend/` 运行 `.\service.ps1 test -p no:cacheprovider -q --tb=short`，使用独立短路径 `--basetemp`。最终选跑 `test_knowledge_required.py` 全模块、上述试查和双库用例、协议错误与部分编号、结构化补查与字段引用对照、`ImportPolicy::test_repository`，**49 项通过**。仅见 Nacos 依赖已有的 Pydantic 弃用警告。
- 另对 19 组文本遍历 3,693 种三段切分。各自的拼接正文、引用和无效标记状态均与整段输入一致。覆盖不同长度的反引号、编号截断、零下标与相邻非法编号。
- 使用真实 AgentScope 循环、临时 SQLite 及模拟 HTTP。工单 10 暂缓，未连接真实 WeKnora 或模型，未跑全量离线套件。`git diff --check HEAD` 通过。

#### 开发自审

- **Standards**　未发现强制规范违例。已采纳 1 项可选建议，统一用 `answer_text` 拼接 SSE 正文供断言。
- **Spec**　补齐 2 个边界。按 [WeKnora v0.9.1 诊断定义](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/04-api/01-api-overview.md#L288-L300)检查无候选与显式非零候选数的矛盾，并保证单反引号未闭合时，其他宽度的成对反引号内的数组下标不会充当依据。

开发自审共 Standards 1 项可选重构、Spec 2 项边界问题，均已处理。设计方尚未对本次修复作正式复验。

## 第 3 轮 · 增量复验 · 2026-12-23

**评审暂停，待人工决策。** 默认 3 / 3 轮已用完，未获追加轮次。R08 重新打开，R13 已通过，新增 R14。两项 P1 仍阻塞规格关闭。

### 受审版本与验证范围

- 目标 `main`、`origin/main` 及共同祖先均为 `26f5399`。第二轮与本轮 `codex/knowledge-retrieval` 的 HEAD 同为 `2f4a68d`，`git diff 2f4a68d HEAD` 为空。核对了 `git status --short`、`git diff HEAD` 中的 19 个文件、未跟踪的 [test_knowledge_dispatch.py](../../backend/tests/framework/test_knowledge_dispatch.py) 和本记录。第二轮交接的两项修复均在工作区，仅检出 HEAD 无法复现。`git diff --check HEAD` 通过。
- 在 Windows 的 `backend/` 下运行 `.\service.ps1 test -p no:cacheprovider -q --tb=short --show-capture=no`，单独指定短路径 `--basetemp`。**48 项通过**，仅见 Nacos 依赖已有的 Pydantic 弃用警告。选跑 `test_knowledge_required.py` 全模块、试查的重排条数与状态、协议错误、必查双库、跨帧编号、后续步骤丢失依据、正式引用与回调一致性、结构化报告排除补查前草稿。
- 另用真实 AgentScope 循环、临时 SQLite 和模拟 HTTP 做双库与分帧对照，结果见下文。未使用真实模型或 WeKnora，未跑完整离线套件。[工单 10](issues/10-weknora-joint-verification.md) 按用户决定继续暂缓，未计通过或取消。依据[规格的交付范围](spec.md#L188)，此项不阻塞默认关闭检索的 MVP。
- 上轮通过的 A01–A04、B01–B04、C01–C03、D05、E01–E02 共 14 项继续有效。R13 通过后 D04 恢复通过，共 **15 / 18**。D01、D02 受 R08 影响，D03 受 R14 影响。未发现需要重开其他已通过项的证据。

### R08 · 重新打开 · 必查库仍会误判重排诊断

首轮修复核对返回条数，第二轮修复增加状态与候选数核对。原来的条数不符、无候选却返回普通正文、全部低于阈值却返回普通正文、`ok` 却无结果等反例均已拦截。缺省诊断、正常命中与正常空结果通过。

[适配器](../../backend/app/framework/knowledge/weknora.py#L179)把重排状态对应的条数直接与所有返回行比较，且 `all_below_threshold` 分支没有区分明确零候选和候选数缺省。按选定的 WeKnora v0.9.1 实现，[零候选时直接返回](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/reranking/rerank.go#L142-L146) `no_candidates`。有候选时先决定重排状态，随后还可[追加保留的图片命中并统计总数](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/reranking/rerank.go#L220-L227)。[检索流程说明](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/02-architecture/04-rag-pipeline.md#L225-L228)也描述了这条保留路径。

复用[双库用例](../../backend/tests/framework/test_knowledge_delivery.py#L95)，维修案例命中，安全规范必查，模型只引用案例。补充 7 组诊断与 6 组混合结果对照，每组两次查库、一次推理。下表是模拟响应下的实际交付，未推断线上实例会返回矛盾诊断。

| 安全库响应 | 实测结果与影响 |
|---|---|
| `all_below_threshold`，`candidate_count=0`，`result_count=0`，`data=[]` | 被当作正常空结果，[计入成功](../../backend/app/framework/knowledge/run.py#L227)并[满足必查](../../backend/app/framework/knowledge/run.py#L292)。运行完成，交付“需要停机[1]。”和未命中提示，只有维修案例出处。SSE 与快照一致。此明确矛盾应阻止依赖安全规范的结论。 |
| `fallback_top1`，`candidate_count=2`，`result_count=2`，`images_kept=1`。一条“安全规范正文”加另一文档的“图注说明”，后者带 `chunk_type=image_vector` 和 `metadata.kept_by=image_vector` | [整库被判异常](../../backend/app/framework/knowledge/weknora.py#L136)。模型仅收到维修案例，终答提示必查失败，无出处。相同规范单独返回可用，追加保留行后有效正文也被丢弃。`all_below_threshold` 另保留一条图片命中时也被整库拒绝。 |
| 对照 | `no_candidates` 加零候选、`all_below_threshold` 加两个候选且无命中均按空结果处理。`ok` 加正文与图注可用。`fallback_top1` 加两条普通正文、`no_candidates` 加非零候选均被拒绝。 |

复验应同时核对试查、模型实收内容、公开结果与出处。明确冲突不能满足必查，合法追加行不能导致有效正文整库丢失。保留原始总数、逐行归属和权限检查，不能只凭 `images_kept` 放行矛盾正文。无需增加图片展示功能。

### R13 · 已通过 · 未闭合反引号后的引用

在[正文分帧用例](../../backend/tests/framework/test_knowledge_required.py#L210)中复验第二轮的两组输入。仅送达来源 1 时，未闭合反引号后的 `[99]` 在公开前被去掉，原有 `[1]` 正常保留。另一组仅在反引号后含合法 `[1]`，正文和正式出处均保留。实时预览、补读、详情、快照和交付回调符合预期。成对反引号、零下标、后续补查不得补认旧编号、强制模式依据不足等对照通过。

### R14 · 新增 P1 · 混用不同长度的反引号会阻塞普通正文

[工单 05 的 D03](issues/05-answer-citations.md#L22)要求普通文字及时可见。[设计第 182 行](design.md#L182)要求辅助模式在满足必查后正常流式输出。R13 修复中的 [CitedText.append](../../backend/app/framework/knowledge/run.py#L90)在遇到不同长度的反引号时直接开始暂存后缀，即使后续没有任何可能的引用编号，也会等到外层闭合或本次推理结束。

沿用[暂停模型并订阅的用例](../../backend/tests/framework/test_knowledge_required.py#L101)，辅助模式已满足必查。补充 5 组对照，以下两组均不含方括号。

- 第一帧发送以下代码块的开头至赋值行，第二帧发送打印行，随后暂停 450 毫秒，第三帧才发闭合符和结束语。实时 `answer.preview` 与运行详情都停在 `const message = `，看不到已返回的赋值内容与打印行。仅把内层单反引号换成双引号，暂停时两帧都已可见。

````text
代码示例：
```js
const message = `已确认`;
console.log(message);
```
结束。
````

- 普通说明的第一帧是 ```用一个 ` 和两个 `` 举例。```，第二帧是“以下是检查步骤。”。暂停时仅显示到“和两个”，直到本次推理结束才补齐。

最终正文、补读和出处正确，缺陷发生在生成期间。复验应在模型暂停时检查实时 SSE 和运行详情，普通文字无需等到闭合或结束。保留 R13 的无效编号不提前公开、合法编号有出处，以及强制模式核验前不交付正文等对照。

### 待决事项

建议仅修复 R08 和 R14 并补上上述回归，再由用户明确授权追加 1 轮针对这两项及受影响对照的正式复验。也可由用户调整需求或设计、明确接受具体风险，或暂停交付。接受风险不等同于复验通过或取消验收。本轮仅更新评审记录，未改实现、测试、工单和规格，未启动额外评审。

### 第 3 轮修复交接 · 2026-12-23

用户明确指定修复 R08、R14，补齐对应回归并追加 1 轮专项复验。验证范围限于这两项及直接对照。工单 10 继续暂缓。本次基于第三轮受审的 `2f4a68d` 加工作区，尚未提交。

| 编号 | 修复与回归入口 |
|---|---|
| R08 | [适配器](../../backend/app/framework/knowledge/weknora.py#L179)继续按原始行数校验 `result_count`。无候选与候选数缺省分开处理。核对 `fallback_top1` 和 `all_below_threshold` 时，仅将同时具备图片类型和保留标记的行计为额外命中。沿用逐行来源、授权核验与去重。[试查](../../backend/tests/framework/test_knowledge_search.py#L242)分别传入诊断与返回行。[双库必查](../../backend/tests/framework/test_knowledge_delivery.py#L102)核对模型请求、停机结论、引用和快照。 |
| R14 | [CitedText](../../backend/app/framework/knowledge/run.py#L58)记录起始反引号在已输出正文中的位置。遇到不同长度反引号时仍输出普通文字，遇到待判定编号才暂存后缀。外层未闭合时结合已输出的分隔符核验后缀，避免重复交付。[分帧用例](../../backend/tests/framework/test_knowledge_required.py#L112)在结束帧前暂停，核对实时预览、运行详情及后续补读。 |

#### 验证记录

- 修复前，6 个定向用例中 5 个失败。试查与双库均误拒合法混合结果，零候选矛盾未阻断结论，代码块与普通说明都出现显示延迟。双引号对照通过。
- 修复后，Windows 在 `backend/` 执行 `.\service.ps1 test -p no:cacheprovider -q --tb=short --show-capture=no`，每次指定独立短路径 `--basetemp`。下列 7 个测试函数首次选跑 26 项全部通过，开发自审后仅补跑 1 个新参数 `below-threshold-with-kept-image-only`，通过。合计 **27 项通过**，仅见 Nacos 依赖既有的 Pydantic 弃用警告。
- R08 共 17 项。`test_knowledge_search.py` 的 `test_trial_matches_rerank_count_before_local_deduplication`、`test_trial_checks_rerank_outcome_even_without_result_count`、`test_trial_distinguishes_kept_images_from_reranked_rows` 和 `test_knowledge_delivery.py` 的 `test_required_library_checks_rerank_diagnostics`。
- R14 共 10 项。`test_knowledge_required.py` 的 `test_mixed_backticks_stream_before_the_closing_frame`、`test_visibility_during_verification`、`test_streamed_prose_checks_markers_before_delivery`。
- 使用本地 AgentScope 循环、临时 SQLite 和模拟 HTTP。未连接真实 WeKnora 或模型，未运行其他模块或完整离线套件。

#### 开发自审

- **Standards**　无强制规范违例。1 项可选建议是让双库测试的图片行与诊断参数独立构造。此次保留原参数结构，由试查用例独立构造矛盾响应。
- **Spec**　1 项覆盖缺口已补齐。仅保留图片命中时，双库用例也已核对模型收到图注、公开结果和正式引用。

## 第 4 轮 · 追加专项复验 · 2026-12-23

**正式评审通过。** 本轮为用户授权的额外 1 / 1 轮，仅核对 R08、R14 的修复及直接对照。无未解决的 P0 或 P1。

### 版本与证据

- 目标 `main`、`origin/main` 和共同祖先均为 `26f5399`。第三轮和本轮 HEAD 同为 `2f4a68d`，`git diff 2f4a68d HEAD` 为空。核对 `git status --short`、`git diff HEAD` 与相关未跟踪文件。对照第三轮工作区，代码差异限于 `knowledge/weknora.py`、`knowledge/run.py` 和 `test_knowledge_search.py`、`test_knowledge_delivery.py`、`test_knowledge_required.py`。`git diff --check HEAD` 通过。
- 复核上方修复交接中的 27 项定向结果。首批 26 项通过后只新增并执行了仅保留图片的双库参数用例，未再改实现。未扩大测试范围。

### 复验结论

| 编号 | 判定 | 验证结果 |
|---|---|---|
| R08 | 已通过 · D01、D02 | 显式零候选配 `all_below_threshold` 时，试查报告异常，双库场景保留维修案例但不交付停机结论或引用。正数候选全部低于阈值且无保留命中时仍是正常空结果。`fallback_top1` 追加图片、`all_below_threshold` 仅保留图片时，试查与模型均收到对应内容，正式出处仅列实际引用的案例。仅报告图片数量、行类型或标记不符、总数不符均不能把矛盾行放行。符合 [WeKnora v0.9.1 的图片保留规则](https://github.com/Tencent/WeKnora/blob/v0.9.1/website-docs/02-architecture/04-rag-pipeline.md#L225-L228)。 |
| R14 | 已通过 · D03 | 在代码块闭合前和普通说明结束前暂停模型，实时 SSE 与运行详情均已显示前两帧完整文字，双引号对照一致。恢复后实时订阅、补读、详情和快照的正文一致且无重复。未确认的非法编号未提前公开，合法编号仍有出处，强制模式核验前无候选正文。 |

D01–D03 恢复通过，沿用第三轮确认的其他 15 项证据，合计 **18 / 18**。按[已确认的交付范围](spec.md#L188)，默认关闭知识检索的 MVP 可进入规格收尾。工单 10 保留至实际启用检索前，离线模拟不作为联调证据。未执行 `/doc-sync`、完整离线测试或提交。
