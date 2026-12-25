# 思考事件流与 chat demo 样式思考区 设计

规格：[spec.md](spec.md)

2026-12-25

本设计按已确认口径给出实现落点。沿用现有公开事件、快照读取和会话恢复机制，不新建另一套通道。相关约束见 [ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md)、[ADR 0028](../../docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md) 与 [ADR 0013](../../docs/adr/0013-model-generation-parameters.md)。

## 模块与接口

### 1. AgentScope 事件桥接

`Attempt._receive`（`backend/app/framework/agentscope/events.py`）是唯一把 AgentScope 事件转成模板公开事件的入口。新增 `thinking_indices`、`thinking_started` 两个回复级映射，在 `REPLY_START` 时初始化，并增加三个分支：

- `THINKING_BLOCK_START`：按该回复内 thinking 块首次出现的顺序分配 `block_index`（独立于 `text_indices`），记录 `created_at`，发 `thinking.started`。
- `THINKING_BLOCK_DELTA`：按 `block_id` 找到 `block_index`，发 `thinking.delta`，`text` 取 `event["delta"]`。
- `THINKING_BLOCK_END`：发 `thinking.finished`；`duration_ms` 由起止 `created_at` 计算，无法计算时省略。

统一走现有 `emit`（带 `_entry_id`），不另写事件路径。thinking 文本不调用 `knowledge.verify_text`，也不改变引用编号状态。`model.has_text_delta` 已经把 reasoning/content 都当作有效增量来调用 `budget.progress()`，保持现状。

抽出一个纯函数如 `thinking_duration_ms(started, finished) -> int | None`（ISO 字符串 → 毫秒，异常或缺失返回 `None`）；`agentscope/storage.py` 的读回也复用它，避免两个地方各算一次。

### 2. 公开事件与字段白名单

`backend/app/framework/api/events.py` 的 `PUBLIC_FIELDS` 增加：

```
"thinking.started":  ("reply_id", "block_index")
"thinking.delta":    ("reply_id", "block_index", "text")
"thinking.finished": ("reply_id", "block_index", "duration_ms")
```

`encode_event` 仍按白名单输出，所有事件带 `session_id`、`run_id`，带 `seq` 的帧仍由 `id: {session_id}:{seq}` 去重。不增加 thinking 的无 ID 预览帧，也不需要新增 `LIVE_FIELDS`。

`backend/app/framework/api/schemas.py` 的 `public_run` 增加 `thinking`（可直接 `run.get("thinking", [])`）。同时在 `backend/app/framework/runtime/content.py` 的 `project` 里保证每个 run 都有这个键，避免只有一部分 API 带字段。

### 3. 快照投影与读回

`content.project(run, events, final_blocks)`：

- 新增 `thinkings: dict[(reply_id, block_index), str]` 与 `thinking_durations: dict[(reply_id, block_index), int]`。
- 遍历已提交事件时累计 `thinking.started` / `thinking.delta` / `thinking.finished`；不改动 `answer.delta`、`answer` 和知识引用分支。
- 对 `final_blocks` 中 `type == "thinking"` 的块回填文本与可用耗时。最终回复读取走 `SessionStorage.read_replies`，其中加入 `block.type == "thinking"` 分支，按块出现顺序生成 `block_index`，并把 `ThinkingBlock.created_at/finished_at` 换算为 `duration_ms`。
- 在 `order = {reply: index ...}` 之后生成 `run["thinking"]`，按 `(回复顺序, block_index)` 排序，过滤空文本。

新读取的 `Run.thinking` 同时进入会话快照和单次运行详情，不另建 API 路由。`run["thinking"]` 的形状见 `spec.md` 的「快照」；事件 payload 与它使用同一组字段名。它不参与 `answer` 拼接，也不参与 `citations` 生成。

### 4. 写入调度与批处理

`backend/app/framework/runtime/output.py` 的 `RunOutput` 用单个 writer 任务串行落库，顺序由 `log_session_event.seq` 固定。

- `emit` 除 `answer.delta` 外原来先 `drain()` 再 `append()`。thinking 不能这样做：它是对外公开的增量事件，而且正文回执停在等待中（`store.append` 尚未返回），若在 `emit` 中 `drain()`，会卡住模型循环、整轮超时和收尾。因此 thinking 事件进入 `seal()` + writer 队列，而不是等待 pending 完成。
- `seal()` 把正文批与 thinking 批统一成队列项；用一个 `outstanding` 计数涵盖「已入队、writer 尚未完成」的项。`drain()` 的条件改为 `while self.pending or self.outstanding: await self.wait_for_progress()`，让其他需要确定性顺序的事件（工具事件、`reply.saved`、确认、run 收尾）仍等在它们之前入队的所有写入做完。
- 批处理：thinking 有自己的 `parts / bytes / block` 状态，按约 100ms、4 KiB、64 段封批（沿用 `BATCH_SECONDS` 等常量）；换 thinking 块、块结束或 `close` 时提前封批。`thinking.started/finished` 立即入队。正文和 thinking 的队列项通用化为 `(kind, payload, source)`；`source_entry_id` 要稳定（可用块身份 + 首段序号），保证重试和重复投递幂等。
- `answer.preview` 与 `Fragment` 的编号逻辑不改变。`thinking.delta` 不进预览缓冲区。
- 现有 `accept_text` 的 pending 上限控制保留。

