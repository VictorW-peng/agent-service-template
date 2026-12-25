# 思考事件流与 chat demo 样式思考区

Status: ready-for-agent

2026-12-25 · 规格待评审

## Problem Statement

AgentScope 2.0.12 已经从模型流里解析出 `THINKING_BLOCK_START`、`THINKING_BLOCK_DELTA` 和 `THINKING_BLOCK_END`，但 Agent 服务模板没有把这些事件转成公开事件，也没有把思考内容写入会话快照或推送给前端。现有 `StepTrace` 只用工具调用和确认记录来生成步骤摘要，用户看不到「正在思考」或「已思考」的过程。模型请求层同样没有开启思考模式：没有声明 `thinking` 生成参数，`OpenAIChatFormatter` 还会静默丢弃 `ThinkingBlock`；而 DeepSeek 文档要求携带 `tools` 的请求必须在后续所有请求中完整回传 `reasoning_content`，否则返回 400。

用户希望像 DeepSeek Chat Demo 那样在回答上方看到一轮回答的思考过程：思考中显示「正在思考」，完成后显示「已思考（用时 N 秒）」，展开后沿圆点与竖线时间线阅读思考内容；刷新页面或回看历史仍能还原。工具步骤已有轻量折叠摘要，但思考过程与它分离，用户也分不清每一步的先后归属。

## Solution

把模型已经输出的思考内容接到现有公开事件、快照与网页对话中。思考块转成 `thinking.started`、`thinking.delta`、`thinking.finished` 三个已提交事件，并通过同一恢复游标参与补读与断线重连；`Run.thinking` 快照保存思考块文本与耗时。

前端把思考块和现有工具步骤放进同一个可折叠区：有思考时标题为「正在思考」或「已思考（用时 N 秒）」，思考块在前、工具步骤在后；全部结束而没有正文时显示「已停止」。思考区默认展开、手动折叠，纯工具轮次保留现有行为。

模型请求通过 `generation_extensions` 声明 `thinking` 并默认开启，部署可用 `MODEL_GENERATION_PARAMS` 覆盖或关闭。显式模型能力配置选择 DeepSeek 格式器；携带 `tools` 时，重建的历史上下文也回传此前已交付轮次的 thinking。

## User Stories

