# 06: 统一思考与工具时间线

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: [04 思考事件与状态恢复](04-thinking-events-and-recovery.md)

## 交付目标

用户在同一个步骤区按发生顺序查看思考、工具和操作确认。已确认对 ADR 0028 的局部调整，即使没有工具，只要有真实思考信号也显示过程条。完成后默认收起，待确认操作始终可处理。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 前端展示](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#前端展示)、[设计第 2、3、7 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D05](../design-review.md#问题总览)。

沿用 StepTrace 作为唯一过程入口，保留公开工具结果及业务渲染器。使用 04 的快照和可控事件流验证。说明由测试帧提供，无需等待 05。开关与偏好归 07。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A08 实施界面前先用可直接打开的 HTML 原型确认进行中、待确认、结束、异常和折叠行为。再以浏览器契约验证完整页、悬浮窗、侧栏和内嵌面板。
- [x] A08 模拟预查、并行工具逆序结束、确认转决定、过渡正文后二次思考。按首次公开序号稳定混排，未知序号按原序置后。确认卡只出现一次，折叠后仍可操作。纯工具保持原行为，无步骤不显示过程条。
- [x] A08 按终态、停止中、待确认、执行工具、活动思考、等待回答的优先级逐项验证标题。仅有明确核验信号才显示核验。失败、拒绝和中断徽标折叠后可见，过程反馈不重复。
- [x] A08 验证成功含纯结构化终稿时，仅全部正常结束且耗时有效才先累加再四舍五入至秒，最少 1 秒。1,800 和 1,200 毫秒合计 3 秒，不计工具和确认等待。记录不完整或异常终态不报总时长。
- [x] A08 验证活动步骤默认展开，转入回答和终态自动收起，再次活动可展开。手动选择在本页按运行优先，重试版本独立，刷新恢复默认。
- [x] A09 用旧快照、重复帧、游标缺口和重试版本切换核对恢复。检查明暗主题、键盘与 aria-expanded，验证导入边界、TypeScript 和 Vite 构建。
- [x] A01、A09 注入含 HTML、外链资源及引用标记的受信说明测试帧。只显示安全文本与基础 Markdown，不加载外部资源或生成引用角标。复制只取回答，无私有标记，正文引用编号不变。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A08　先离线走查 [HTML 原型](../../../docs/prototype/thinking-stream.html)。浏览器用例覆盖独立页、悬浮窗、侧栏和内嵌面板。
2. A08　预查、旧条目、逆序完成、确认转决定和过渡正文后二次思考按公开顺序显示。折叠不影响确认，纯工具与无步骤回归通过。
3. A08　控制事件逐步验证等待确认、并行工具、思考、生成、停止中及各终态。拒绝、失败与中断提示折叠后仍可见。
4. A08　历史与游标恢复用例验证 1,800 加 1,200 毫秒显示 3 秒，纯结构化短思考显示 1 秒。缺耗时、中断或失败不报总时长。
5. A08　自动展开与收起、二次活动、手动选择、重试版本来回切换和刷新默认值均通过。
6. A09　旧快照、重复帧、缺口、明暗主题、键盘与 aria-expanded 验证通过。导入边界、TypeScript 和 Vite 构建通过。
7. A01、A09　说明测试帧保留基础 Markdown，未生成图片、外链或引用角标。剪贴板与原回答一致，正文引用回归通过。
