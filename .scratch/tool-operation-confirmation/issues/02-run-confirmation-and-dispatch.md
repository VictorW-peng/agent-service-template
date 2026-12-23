# 02: 运行内确认与执行控制

Status: ready-for-agent

Blocked by: 01 工具操作策略与结果规则统一声明

## 交付目标

用户可在同一运行中逐项决定是否操作，断线后能从另一入口继续处理。拒绝报修后仍可获得分析建议，后续业务写入全部受限。同意后仍可在派发前停止。

## 分工与接口

使用 01 的绑定结果，让模型和业务主动调用共用运行内等待、排队、授权复核和一次性派发许可。由本单按 §8、§9 一次定义任务 09 的双库结构及版本，落地决定、事件、必要审计和本次写入预留。向 03 交接操作标识、派发和结算证据，由 03 完成跨重试核实及双库升级恢复验收。核实能力接通前，遇到可能已发出的写入不得重发。04 接入 MCP 写入，任务 10 负责界面。

**规格依据**　[故事 1～20、24～26、29～30、37](../spec.md#user-stories) · [决策 1～5、8](../spec.md#implementation-decisions) · [验收清单](../spec.md#验收清单)

**设计依据**　[§5 运行接口](../design.md#5-运行模块的接口与存活期) · [§6 派发点](../design.md#6-各渠道的交接点) · [§7 公开接口](../design.md#7-任务-10-对接契约) · [§8 事务与事件](../design.md#8-状态表和事务) · [§9 迁移](../design.md#9-迁移部署和回退) · [§10 执行流程](../design.md#10-从请求到实际交接) · [§16 内部检查](../design.md#16-内部约束与故障注入)

## 验收

本单汇总 A02、A06、B01、B02、B03、B04、B05、C01、C02、C03、C04、C05、C06、I03、I04。用可控模型、两个用户和可计数的工具，经 HTTP、会话快照及 SSE 验证。

- [ ] **A02、B01 请求**　模型与业务调用均先授权。实测四种策略组合，无权时无请求。待决定时运行仍为 `running`、占用当前会话，写入次数为零。两条同码报警可凭动作、对象、关键参数和影响区分。摘要失败只拦本次调用，原参数不公开。
- [ ] **B02、B03、B04、I03 决定与重连**　断线后本人可跨入口补读和提交。并发首个有效决定与相同重交返回 200，相反决定或失效未决项 409，错配或他人请求 404，非法输入 422。模拟事务回滚、通知或响应丢失，核对游标连续、决定事件仅一次、旧事件不激活请求。同意且复核通过仅派发一次，拒绝零派发。
- [ ] **A06、B05 公开边界**　已处理项从待确认中移除，历史区分用户决定和执行事实。对照 01 基线，确认不扩大模型或用户的可见范围，转换失败不重调。事件、详情与历史无原始参数、凭证、内部身份、授权依据或用量。
- [ ] **C01、I04 排队**　独立直接读可并行。上一项未取得结果时，下一项确认及直接写入均不越序。等待不占用连接或业务事务，嵌套调用不死锁。
- [ ] **C02、C03 拒绝与时限**　分别拒绝和等待单项过期，核对原因及本地、直连、脚本、业务事务和正式归档的写入限制。数据库拒绝只读事务中的写入。分析、会话保存和审计可继续，必要归档受阻时运行失败且追问起点不变。验证默认 120 秒、部署配置、整轮期限优先、等待不扣工具时限，无人处理不自动同意。
- [ ] **C04、C05 复核**　改变工具、对象、参数或原阈值后旧同意无效，仍需办理时重新确认，已达目标则跳过。无订阅者时也复核。等待中或派发前撤权、核验异常及业务复核失败均不派发，按现有授权规则停止受影响的交付。
- [ ] **C06、I04 停止**　在等待、同意后复核、HTTP 预查与写请求之间、SDK 线程交接、脚本输入、异步流关闭和事务提交处控制停止时机。派发前停止零写入，派发后保留实际回执。停止和整轮超时均不自动撤销或重发。

## 验证记录

尚未实施，以上各项未执行。实施后逐项记录方法、实际结果和脱敏证据。向 03 交接已验证的迁移版本、决定竞争及派发前后故障场景。

## 实施分工与共享接口

- 主代理负责双库、HTTP、runtime 协调器、公开值对象及综合验收。适配器通过 `attempt.operations` 使用同一协调器，按 `runtime.contracts.BoundCall` 组装。原有 authorize 与 prepare 在 `call.authorize()` 一并执行，`call.revalidate()` 仅复核，返回当前 Permit。两者均为无参异步回调。
- 本地工具实施者负责 `agentscope/operations.py`、`results.py`、`tool_access.py`、`policies.py`、`tools/audit.py` 的共享适配和模型原因传递。提供 `async with controlled(attempt, invocation, policy, source, arguments, *, authorize, revalidate, version=None) as permit`，内部创建 BoundCall 并调用 `async with attempt.operations.execute(call) as permit`。在 authorize 前入队，确保异常和取消都调用原有 finish_error，正常结束由渠道 finish，所有出口结算后再释放占位。给 Invocation 加 operation_id，进入后取自 permit.operation_id。ToolCallRef 与 ToolAuditView 支持 operation_id 关键字。各渠道从 runtime.errors 引入 OperationNotExecuted，模型只传固定安全原因，业务代码可捕获。
- 直连实施者负责 `agentscope/direct.py`、HTTPX 扩展及 SDK 工作者交接。脚本与事务实施者负责 `agentscope/skills/`、`agentscope/service.py`、`agentscope/events.py`、Run.transaction，注入 attempt.operations = accepted.operations。事务用 `async with operations.transaction(readonly=readonly)` 包裹数据库工厂，在提交前 `await operations.before_commit()`。公共导出由主代理统一处理。
- 渠道 `await permit.arm()` 返回最新 Permit，紧邻实际交接处 `permit.claim(lambda: invocation.dispatch(...))` 同步执行。HTTP 预查 `await permit.revalidate()` 不消费。写操作拿到原始结果后在 invocation.finish 前 `invocation.upstream_state = permit.classify(result)`，只读不赋值。取消、超时及无回执时保持未核实，03 接入查询。通过 `permit.context` 取 OperationContext。04 接入 MCP，02 期间 MCP 写入继续禁用。
