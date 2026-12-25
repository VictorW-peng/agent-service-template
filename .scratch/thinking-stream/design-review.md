# thinking-stream 规格与设计评审问题清单

- **评审对象**：[spec.md](spec.md)、[design.md](design.md)
- **基线版本**：`docs/thinking-stream-design`（`0ded9e5`）
- **评审日期**：2026-12-25
- **说明**：本文档收敛记录当前规格与设计中的高风险问题及其影响，供后续修订规格与设计时逐项核对与关闭；不包含具体改造方案。正式实现评审仍沿用 `review.md`。

## 问题总览

| 编号 | 等级 | 主题 | 涉及模块 | 状态 |
| --- | --- | --- | --- | --- |
| D01 | P0 | 权限与内容隔离被击穿（与 ADR 0023 / ADR 0016 / ADR 0019 冲突） | 事件流、快照、知识检索、历史重建 | 待处理 |
| D02 | P1 | 默认模型参数越界且归属层级错误（破坏多模型兼容与升级边界） | 业务入口、生成参数、部署配置 | 待处理 |
| D03 | P1 | 对 AgentScope 2.0.12 与 DeepSeek 协议的事实误判（耗时读回失效 + 上下文膨胀） | SDK 读回、格式器、历史重建、上下文窗口 | 待处理 |
| D04 | P1 | `RunOutput` 写入调度存在背压失控、流式乱序与落库失败风险 | 异步输出队列、事件存储、SSE 实时流 | 待处理 |
| D05 | P1 | 前端合并区存在因果倒置、体验退化与标题状态机盲区 | 前端步骤区、对话项展示 | 待处理 |

---

## 问题详情

### D01（P0）：权限与内容隔离被击穿（与 ADR 0023 / ADR 0016 / ADR 0019 冲突）

#### 定位与依据
- 规格与设计：[spec.md](spec.md)（`Implementation Decisions` 范围与公开性、快照、模型参数、能力与历史；`Further Notes`）、[design.md](design.md)（第 3、6 节）。
- 既有约束与代码：
  - [ADR 0023](../../docs/adr/0023-knowledge-retrieval-and-citations.md)（强制依据时先核验再展示正文；外部知识片段默认只供本次运行使用，不得带入后续运行）。
  - [ADR 0016](../../docs/adr/0016-tool-result-visibility.md)（业务应用分别决定模型与用户可见的工具结果，支持 `hidden` 等对用户隐藏的结果）。
  - [ADR 0019](../../docs/adr/0019-user-owned-sessions.md)（撤权后的历史与追问隔离）。
  - [service.py](../../backend/app/framework/agentscope/service.py) 中 `delivered_state()` 与 [test_knowledge_history.py](../../backend/tests/framework/test_knowledge_history.py)（`test_restart_and_authorization_rebuild_explain_only_delivered_sources`）。

#### 问题描述
1. 规格将模型 `thinking` 原文无条件定义为公开数据，不经核验或过滤即写入公开事件流和会话/运行快照，并要求将现有关于推理文本不外泄的测试断言放宽为仅约束 `answer`。
2. 设计同时要求在 `service.rebuild()` 重建历史上下文时，为此前已交付的成功轮次补回 `ThinkingBlock` 并回传给模型。
3. 现有代码在开启知识检索的正常路径中，`delivered_state()` 写入 `success_state` 时仅保留 `knowledge_turn_tools(message.content)` 与终稿 `TextBlock`，会直接剥离 `ThinkingBlock`；而 `service.rebuild()` 恰恰只在权限或可用性发生变化、无法复用 `base_state` 时触发。这导致“正常复用上下文时历史无旧思考，撤权降级重建时反而把旧思考回填进上下文”的反向逻辑。

