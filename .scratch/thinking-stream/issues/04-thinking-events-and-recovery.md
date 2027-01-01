# 04: 思考事件与状态恢复

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: [01 修复原始推理泄露](01-private-reasoning-boundary.md)

## 交付目标

用户在真实思考开始后能看到进度。调用方刷新、断线或切换运行详情后，能恢复同一段思考的活动、完成或中断状态。没有信号时保持原有问答行为。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 公开事件](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#公开事件)、[设计第 1、2、3、7 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D01、D03、D05](../design-review.md#问题总览)。

交付可独立验证的订阅与快照契约。以运行、回复和块号标识思考，按会话事件序号恢复。向 05 提供边界事件和可选说明契约，向 06 提供思考、工具与确认的首次公开序号。发布时遵循 08 的客户端先行顺序。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A04 模拟空块、重复、孤立、迟到信号和多回复交错。仅本次业务回复第一条非空增量触发一次 thinking.started，匹配结束只发一次 thinking.finished。每个回复从 0 编号，正文编号和预览序号独立。
- [x] A04 对同块 SDK 起止时间验证毫秒差。缺失、非法、时区不可比较、倒序或不足 1 毫秒时省略耗时，正常结束仍为 finished。停止、失败或重启恢复后未结束块为 interrupted，不补造结束。
- [x] A04 对照实时与普通订阅、按游标补读、会话快照及运行详情。只从已提交公开事件投影，保留空文本活动块和 start_seq。无事件的旧运行为空数组，即使 SDK 终稿不一致也不补录。
- [x] A04 核对三种事件仅输出约定字段，序号来自 SSE ID，默认无说明、无思考预览。重复帧忽略，旧空帧只推进游标，缺口、非法身份或不可能的状态变化触发快照恢复。
- [x] A08 按设计示例在序号 45 刷新并继续补读。核对工具按调用身份、确认按请求身份保留首次公开序号，逆序完成、确认转决定均不换位。只有决定的记录采用决定序号，旧条目允许缺序号。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A04　`test_sdk_empty_duplicate_and_interrupted_thinking` 与 `test_interleaved_replies_number_their_own_thinking_blocks` 覆盖块号 0、空块、重复、迟到和交错回复，每个回复单独编号。
2. A04　`test_only_positive_comparable_durations_in_whole_milliseconds` 验证缺失、非法、反序、混合时区、亚毫秒和 1,001 毫秒边界。整数计算保留精度。未结束块在超时或中断后标记 interrupted。
3. A04　`test_interleaved_steps_recover_order_and_hide_text`、旧 SQLite 重启与实时订阅用例核对快照、详情和事件的 start_seq。SDK 读回不补录思考。
4. A04　`test_live_stream.py` 与浏览器契约覆盖字段白名单、空帧占位、重复、缺块号、孤立结束与游标缺口。非法变化恢复快照。
5. A08　浏览器从游标 45 恢复，重复 45 被忽略，补读 46–48 后显示 3 秒。`test_confirmation_flow.py`、逆序工具完成与确认转决定用例核对首次公开顺序，旧条目缺序号时置后。另以 project 投影仅含决定的记录，保留决定序号 31，SDK 终稿中的孤立思考未补录。
