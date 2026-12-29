# 05: 有界写入与正文预览保序

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: [04 思考事件与状态恢复](04-thinking-events-and-recovery.md)

## 交付目标

存储变慢时，用户在线阅读或重连都不会先看到排在思考步骤之后的正文。写入恢复后内容不重不漏，停止和失败时不会误报成功。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 持久化与写入调度](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#持久化与写入调度)、[设计第 1、2、4 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D04](../design-review.md#问题总览)。

沿用单个有序写入任务。仅通过受信测试入口验证可选说明，生产环境没有默认说明来源。来源、活动块和整轮可见范围必须在交付前确定。06 可独立使用相同契约的模拟帧。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A06 注入未经授权、知识检索、受限工具结果、待核验或权限不明场景，验证仅保留阶段。测试空说明、NUL、不可编码文本及超过 256 KiB 的单次输入，确认整次舍弃且不回显，不影响正常正文。
- [x] A06 用中文跨 UTF-8 边界及可控计时器验证 100 毫秒、4 KiB、64 片任一阈值触发封批。切换类型或块、遇边界和收尾时先封批，旧计时器不影响新批。工具、确认和回复保存前等待此前写入。
- [x] A06 阻塞回执并持续输入正文、说明及纯边界事件。核对未封批、排队和写入中合计不超过 1,024 项及 256 KiB，边界计费、关闭信号有预留容量，确认后只释放一次。
- [x] A06 模拟 SDK 重投、丢回执重试及同会话不同运行使用相同块号。验证来源键包含运行、类型和首片序号且不超过 128 字符，重复提交复用冻结载荷和原键，同键异内容报冲突。
- [x] A07 阻塞思考结束写入，接收正文 1、2 后重连。在线和补读均不抢先预览，释放后先收到结束再收到已提交正文 1、2，正文 3 可恢复预览。验证正常正文预览、去重和快照一致。
- [x] A07 在容量耗尽时分别模拟停止、超时、撤权、永久写错和进程中断。等待方可退出，收尾独立处理已接收前缀，撤权不再发帧。写入无法确认时通知重连，重启仅恢复已提交数据，无死锁或假终态。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A06　`test_thinking.py`、`test_knowledge_history.py`、`test_committed_stream.py` 覆盖无生产来源、受限上下文、伪造来源、空说明、NUL、不可编码字符和超限输入，均无未授权说明。
2. A06　受信测试源验证 100 毫秒计时器、64 片、4 KiB 中文分片、切块、换类型和收尾。正文持续输入按首片启动计时，工具与回复保存等待前序提交。
3. A06　`test_inflight_batch_counts_towards_both_limits_until_confirmed` 与纯边界压力场景核实在途计费、容量阻塞及关闭唤醒。共享预算为 1,024 项和 256 KiB。
4. A06　`test_description_timer_and_same_block_in_two_runs`、SDK 重投和丢回执用例验证同会话两运行同块号、来源长度、重试复用及同键异载荷冲突。
5. A07　`test_thinking_receipt_blocks_live_and_reconnected_preview` 阻塞结束回执。两个连接均先收到结束再收到已提交正文 1、2，正文 3 恢复预览。
6. A07　`test_committed_stream.py` 覆盖停止、超时、撤权、永久写错与服务关闭，阻塞生产者可退出，无假完成。结合重启用例验证只恢复已提交前缀。
