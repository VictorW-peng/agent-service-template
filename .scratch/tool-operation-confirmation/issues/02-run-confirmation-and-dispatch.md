# 02: 运行内确认与执行控制

Status: done

Blocked by: 01 工具操作策略与结果规则统一声明

## 交付目标

用户可在同一运行中逐项决定是否操作，断线后能从另一入口继续处理。拒绝报修后仍可获得分析建议，后续业务写入全部受限。同意后仍可在派发前停止。

## 分工与接口

使用 01 的绑定结果，让模型和业务主动调用共用运行内等待、排队、授权复核和一次性派发许可。由本单按 §8、§9 一次定义任务 09 的双库结构及版本，落地决定、事件、必要审计和本次写入预留。向 03 交接操作标识、派发和结算证据，由 03 完成跨重试核实及双库升级恢复验收。核实能力接通前，遇到可能已发出的写入不得重发。04 接入 MCP 写入，任务 10 负责界面。

**规格依据**　[故事 1～20、24～26、29～30、37](../spec.md#user-stories) · [决策 1～5、8](../spec.md#implementation-decisions) · [验收清单](../spec.md#验收清单)

**设计依据**　[§5 运行接口](../design.md#5-运行模块的接口与存活期) · [§6 派发点](../design.md#6-各渠道的交接点) · [§7 公开接口](../design.md#7-任务-10-对接契约) · [§8 事务与事件](../design.md#8-状态表和事务) · [§9 迁移](../design.md#9-迁移部署和回退) · [§10 执行流程](../design.md#10-从请求到实际交接) · [§16 内部检查](../design.md#16-内部约束与故障注入)

## 验收

本单汇总 A02、A06、B01、B02、B03、B04、B05、C01、C02、C03、C04、C05、C06、I03、I04。用可控模型、两个用户和可计数的工具，经 HTTP、会话快照及 SSE 验证。

- [x] **A02、B01 请求**　模型与业务调用均先授权。实测四种策略组合，无权时无请求。待决定时运行仍为 `running`、占用当前会话，写入次数为零。两条同码报警可凭动作、对象、关键参数和影响区分。摘要失败只拦本次调用，原参数不公开。
- [x] **B02、B03、B04、I03 决定与重连**　断线后本人可跨入口补读和提交。并发首个有效决定与相同重交返回 200，相反决定或失效未决项 409，错配或他人请求 404，非法输入 422。模拟事务回滚、通知或响应丢失，核对游标连续、决定事件仅一次、旧事件不激活请求。同意且复核通过仅派发一次，拒绝零派发。
- [x] **A06、B05 公开边界**　已处理项从待确认中移除，历史区分用户决定和执行事实。对照 01 基线，确认不扩大模型或用户的可见范围，转换失败不重调。事件、详情与历史无原始参数、凭证、内部身份、授权依据或用量。
- [x] **C01、I04 排队**　独立直接读可并行。上一项未取得结果时，下一项确认及直接写入均不越序。等待不占用连接或业务事务，嵌套调用不死锁。
- [x] **C02、C03 拒绝与时限**　分别拒绝和等待单项过期，核对原因及本地、直连、脚本、业务事务和正式归档的写入限制。数据库拒绝只读事务中的写入。分析、会话保存和审计可继续，必要归档受阻时运行失败且追问起点不变。验证默认 120 秒、部署配置、整轮期限优先、等待不扣工具时限，无人处理不自动同意。
- [x] **C04、C05 复核**　改变工具、对象、参数或原阈值后旧同意无效，仍需办理时重新确认，已达目标则跳过。无订阅者时也复核。等待中或派发前撤权、核验异常及业务复核失败均不派发，按现有授权规则停止受影响的交付。
- [x] **C06、I04 停止**　在等待、同意后复核、HTTP 预查与写请求之间、SDK 线程交接、脚本输入、异步流关闭和事务提交处控制停止时机。派发前停止零写入，派发后保留实际回执。停止和整轮超时均不自动撤销或重发。

## 验证记录

Windows、Python 3.13，后端目录执行 `./service.ps1 test -q`，下列测试名相对 `tests/framework/`。分批按节点选择，计数有交叉。

| 覆盖 | 证据 |
| --- | --- |
| A02、A06、B01～B05、C01～C05 | `test_confirmation_api.py`、`test_timeouts.py::TimeoutSettingsTests` 通过。新增 `test_confirmation_flow.py` 16 例分批通过。API 发起、同一用户 Cookie 决定，两个同意 200 只执行一次，反向决定 409，异主和错配 404，无效请求 422。拒绝、过期和无权零写入。两项读取同时执行，直接写等第一笔写完才放行，第二条同码报警再单独确认。条件 80 改 85 生成新请求，目标达成后未写。无订阅时撤权、同意后撤权、授权故障和业务复核异常均未派发。整轮 1.8 秒优先于单项 30 秒。等待超过 SDK 0.2 秒且丢失唤醒时仍按已提交决定执行。 |
| I03、B02～B05 | `test_operation_store.py` 5 例通过。并发相反决定只落一项，回滚无事件，丢失响应可重读，先失效再停止，绑定不符和重复消费均未放行。会话权限、普通和实时 SSE、配置检查合批 59 项通过，监听端口子进程读取 stderr 失败一例，设置 PYTHONUTF8=1 后单例通过。 |
| A06、C01、C02、C06、I04 | `test_tool_policies.py` 12 例、14 子项通过。导入、本地操作与模型、结果、工具授权相关选例 32 例、46 子项通过。批准后转换失败未重发，异步流关闭后未确知写入保留未知。直连和工具授权 29 例、14 子项通过。覆盖 HTTP 预查与交接之间停止、未标记和重复请求、重定向重放、工作线程迟到。 |
| C02、C03、C06、I04 | 脚本 16 例、事务 9 个离线用例通过。脚本副本替换、放行输入前停止、归档提交前停止均无写入，提交响应丢失后禁止后续写入。拒绝或过期后只读可用，必要归档受阻时运行失败且追问起点不推进。专用 PostgreSQL 17.12 只读实测通过，写语句被拒绝（25006）。 |
| 交接 03 | SQLite 格式 8。专用 PostgreSQL 从 0008 到 0009，连续两次 upgrade、verify 均通过，原有 22 行运行标识及状态不变。隔离 schema 升级路径、知识与确认降级保护通过。确认预留与执行分开，03 负责中断、未知写入和核实。 |

## 实施分工与共享接口

- 主代理负责双库、HTTP、runtime 协调器、公开值对象及综合验收。适配器通过 `attempt.operations` 使用同一协调器，按 `runtime.contracts.BoundCall` 组装。原有 authorize 与 prepare 在 `call.authorize()` 一并执行，`call.revalidate()` 仅复核，返回当前 Permit。两者均为无参异步回调。
- 本地工具实施者负责 `agentscope/operations.py`、`results.py`、`tool_access.py`、`policies.py`、`tools/audit.py` 的共享适配和模型原因传递。提供 `async with controlled(attempt, invocation, policy, source, arguments, *, authorize, revalidate, version=None) as permit`，内部创建 BoundCall 并调用 `async with attempt.operations.execute(call) as permit`。在 authorize 前入队，确保异常和取消都调用原有 finish_error，正常结束由渠道 finish，所有出口结算后再释放占位。给 Invocation 加 operation_id，进入后取自 permit.operation_id。ToolCallRef 与 ToolAuditView 支持 operation_id 关键字。各渠道从 runtime.errors 引入 OperationNotExecuted，模型只传固定安全原因，业务代码可捕获。
- 直连实施者负责 `agentscope/direct.py`、HTTPX 扩展及 SDK 工作者交接。脚本与事务实施者负责 `agentscope/skills/`、`agentscope/service.py`、`agentscope/events.py`、Run.transaction，注入 attempt.operations = accepted.operations。事务用 `async with operations.transaction(readonly=readonly)` 包裹数据库工厂，在提交前 `await operations.before_commit()`。公共导出由主代理统一处理。
- 渠道 `await permit.arm()` 返回最新 Permit，紧邻实际交接处 `permit.claim(lambda: invocation.dispatch(...))` 同步执行。HTTP 预查 `await permit.revalidate()` 不消费。写操作拿到原始结果后在 invocation.finish 前 `invocation.upstream_state = permit.classify(result)`，只读不赋值。取消、超时及无回执时保持未核实，03 接入查询。通过 `permit.context` 取 OperationContext。04 接入 MCP，02 期间 MCP 写入继续禁用。

跨平台配置补验通过。WSL2 CentOS10 自带 Python 3.12.13 从独立工作树的 backend 直接加载无外部依赖的配置模块，核对 `read_example`、`load_environment`、`TimeoutSettings`。确认超时缺省 120 秒，临时 .env.test 中 2.75 秒生效，进程变量 7 秒优先，非数、无穷、零、负数、非法文本均拒绝。Linux 仅测试配置加载，未在该解释器中启动后端。

开发自审补验。`9167771` 的 `test_confirmation_flow.py -k 'cancelled_wait or refusal_blocks or stop_or_revoke or run_deadline'` 8 项通过，单次取消后原确认不能再决定，拒绝先落库时后续直写仍被封锁。`cbc00be` 的 `fast/test_runtime.py::LifecycleTests -k stop` 2 项通过，停止响应丢失时核对当前状态，再按已提交事实通知执行器。

B05 `26603c2`，`test_confirmation_audit.py`、`test_write_reconciliation.py`、`fast/test_observation.py` 的公开历史、审计与核实相关选例 8 项通过。SQLite 的 `test_late_settlement_updates_unknown_history_once` 与 `test_lost_direct_response_restores_authorized_result_once_and_preserves_transport` 3 项通过。显式受理时间转 UTC，允许公开的摘要随确认保存，无效字段为空，原始返回值和后续查询明细未进入确认历史，公开摘要未进入独立审计。