#### 影响
- **未核验与受限内容实时泄露**：当启用外部知识检索（尤其强制依据 `evidence="required"`）或存在对用户隐藏的工具结果（`output_status="hidden"`）时，模型推理过程中复述的临时知识原文、未引用文档标题、未通过引用核验的草稿结论或隐藏工具结果，会绕过正文核验和结果可见性规则直接实时暴露给用户，并永久固化在公开快照中。
- **撤权后跨轮回流**：用户文档权限或业务对象权限被撤销、触发 `service.rebuild()` 时，包含受限上下文推理的旧 `ThinkingBlock` 会被重新注入后续模型请求，击穿 ADR 0019 与 ADR 0023“临时片段仅限本轮、撤权后不再流入后续推理”的安全前提。

---

### D02（P1）：默认模型参数越界且归属层级错误（破坏多模型兼容与升级边界）

#### 定位与依据
- 规格与设计：[spec.md](spec.md)（`Implementation Decisions` 模型参数、能力与历史）、[design.md](design.md)（第 5 节）。
- 既有约束与代码：
  - [ADR 0013](../../docs/adr/0013-model-generation-parameters.md)（端点拒绝参数时本次运行直接失败，不预先探测或删除参数后重试）。
  - [ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md) 与 [business-agent.md](../../docs/business-agent.md)（`backend/app/business/` 属于受升级保护的业务目录）。
  - [agent.py](../../backend/app/business/agent.py)、[generation.py](../../backend/app/framework/agentscope/generation.py)（`resolve_generation`）、[test_generation.py](../../backend/tests/framework/test_generation.py)。

#### 问题描述
1. 规格口径内部自相矛盾：[spec.md](spec.md) 与 [design.md](design.md) 一方面声明 `extra_body.thinking` “只对明确声明支持该格式的模型生效”，另一方面又在默认 [agent.py](../../backend/app/business/agent.py) 中无条件写死 `generation_defaults={"thinking": {"type": "enabled"}}`；但现有 `resolve_generation()` 只合并业务默认值与 `MODEL_GENERATION_PARAMS`，完全不读取 `MODEL_CHAT_FORMATTER` 或其他模型能力声明。
2. 将平台级通用思考扩展定义与默认值放在受升级保护的 `backend/app/business/agent.py` 中，混淆了框架能力与业务示范代码的归属边界。

#### 影响
- **非 DeepSeek 端点开箱即失败**：模板默认格式器仍为 `openai`。部署对接原生 OpenAI、Azure OpenAI 或严格校验顶层未知字段的兼容网关时，若未显式在 `MODEL_GENERATION_PARAMS` 中将 `thinking` 置为 `null`，每次请求都会携带 `"thinking": {"type": "enabled"}` 并按 ADR 0013 直接报 400/422 失败。
- **破坏现有测试基线**：依赖默认 `application` 不带额外生成参数的框架测试（如 [test_generation.py](../../backend/tests/framework/test_generation.py) 中的默认请求断言）会直接失效。
- **存量业务仓无法通过模板升级获得该能力**：已挂载模板的业务项目升级时不会覆盖受保护的 `business/agent.py`，平台侧新增的参数声明无法下发到存量业务应用。

---

### D03（P1）：对 AgentScope 2.0.12 与 DeepSeek 协议的事实误判（耗时读回失效 + 上下文膨胀）

#### 定位与依据
- 规格与设计：[spec.md](spec.md)（`Implementation Decisions` 快照、模型参数、能力与历史）、[design.md](design.md)（第 3、5、6 节）。
- 既有约束与代码：
  - AgentScope 2.0.12 源码：`OpenAIChatModel._parse_stream_response`、`ChatResponse.append_thinking`、`Agent._save_to_context`、`Agent._agent` 流式事件分发、`DeepSeekChatFormatter.format`、`ChatModelBase.count_tokens`。
  - 模板源码：[storage.py](../../backend/app/framework/agentscope/storage.py)（`read_replies`）、[model.py](../../backend/app/framework/agentscope/model.py)（`request_tokens`）、[window.py](../../backend/app/framework/agentscope/context/window.py)（`candidates`）、[history.py](../../backend/app/framework/agentscope/context/history.py)（`splittable`、`summarize`）。

