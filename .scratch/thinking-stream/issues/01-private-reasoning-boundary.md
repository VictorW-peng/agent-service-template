# 01: 修复原始推理泄露

Status: done

> 仅记录旧版验收。新要求见[修订规格](../spec.md)，后续修复见[评审交接](../review.md)。

Blocked by: None (can start immediately)

## 交付目标

用户在实时订阅、断线补读和历史详情中只能看到获准公开的信息。先切断工作区试作将原始推理送入公开事件及从 SDK 回复补回原文的两条路径。SDK 私有记录仍按既有规则管理。

## 依据与分工

按 2026-12-26 用户确认的修订设计拆单。见[规格 · 范围与公开性](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#范围与公开性)、[设计第 1、2、3、6 节](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#模块与接口)及[设计复核 D01](../design-review.md#问题总览)。

本期没有获准的说明来源。原始推理只用于识别模型进展，不进入公开队列、知识校验器或诊断异常。向 04 提供统一的事件白名单与历史读取规则。02 独立处理后续模型输入。

## 验收

对照[规格验收清单](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#验收清单)与[测试设计](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/design.md#测试设计)，按下列场景逐项记录结果。

- [x] A01 分别向两种推理字段、仅模型可见的工具结果和必查知识注入私有标记。检查新写入的公开事件、普通及实时 SSE、补读、运行详情和会话快照，均无标记。恢复试作中被反转的保密断言。
- [x] A01 在仅有推理增量时核对空闲超时仍刷新。用跨思考段引用、未引用标题和无效引用验证正文核验、编号及结构化终稿不受干扰。
- [x] A01 检查常规日志、本地请求调试和异常输出，不含推理原文。存在私有上下文时省略整组消息。复制内容由 06 在浏览器核验。
- [x] A02 构造含私有原文的旧 SDK 回复和无可信版本的旧说明事件。重启后快照忽略原文，补读以相同序号和块身份返回空文本帧，下一帧游标连续。外部伪造来源版本无效。
- [x] A02 在订阅登记后、补读中及有待发内容时模拟撤权或复核失败，确认清空队列、发出 access.closed，之后不再交付。

## 验证记录

2026-12-26 · 代码 `948cabd`，见[验证汇总](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/.scratch/thinking-stream/spec.md#实施验证)。以下顺序与验收项一致。

1. A01　`test_thinking.py`、`test_tool_results.py`、`test_knowledge_history.py` 分别注入两种推理、隐藏结果和临时知识。公开事件表、普通与实时补读、详情和快照未检出私有标记。
2. A01　`test_timeouts.py`、`test_knowledge_required.py`、`test_knowledge_structured.py` 验证推理独占时段仍有进展，跨块引用与结构化证据检查通过。
3. A01　`test_private_tool_context_never_reaches_debug_logs_or_subscribers` 捕获标准输出与日志，调试请求省略消息。冲突异常不回显原文。复制见 06。
4. A02　`test_restart_masks_legacy_replay_and_filters_checkpoints` 在临时 SQLite 写入含长推理的旧 SDK 状态及未标记旧事件，重启后详情和快照一致，两种补读保留空帧与连续游标。`test_approved_descriptions_share_limits_and_retry_without_duplicate_text` 拒绝伪造来源。
5. A02　`test_revocation.py`、`test_live_stream.py` 和 `test_committed_stream.py` 覆盖订阅登记、复核超时、积压和在途撤权，关闭后无补发。
