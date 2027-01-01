# 02: 隔离历史思考与上下文预算

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: None (can start immediately)

## 交付目标

用户正常追问、重试或权限变化后继续对话时，系统只复用允许保留的上下文。旧轮次推理再长也不会挤占本次窗口，工具调用和结果仍能正确配对。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 模型参数、能力与历史](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#模型参数能力与历史)、[设计第 6 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D01、D03](../design-review.md#问题总览)。

从检查点和模拟模型请求独立验证。普通与知识运行都清理成功状态副本，旧状态在窗口选择前清理。保留角色、消息标识、授权依据和工具配对。不得用公开步骤补齐模型历史，也不新增原始推理存储。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A02 对普通和知识运行分别执行保存、重启、追问、重试、摘要和受控回读。检查下一次请求、检查点、摘要及长期记忆输入，旧推理和临时知识均未回流。
- [x] A02 模拟撤权、不可证明安全的旧摘要和旧回读材料，验证按已交付历史重建。失败、停止、中断不更新成功起点，重试从原问题起点重新授权。
- [x] A05 仅改变旧检查点内推理长度，使未清理时会超窗。对比两组请求、SDK 长度提示、双路估算取大值、可压缩历史选择与摘要次数，结果一致。已产生的模型用量不扣减。
- [x] A05 离线验证带工具未调用、单次、连续和并行工具续接。默认格式器剔除不会发送的思考块，保留调用配对与角色，不原地修改当前回复。
- [x] A05 用模拟协议验证本轮确需回传的内容计入预算。压缩、卸载后仍超窗时在发送前报告 ContextCapacityExceeded，不截断或重跑工具。实际路由要求额外回传时交 08 记录并另行评审。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A02　`test_thinking.py`、`test_memory.py`、`test_knowledge_history.py`、`test_context_readback.py` 检查保存、重启、追问、重试、压缩和回读。普通工具续接时记忆钩子也只收到清理后的消息。
2. A02　`test_history_access.py`、`test_runs.py` 和 SQLite 重启用例覆盖权限变化与旧摘要、回读引用不可证明时的重建。失败、中断与停止均保留原成功起点。
3. A05　`test_private_length_does_not_change_sdk_hint_or_request_budget` 比较长度 1 和 50,000 的推理，SDK 提示和请求估算一致，保留 321 个报告输出 token。长旧检查点追问只发两轮业务请求，无额外摘要。窗口临界线见 `test_context_window.py`。
4. A05　`test_tool_chain_memory_cannot_see_private_reasoning`、并发续接、工具发现和并行结果用例验证原消息、调用配对和角色，默认请求不含推理。
5. A05　`test_required_protocol_field_over_window_stops_before_tool_continuation` 在测试格式器内模拟必需的大字段，发送前拒绝超窗，工具只执行一次。`test_combined_results_keep_question_and_exact_values_and_fail_only_if_required_input_exceeds_window` 覆盖摘要及卸载后的边界。真实协议见 08。