#### 问题描述
1. **SDK `ThinkingBlock.finished_at` 恒为空**：[design.md](design.md) 计划在 `SessionStorage.read_replies()` 读取 SDK 持久化消息中的 `ThinkingBlock.created_at` 与 `finished_at` 换算 `duration_ms`，并在 `content.project()` 中按 `block_index` 回填。但 AgentScope 2.0.12 源码从未对 `ThinkingBlock.finished_at` 赋值（恒为 `None`，仅 `ToolResultBlock` 填充 `finished_at`）。
2. **事件块数与 SDK 持久块数可能不对齐**：单次模型流中，`OpenAIChatModel._parse_stream_response` 固定复用同一个 `thinking_id` 将同一次响应的所有思考合并进单个 `ThinkingBlock`；而 `Agent._agent` 在流中遇到中间非 thinking / 非 data chunk 时会关闭旧块并重新分配 `block_id` 发出多组 `THINKING_BLOCK_START/END`。直接按 `block_index` 混并事件投影与 `final_blocks` 存在索引错位。
3. **跨轮回传历史 `ThinkingBlock` 并非 DeepSeek 400 根因且破坏上下文预算**：AgentScope 2.0.12 的 `DeepSeekChatFormatter.format()` 已经对所有 `assistant` 消息（含带 `tool_calls` 的消息）自动补齐 `reasoning_content` 字段（有 `ThinkingBlock` 拼接，无则输出 `""`）；单轮内部工具调用循环中，SDK 自身已保留当前回复的 `ThinkingBlock`。DeepSeek 并不要求跨用户提问轮次回传历史轮次的推理全文。与此同时，`ChatModelBase.count_tokens` 与模板 `request_tokens` 会将所有历史 `ThinkingBlock` 全量计入 token，但现有 `window.candidates()` 卸载逻辑与 `history.splittable()` 拆分逻辑均不识别 `ThinkingBlock`。

#### 影响
- **快照耗时缺失或被覆盖、文本可能重复**：终态从 SDK 读回回复时 `read_replies` 永远算不出 `duration_ms`，回填若未保护还会冲掉事件流已有耗时；当事件侧块数与 SDK 持久块数不一致时，按 `block_index` 合并会导致快照中思考文本错位或重复。
- **上下文窗口快速耗尽与压缩退化**：跨轮保留并回传历史思考内容会让长推理迅速吃满 `MODEL_CONTEXT_WINDOW`，提前且频繁触发高成本摘要压缩，且因现有卸载/拆分机制无法缩减 `ThinkingBlock`，容易触发摘要退化乃至 `ContextCapacityExceeded`。

---

### D04（P1）：`RunOutput` 写入调度存在背压失控、流式乱序与落库失败风险

#### 定位与依据
- 规格与设计：[spec.md](spec.md)（`Implementation Decisions` 持久化与写入调度）、[design.md](design.md)（第 4 节）。
- 既有代码：[output.py](../../backend/app/framework/runtime/output.py)（`RunOutput`、`split_text`、`accept_text`、`seal`、`write`、`drain`）、[store.py](../../backend/app/framework/db/store.py)（`append` 幂等查重）。

#### 问题描述
1. **无界队列绕过背压**：设计让 `thinking.started / delta / finished` 绕过 `drain()` 与 `self.pending`，直接送入无界的 `self.batches`（`asyncio.Queue()`），未纳入 `MAX_PENDING_PARTS` / `MAX_PENDING_BYTES` 限流。
2. **实时流时序反转**：`answer.delta` 会立刻通过内存推送免落库的 `answer.preview`；而先于正文入队的 `thinking.delta / finished` 需等待 `writer` 完成 `store.append` 后才能通过 `publish()` 发给订阅者。设计只要求 thinking 入队前封存已有正文批，未约束 `answer.preview` 发送与排队中 thinking 事件落库发布之间的先后顺序。
3. **缺少输入合法性与分块校验**：`answer.delta` 通过 `split_text()` 执行 `valid_public_text()` 校验（拒绝 `\x00` 等非法控制字符）并按 UTF-8 边界切分为不超过 `BATCH_BYTES` 的片段；设计未对 `thinking.delta` 明确同等校验与切分规则。
4. **幂等键未限定 `run_id`**：[store.py](../../backend/app/framework/db/store.py) 的幂等查重作用域为 `(session_id, boot_id, source_entry_id)`，而 [design.md](design.md) 建议的 `source_entry_id` 仅提及“块身份 + 首段序号”，未显式绑定 `run_id`。