1. 作为对话用户，我希望模型开始思考后立即在回答上方看到「正在思考」，以便知道助手没有卡死。
2. 作为对话用户，我希望思考完成后看到「已思考（用时 N 秒）」，以便了解模型花了多少时间思考。
3. 作为对话用户，我希望「用时」只累计各 thinking 块的耗时、不含工具执行时间，以便与聊天 demo 的口径一致。
4. 作为对话用户，我希望思考区默认展开，以便直接看到过程；点击标题后可以收起。
5. 作为对话用户，我希望思考内容用 Markdown 渲染，并带左侧圆点与竖线时间线，以便长段分析仍然易读。
6. 作为对话用户，我希望一轮回答中的多个 thinking 块按原有顺序展示，以便重看完整推理过程。
7. 作为对话用户，我希望 thinking 块与工具步骤出现在同一个折叠区，thinking 在前、工具在后，以便只在需要时阅读过程。
8. 作为对话用户，我希望仅有工具调用的轮次继续显示现有的「已执行 N 项步骤」并自动收起，以便保持已验收的行为不变。
9. 作为对话用户，我希望已经开始思考却在没有正文时停止、失败或超时，标题显示「已停止」，以便知道过程没有正常完成。
10. 作为对话用户，我希望刷新、重新打开会话或断线重连后仍能读到已提交的 thinking 文本与用时，以便回看。
11. 作为对话用户，我希望会话快照、运行详情与实时订阅里的 thinking 一致，以便不同入口得到相同结果。
12. 作为对话用户，我希望一次普通问答如果没有思考内容，就不出现空的思考区，以免干扰阅读。
13. 作为对话用户，我希望思考过程不算「正文」，复制回答只复制正式回答，以免把内部推理复制出去。
14. 作为对话用户，我希望正在思考时不显示重复的等待占位提示，以免界面出现两个进度提示。
15. 作为使用深色主题的用户，我希望思考区沿用现有主题变量，在明暗主题下都清晰可读。
16. 作为使用键盘的用户，我希望思考区标题是可聚焦的按钮并带 `aria-expanded` 状态，以便展开和收起。
17. 作为部署负责人，我希望听思考模式默认开启，并能通过部署配置覆盖为关闭，以便无需改代码切换。
18. 作为部署负责人，我希望用显式模型能力配置选择 DeepSeek 格式器，而不是靠模型名或 URL 猜测。
19. 作为接入 DeepSeek 的开发者，我希望携带 `tools` 的后续请求完整回传历史 `reasoning_content`，以免 API 返回 400。
20. 作为对话用户，我希望后续追问重建上下文时包含此前成功轮次的 thinking，而失败或已停止的轮次不推进历史。
21. 作为对话用户，我希望模型在思考期间仍然能触发既有的流空闲超时识别，以便超时语义不变。
22. 作为对话用户，我希望大量思考增量不会逐条写库造成卡顿，而是和正文按同一规则合并。
23. 作为对话用户，我希望思考事件按会话序号排序，断线后按既有订阅游标补读，不丢不重。
24. 作为对话用户，我希望本轮思考与新提问的思考彼此独立，不互相串联或覆盖。
25. 作为对话用户，我希望已停止或中断的思考块没有完整结束时间时不显示虚假的秒数。
26. 作为维护者，我希望 thinking 的公开事件名、字段和快照形状是一份稳定契约，以便前后端独立演进。
27. 作为维护者，我希望思考内容不参与知识引用编号校验，也不改变现有引用和结构化终稿的行为。
28. 作为维护者，我希望旧的快照没有 `thinking` 字段时按空列表处理，保证向后兼容。
29. 作为维护者，我希望既有的「思考文本不公开」断言被新契约更新，相关知识引用跨 thinking 块的测试继续成立。
30. 作为对话用户，我希望思考区域沿用 chat demo 的视觉：图标、箭头、圆点与竖线、次要色小号 Markdown，并支持手动折叠。

## Implementation Decisions

### 范围与公开性

- 本特性覆盖「模型思考流」：从模型请求参数、AgentScope 事件转换、公开 SSE 事件、会话快照与读回，到前端思考区展示。
- thinking 原文作为公开数据：写入公开事件日志并出现在会话/运行快照中，可随会话存续被回看；不做摘要或脱敏过滤。
- 不改知识引用、结构化终稿、操作确认、运行用量审计或其他业务功能；不为思考过程新增前端开关或 `/runs` 请求字段。
- 不做 thinking 与工具按真实时间的严格混排；顺序只有「thinking 块在前，工具步骤在后」。

### 公开事件

新增三类已提交事件，并沿用现有会话内 `seq` 与 `id: {session_id}:{seq}` 去重、补读与断线恢复：

| 事件 | 字段 | 说明 |
| --- | --- | --- |
| `thinking.started` | `reply_id`, `block_index` | 一个 thinking 块开始 |
| `thinking.delta` | `reply_id`, `block_index`, `text` | 增量思考文本 |
| `thinking.finished` | `reply_id`, `block_index`, `duration_ms`（可省略） | 一个 thinking 块结束 |

- 块以 `reply_id` + `block_index` 为身份。`block_index` 是该回复内 thinking 块的独立序号（从 0 开始），不得改变或复用正文块序号：现有正文 `block_index` 被知识引用核验依赖。
- `duration_ms` 由 AgentScope 事件的 `created_at` 起止时间计算（毫秒，非负取整）；无法取得或为 0 时不伪造，省略该字段。
- 不增加 thinking 的预览帧和运行内序号；思考文本从已提交事件流读取。
- 既有正文与工具事件字段不变；`thinking` 事件字段经过现有公开字段白名单后才能发到客户端。

### 快照

`Run` 新增 `thinking` 数组，并同时出现在会话快照与 `GET /api/runs/{rid}`：

```
interface ThinkingBlock {
  reply_id: string;
  block_index: number;
  text: string;
  duration_ms?: number;
}
Run.thinking: ThinkingBlock[]
```