### 5. 模型生成参数与模型能力

`backend/app/business/agent.py`：

```
class Thinking(BaseModel):
    type: Literal["enabled", "disabled"]

application = BusinessApp(
    ...,
    generation_extensions={"thinking": Thinking},
    generation_defaults={"thinking": {"type": "enabled"}},
)
```

`resolve_generation`（`backend/app/framework/agentscope/generation.py`）已把非标准扩展放进 `extra_body`，并校验 Pydantic 模型；不需要新增第二套参数通道。`MODEL_GENERATION_PARAMS` 的 `null` 覆盖仍意味着取消该字段，`{"thinking": {"type": "disabled"}}` 关闭。此默认开启只在声明了对应模型能力的部署中生效；不支持该参数的端点由部署覆盖。

模型能力由显式配置声明，不根据 `OPENAI_MODEL` 或 `OPENAI_BASE_URL` 推断。建议新增配置项 `MODEL_CHAT_FORMATTER`（`openai` 默认、`deepseek` 表示使用 `DeepSeekChatFormatter`），在配置读取处校验为这两个值。`EnvironmentModel` 构造父类 `OpenAIChatModel` 时传入对应 formatter 实例（默认保持 `OpenAIChatFormatter`）；当前项目未传 formatter。也可以在服务能力配置中以同等语义命名，但必须显式、默认 `openai`。

### 6. 历史上下文回传 `reasoning_content`

DeepSeek 在请求带 `tools` 时要求所有后续请求回传历史 `reasoning_content`，否则 400。当前 `OpenAIChatFormatter` 明确跳过 `ThinkingBlock`，`service.rebuild` 也只拼正文。

- `DeliveredTurn`（`backend/app/framework/runtime/contracts.py`）增加保存 thinking 的字段；`runtime/runs.py` 的 `_starting_point` 从每个历史成功 `run["thinking"]` 填充它。
- `service.rebuild` 为每个历史成功轮次构造 `AssistantMsg` 时，把该轮 thinking 块作为 AgentScope 的 `ThinkingBlock` 放在正文前；顺序按 `block_index`。只使用已交付成功轮次的公开 thinking，失败/停止/中断以及当前不进入历史的轮次不补。
- 选中的 formatter 是 `DeepSeekChatFormatter` 时输出 `reasoning_content`；`OpenAIChatFormatter` 仍会丢弃 `ThinkingBlock`，保持其他模型兼容。

### 7. 前端

`frontend-module/core/types.ts`：

```
interface ThinkingBlock { reply_id: string; block_index: number; text: string; duration_ms?: number | null }
Run.thinking?: ThinkingBlock[]
```

`frontend-module/core/stream.ts`：`events` 数组加入三个 thinking 类型；`Change` 增加 `block_index`、`duration_ms`；`applyChange` 以 `(reply_id, block_index)` 寻找或创建块，增量追加 `text`，finished 写入 `duration_ms`；新 `run.accepted` 初始时 `thinking: []`。缺失 `thinking` 的旧快照按 `[]`。思考事件与 `answer.delta` 使用同一条 `seq` 校验／去重，不需要另一套逻辑。

`frontend-module/components/StepTrace.tsx` 改为唯一的合并步骤区：

- 先用 `run.thinking ?? []` 渲染 thinking 块（每块一个 `RichMarkdown`，不传 `citations`），随后保留现有 `run.tools` 与 `confirmations` 项。
- 若只有工具、没有 thinking，继续走现有默认标题「已执行 N 项步骤」与自动收起规则。
- 有 thinking 时：默认展开，不随后续正文出现而自动收起；用户点击标题才切换。标题计算：streaming 且尚无 answer/structured_output →「正在思考」；有 answer/structured_output →「已思考（用时 N 秒）」；终态且没有 answer/structured_output →「已停止」；没有 `duration_ms` 时省略秒数。耗时 = 所有 thinking 块 `duration_ms` 之和 / 1000 四舍五入、最少 1 秒。
- 无 thinking 时完全不渲染思考区。思考开始后，`TurnItem.getWaitingMessage` 不再输出通用「正在处理并核验请求…」占位。
- 用 `ThinkingTrace.tsx` 的展示标记与样式（可保留为内部子组件）进入同一折叠区；不再在 `TurnItem` 里另放一个独立 `ThinkingTrace`。

样式沿用 chat demo 的尺寸与层级（34px 标题、16/14px 图标、16px 圆点容器内 5px 圆点、1px 竖线、内容 22px 左缩进、次要色小号 Markdown），但颜色全部使用 `.agent-chat-root` 的现有变量，进入深色主题同样成立。thinking 的标题按钮要带 `aria-expanded`。`style.css` 中可沿用当前 `thinking-trace` 类名。

## 数据结构