#### 影响
- **内存无界增长**：当数据库写入变慢或短暂阻塞时，长段思考增量不受背压上限控制，持续堆积在 `self.batches` 中导致内存膨胀。
- **前端实时流乱序**：只要数据库提交存在轻微延迟，客户端会先收到 `answer.preview`（触发正文显示与思考状态提前切换），之后才收到迟到的 `thinking.delta` 和 `thinking.finished`，破坏实时展示顺序与前端状态一致性。
- **运行异常中断**：单条思考增量若包含 `\x00` 等非法字符或超过单批大小限制，会导致数据库落库失败并触发 `UnconfirmedOutput` 杀掉整轮运行；幂等键缺少 `run_id` 隔离时，同会话下存在触发 `StorageError("Conflicting event source")` 的隐患。

---

### D05（P1）：前端合并区存在因果倒置、体验退化与标题状态机盲区

#### 定位与依据
- 规格与设计：[spec.md](spec.md)（`Problem Statement`、`Implementation Decisions` 前端展示）、[design.md](design.md)（第 7 节）。
- 既有约束与代码：
  - [ADR 0028](../../docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md)（工具步骤完成后自动收起，避免挤占正文；异常状态明确提示）。
  - [StepTrace.tsx](../../frontend-module/components/StepTrace.tsx)、[TurnItem.tsx](../../frontend-module/components/TurnItem.tsx)。

#### 问题描述
1. **动机与展示顺序自相矛盾**：[spec.md](spec.md) 的 Problem Statement 将“思考过程与工具步骤分离，用户分不清每一步的先后归属”列为合并痛点，但方案强制规定顺序固定为“所有 thinking 块在前，所有工具步骤在后”，不做时间顺序混排。
2. **默认展开规则架空既有自动收起约定**：规格规定只要本轮存在 thinking，合并折叠区即默认展开且不随正文开始自动收起，仅纯工具轮次保留自动收起。
3. **标题状态机存在多处盲区且丢失异常提示**：标题仅按 `streaming` 与“是否有 `answer / structured_output`”判定（`正在思考` / `已思考（用时 N 秒）` / `已停止`），未覆盖工具执行中、等待操作确认、中间正文后二次思考等状态，也未保留原 `StepTrace` 标题上的工具异常徽标（`issueBadge`）。

#### 影响
- **多步工具轮次出现因果倒置**：在 `思考1 → 工具1 → 思考2 → 正文` 的真实 ReAct 流程中，用户会先读到基于工具结果展开分析的“思考2”，向下滚动后才看到“工具1”及其返回结果，阅读理解成本高于原本独立展示。
- **正文首屏被大面积挤占且冲击既有回归**：开启思考后，几乎所有带工具调用的轮次都会命中“有思考”分支，导致长段思考文本与展开的 JSON/自定义工具结果卡片一起常驻展开、永不自动收起，架空 ADR 0028 的渐进披露设计，历史会话回看时整页也会被过程内容刷屏，并直接影响现有浏览器回归行为。
- **过程反馈失真与关键异常被掩盖**：
  - 思考结束后正在执行耗时工具（`tool.status === "running"`）时，标题停留在「正在思考」，丢失原有的「正在调用 xxx…」进度提示。
  - 运行进入待用户审批状态（`pending_confirmation != null`）时，标题仍显示「正在思考」，误导用户以为模型仍在推理。
  - 模型在调用工具前先输出过渡说明正文（`run.answer` 非空），随后进入第二段思考时，标题提前定格为「已思考（用时 N 秒）」，而下方仍在持续流式输出思考内容。
  - 原有折叠标题栏的「含失败步骤」「含被拒调用」「含中断步骤」徽标在合并区设计中被遗漏，折叠状态下用户无法感知工具异常。