- 按 `reply_ids` 的回复顺序与 `block_index` 排序；不包含空文本块；缺失字段的旧快照按 `[]` 处理。
- 成功运行在终态快照里要从 SDK 读回的 `ThinkingBlock` 补入 thinking，避免只在事件有而读完最终回复后又丢失。
- 思考文本与正文、工具相同，都是快照派生结果；快照仍只含已提交数据。
- 思考文本不传 `knowledge.verify_text`，不计入引用编号状态；已有的「引用编号可跨 thinking 块连续」行为保持不变。

### 持久化与写入调度

- `thinking.started` / `thinking.delta` / `thinking.finished` 加入可持久化运行事件白名单，写入 `log_session_event`，用现有订阅与补读机制分发。
- `thinking.delta` 与 `answer.delta` 共享同一个串行 writer 队列，按同一批量阈值合并：约 100ms 或 4 KiB 或 64 段封批。一个 thinking 块在换块、结束或收尾时提前封批。`thinking.started` / `thinking.finished` 边界事件即时入队。
- 为了让思考和正文保持先后顺序，thinking 事件入队前先封存已积累的正文批；写入路径不得在 `emit` 中阻塞等待此前正文批的完成，否则正文回执被阻塞时会卡住模型循环和超时收尾。`drain` 需要同时等待已提交事件队列与未确认正文片段清空。
- `answer.preview` 的编号体系保持不变，thinking 事件不占用其序号。

### 模型参数、能力与历史

- 新增 Pydantic 生成参数扩展 `thinking`，取值 `{type: "enabled" | "disabled"}`；配置默认 `{"type": "enabled"}`，通过 `MODEL_GENERATION_PARAMS` 可覆盖，`null` 可取消该字段。
- 生成参数通过 `extra_body.thinking` 发送给模型；只对明确声明支持该格式的模型生效。
- 用**显式模型能力配置**选择格式器：显式声明为 DeepSeek 能力时使用 `DeepSeekChatFormatter`，未声明时保留现有 `OpenAIChatFormatter`。不得根据 `OPENAI_MODEL` 或 `OPENAI_BASE_URL` 推断。
- DeepSeek 文档要求：请求携带 `tools` 时，后续所有请求必须完整回传历史轮次的 `reasoning_content`，否则返回 400；未带 `tools` 时可忽略。重建会话上下文时，为进入历史的成功轮次附带对应 thinking 块并回传其 `reasoning_content`。失败、停止或中断轮次按既有规则不推进历史起点。
- 不为思考增加新的前端开关或运行字段；部署通过 `MODEL_GENERATION_PARAMS` 与能力配置控制。

### 前端展示

把现有工具步骤区与新的 thinking 块合并为同一个可折叠区：

- 有 thinking 时按块顺序渲染在折叠区前部，后面紧跟现有工具步骤（及确认记录等现有步骤内容）。
- 标题按状态显示：思考中且尚无正文 →「正在思考」；有最终正文或结构化结果 →「已思考（用时 N 秒）」；已开始思考但运行进入终态且没有正文/结构化结果 →「已停止」；缺少耗时时只显示「已思考」或「已停止」，不显示虚假秒数。
- 「用时 N 秒」为所有 thinking 块 `duration_ms` 之和取整（最少 1 秒），不含工具执行时间。
- 有 thinking 的折叠区默认展开，且不会因正文开始而自动收起；纯工具轮次继续保留「已执行 N 项步骤」以及正文出现后自动收起。
- 没有 thinking 时不渲染思考区；思考开始后抑制原有的通用等待占位提示。
- 排版参考 Chat Demo：标题行 34px、思考图标 16px、箭头 14px、左侧圆点 5px（16px 容器）与 1px 竖线、内容左缩进 22px、次要色小号 Markdown。颜色、字体使用现有主题变量；使用可聚焦按钮与 `aria-expanded`。
- 思考内容渲染不挂知识引用角标；「复制回答」只复制正文。

## Testing Decisions

测试以 API／SSE 与浏览器可见行为为最高切缝，断言外部可观察结果，不断言内部状态字段或具体组件实现。

