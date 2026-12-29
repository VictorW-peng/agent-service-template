# thinking-stream 规格与设计评审问题清单

> 本文记录旧设计复核。PR #43 的修订要求与复验状态见[评审交接](review.md)。

- **评审对象**：[spec.md](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md)、[design.md](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md)
- **基线版本**：`docs/thinking-stream-design`（`0ded9e5`）
- **评审日期**：2026-12-25
- **复核日期**：2026-12-26
- **范围**：基线设计、当前工作区试作、仓库 ADR、本地 AgentScope 2.0.12、LiteLLM、vLLM 部署的 DeepSeek 系列模型 及 DeepSeek 官方协议。下表是修订后的判断。后半部分保留原评审文字，原定位和断言仅对应基线，不作为现行结论。

## 问题总览

| 编号 | 等级 | 复核结论 | 修订位置 | 验收 |
| --- | --- | --- | --- | --- |
| D01 | P0 | 成立。试作已存在原文外泄路径，撤权后回填是原设计拟引入的额外风险 | 设计 1、2、3、6 | A01、A02 |
| D02 | P1 | 成立。无条件默认值和升级边界冲突，严格端点可能拒绝请求 | 设计 5 | A03、A10 |
| D03 | P1 | 部分成立。保留预算与投影风险，纠正 SDK 持久化及 DeepSeek 的断言 | 设计 3、6 | A04、A05 |
| D04 | P1 | 成立。待写配额、预览顺序与输入处理存在缺口，原幂等键描述不充分 | 设计 2、4 | A06、A07 |
| D05 | P1 | 成立。混排需要快照顺序数据，标题和折叠需要独立状态 | 设计 3、7 | A08、A09 |

**处理状态**。五项均已写入[设计修订提案](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md)，待复核。尚未修复工作区代码，也未执行[实施验收](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)。公开范围、历史协议和交互取舍见[待确认项](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#待确认项)。正式实现评审仍使用 `review.md`。

## 复核依据与修订说明

### D01　公开数据与上下文

工作区的 [事件桥接](../../backend/app/framework/agentscope/events.py) 将原始增量直接交给输出，[SDK 读回](../../backend/app/framework/agentscope/storage.py) 和[快照投影](../../backend/app/framework/runtime/content.py)还可从终稿补回原文。[知识历史用例](../../backend/tests/framework/test_knowledge_history.py)试作断言甚至要求快照含临时片段。因此仅过滤 SSE 不足以修复。另一个问题是原设计拟在重建时回注思考，[当前重建代码](../../backend/app/framework/agentscope/service.py)尚未这样做。两者应区别处理。

修订后默认仅发送真实阶段与耗时。任何可见文字必须有独立公开来源。正常起点、旧检查点、撤权重建和压缩都不能从展示层取回原始思考。保留基线的私有标记负向断言，另测旧事件回放、调试输出和权限变化。

### D02　参数归属

[生成参数合并](../../backend/app/framework/agentscope/generation.py)没有模型能力判定。把默认开启放入业务入口确实会影响不支持该键的端点。端点是否实际拒绝取决于其实现，不能断言所有非 DeepSeek 请求都会失败。[已有用例](../../backend/tests/framework/test_generation.py)还声明了不同结构的同名业务扩展。内网以 LiteLLM 别名为接入边界，保留默认 OpenAI 路径。已确认前端选择、后端按运行动态传参。由部署声明可用字段，固定默认值不能替代本次选择。A10 核对显式关闭、并发隔离和工具续接。同名冲突在启动时报告。A03 对照两段请求及实际模板配置，避免把 Agent 已发送等同于模型已接收。

### D03　区分 SDK 回复、模型上下文和外部协议

- **“结束时间恒为空”不成立。** 本地 2.0.12 的 `app/_service/_chat.py` 第 1424–1431、1683–1694 行分别向回复追加事件、持久化消息和会话状态。`message/_base.py` 第 363–378 行收到思考结束事件时会设置 `finished_at`。中断缺少结束事件时仍可能为空。
- **不能直接断定消息表必然错位。** `agent/_agent.py` 第 1838、3948–3974 行区分累计上下文与流式事件。累计响应可按同一思考 ID 合并，事件构造的回复可有多段。不能把累计上下文等同于 `get_message` 的读回结果。设计不依赖两者下标相等，公开快照只读已提交事件。
- **“跨用户轮次一律无需回传”不成立。** [DeepSeek 官方工具调用说明](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/#工具调用)按是否携带 `tools` 区分，实际未调用工具也在要求内。格式器补空串不证明满足协议。历史推理增长导致的预算风险仍成立。这一供应商要求不能外推到内网 LiteLLM 路由。撤回跨运行改写历史为用户资料的提案。保留现有角色，按 A05 实测工具续接、流式字段和各路由兼容性。需要额外回传的组合单独评审。

### D04　排队和订阅

[输出任务](../../backend/app/framework/runtime/output.py)试作只将思考写入计入待完成数，现有正文限额无法约束它。[订阅注册](../../backend/app/framework/runtime/events.py)还会捕获待确认正文，只拦在线预览不能保证顺序。修订同时约束接收、排队、在写和重连路径。[存储来源唯一键](../../backend/app/framework/db/schema.py)包含会话和启动标识，设计补足运行维度与长度上限。非法控制字符有落库风险，大于 4 KiB 本身只代表超出应用批量阈值，不能据此断定数据库必然拒绝。

### D05　交互与兼容

[StepTrace](../../frontend-module/components/StepTrace.tsx)已有工具状态、异常徽标和手动切换逻辑。仅合并两个数组无法恢复真实顺序。修订用首次公开事件序号贯通在线和快照，保留确认入口，完成默认收起。另发现[旧版客户端](../../frontend-module/core/stream.ts)检查连续序号，新增命名事件存在升级顺序约束，已补入设计第 2 节。无工具但确有思考时显示过程条涉及 ADR 0028 的局部调整，尚待确认。

---

## 原始问题详情（2026-12-25，基线 0ded9e5）

以下保留原评审的问题描述和影响判断。D03 的两个绝对化结论及其他限定条件以上方复核为准。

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