```
// 已提交 SSE 事件
thinking.started  -> { reply_id, block_index }
thinking.delta    -> { reply_id, block_index, text }
thinking.finished -> { reply_id, block_index, duration_ms? }

// Run 快照（同时用于 /api/sessions/{sid} 与 /api/runs/{rid}）
thinking: [{
  reply_id, block_index, text, duration_ms?
}]
```

排序规则：先按 `run.reply_ids` 中的 reply 顺序，再按 `block_index`。`block_index` 只在同一 reply 的 thinking 块内连续编号，不与正文块序号共享；空文本块不进入快照。

持久化：沿用 `log_session_event` 事件表；新事件类型加入 `store.append` 白名单。thinking 文本和现有公开事件一样随会话保留，不新增表，不设 TTL。

模型能力配置建议值：`MODEL_CHAT_FORMATTER=openai|deepseek`（默认 `openai`）；thinking 生成参数经现有 `extra_body` 转发，不新增数据库列或接口字段。

## 关键流程

### 正常一轮：思考 → 正文

1. 模型请求带 `extra_body.thinking` 发出。
2. AgentScope 生成 `THINKING_BLOCK_START/DELTA/END`；`_receive` 依次 `emit` 三类 thinking 事件。
3. `RunOutput` 把边界事件和按阈值封批的 delta 送入同一 writer 队列，`store.append` 分配会话 seq；在线订阅收到已提交事件，补读按 seq 回放。
4. `content.project` 聚合 `run.thinking`；`public_run` 增发该字段，前端 reducer 更新 thinking 块。
5. 前端 `StepTrace` 在回答上方展示标题「正在思考」；完成且有正文后换为「已思考（用时 N 秒）」。

### 工具轮次

thinking 块 1 → 工具事件 → thinking 块 2 → 正文。同一回复的 thinking 按 block_index 排序；不同回复按 reply_ids 顺序排序。UI 只保证同一折叠区中 thinking 块在前、工具步骤在后，不做真实步骤顺序混排（已明确 out of scope）。

收到工具结果后再次请求模型时，DeepSeek 要求上次 assistant 消息的 `reasoning_content` 一并回传；`DeepSeekChatFormatter` 负责当前运行的上下文，`service.rebuild` 负责跨轮已交付历史。

### 停止、失败、超时

`thinking.started` 后没有 `thinking.finished` 时，没有可靠时长，不显示秒数。运行进入终态且 `answer`/`structured_output` 都为空时，标题为「已停止」。已在 `output` 路径排队的 thinking 事件仍照常落库；`drain` 因计入 `outstanding` 不会提前返回，超时收尾不会卡住。

### 断线重连与刷新

重连先按快照重建 `run.thinking`，再从游标补读已提交 thinking 事件（同现有 answer.delta 语义）；`stream.ready` 只用于 answer.preview 的 `through`，与 thinking 无关。快照中已合并进去的文本按 `run_id` 归一，不重复附加。

### 模型能力未声明或旧数据

未声明 DeepSeek 能力时保持 `OpenAIChatFormatter`；没有 thinking 的 run/旧快照按空数组处理，不渲染思考区。

## 测试设计

沿用既有两个最高切缝，不引入第三套专用接口：

1. **离线 FastAPI/API 切缝**：用 `with_model` 模拟模型流（可返回 `reasoning_content`），通过 `POST /api/runs` 创建运行，用 `replay`/live SSE 读事件，用 `GET /api/runs/{rid}` 与 `GET /api/sessions/{sid}` 读快照，并用 `request` 捕获模型请求体。复用 `backend/tests/framework/test_timeouts.py`、`test_live_stream.py`、`test_store.py`、`test_knowledge_required.py`、`test_knowledge_history.py` 的夹具与断言风格。
2. **浏览器契约切缝**：在 `test-host/tests/framework/contract.spec.ts` 用 `controlledStream` 推 SSE 帧并断言页面可见文本、按钮 `aria-expanded`、折叠/展开、默认展开状态与标题文案；复用现有 StepTrace 的 contract 测试方式。
3. **构建门禁**：`test-host` 的 import 边界检查、TypeScript 编译与 `vite build`。

新增/调整的用例：`thinking.started/delta/finished` 在模拟 reasoning 流下的事件顺序、字段和 `run.thinking` 文本；`duration_ms` 累加及缺省；停止／失败无正文的「已停止」；重连补读与快照一致；thinking delta 批处理边界；默认请求带 thinking 参数且 `MODEL_GENERATION_PARAMS` 可覆盖；`MODEL_CHAT_FORMATTER=deepseek` + `tools` 时后续请求 messages 含历史 `reasoning_content`，默认 OpenAI 格式不包含；前端合并区标题、默认展开、手动折叠、纯工具行为不变。

旧测试的期望需要同步：以 `private-marker`／`private-thought` 断言思考文本不出现在 run、事件、日志的测试，改为「不出现在 answer，出现在 thinking 事件与快照」；`test_marker_continues_across_thinking_blocks_of_one_step` 继续成立。

## 待确认问题

无。已确认的设计决策见 [spec.md](spec.md)；剩余属于实现的命名细节（如能力配置键名），不改变行为。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-25 | 初稿 | 根据两轮 grill 的 Q1–Q14 确认方案 |