- 离线 FastAPI 测试（现有 `with_model`、`wait_run`、`replay` 辅助）：模型流返回 `reasoning_content` 后，SSE 必须出现按序的 `thinking.started`、若干 `thinking.delta`、`thinking.finished`；`run.thinking`、会话快照和补读结果包含相同文本与 `duration_ms`，`answer` 不含思考文本。
- 兼容性测试：旧快照没有 `thinking` 时前端按空数组处理；既有 knowledge 的引用标记可跨 thinking 块连续（`test_knowledge_required`）且思考文本不参与引用校验。
- 超时／停止收尾测试：正文回执被阻塞时 thinking 事件不能造成 writer 永久等待；停止或超时后仍能收尾并保留已提交 thinking。复用 `test_timeouts.py` 与 `test_live_stream.py` 的场景形态。
- 批处理测试：多个 thinking 增量按既定阈值合并成已提交事件，块结束、换块或收尾时提前封批，不丢文本、不重复。
- 模型请求测试：默认请求体带 `extra_body.thinking`；`MODEL_GENERATION_PARAMS` 覆盖后去掉该字段；能力配置为 DeepSeek 时格式器回传历史 `reasoning_content`（包括带 `tools` 的后续请求），未声明时保持 OpenAI 格式。
- 前端契约测试（现有 `controlledStream` + Playwright contract）：收到 thinking 事件后显示「正在思考」；完成后显示「已思考（用时 N 秒）」；可点击折叠和再次展开；有工具时同一折叠区且 thinking 在前；纯工具行为不变；「已停止」标题出现。
- 构建门禁：测试宿主的导入方向检查、TypeScript 编译与 Vite 生产构建必须通过。
- 更新旧不变量的测试：原先断言推理文本不出现在 run、回放、日志的测试要改为断言它只出现在 `thinking` 事件／快照中、不出现在 `answer` 中。

### 验收清单

- [ ] 模拟模型返回 reasoning 后，实时订阅依次收到三类 thinking 事件，文本与顺序正确。
- [ ] 刷新／重连／运行详情／会话快照中的 `thinking` 与实时内容一致，且带 `duration_ms`（可得时）。
- [ ] thinking 增量按近似 100ms／4 KiB／64 段批量提交，块边界提前封批。
- [ ] 默认请求体包含 `extra_body.thinking: {type: "enabled"}`；`MODEL_GENERATION_PARAMS` 可关闭。
- [ ] 能力配置为 DeepSeek 且带 `tools` 时，后续请求包含历史 `reasoning_content`；未配置能力时使用 OpenAI 格式。
- [ ] 前端显示「正在思考」「已思考（用时 N 秒）」「已停止」；默认展开可手动折叠；无思考时不渲染。
- [ ] 有 thinking 的合并区 thinking 在前、工具在后；纯工具轮次的「已执行 N 项步骤」和自动收起保持不变。
- [ ] 被阻塞的正文回执不会卡死模型循环、超时收尾与思考事件写入。

## Out of Scope

- thinking 与工具／正文按真实时间顺序的严格混排。
- 前端 thinking 开关、按运行覆盖 thinking 参数。
- 思考内容摘要、压缩、脱敏、TTL 或按保留期清理。
- 非 DeepSeek 供应商的专有 reasoning 协议适配。
- 知识引用、结构化终稿、操作确认、用量审计与运行详情 UI 的其它改造。
- 为 thinking 单独增加实时预览通道或序号规则。

## Further Notes

- 本规格更新了现有「推理内容不公开」的约定：`test_timeouts.py` 与 `test_knowledge_history.py` 中「推理文本不出现在 run/事件/日志」的断言必须改写成只约束 `answer`，thinking 事件与快照则必须出现思考文本。
- 实现完成后要同步 `docs/current/agent-service.md`（事件契约、快照字段）与 `docs/current/web-chat.md`（思考区展示）；这里只写规格，不改文档。
- 现有工作区已有一版未提交的 thinking 事件与 `ThinkingTrace` 初版实现；它只覆盖了事件转发、快照、独立 ThinkingTrace 与测试更新，尚未包含本规格追加的模型参数、模型能力配置与 formatter／历史回传、合并区、批处理与「已停止」。实施时以本规格为准，差异按对比后补齐。
- 没有待确认问题。
