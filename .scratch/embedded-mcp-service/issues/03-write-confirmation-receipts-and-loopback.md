# 03: 入站写确认防重放、自动回执注册、同仓双实例自环回归与清理旧脚本

Status: ready-for-agent

Blocked by: 02: 工具编译、`/mcp` 安全隔离与只读七阶段调用管线

## What to build

打通跨 Agent 写操作共享的完整安全与幂等闭环，建立单仓双实例全链路自动化自环回归，并彻底清理依赖外部兄弟仓库的旧跨仓脚本：

1. **写工具强校验与自动注册 `get_operation_receipt`**：在工具编译与启动预检阶段强制要求——凡暴露任意 `WriteOperation` 工具，必须配置 `BusinessApp.mcp_receipt_provider`（提供 `ResultSource`、动态授权与按 `(application_id, subject_kind, subject_id, operation_id)` 隔离的异步 `lookup`），缺失直接阻止装配；存在暴露写工具时自动在 `/mcp` 注册只读工具 `get_operation_receipt(operation_id)`，返回与本仓出站消费端精确兼容的 `OperationReceiptResult`（无记录与越权统一返回 `found=false, receipt=null`，禁止泄露对象存在性）。
2. **入站写确认消费、多实例防重放与写派发守卫**：在调用管线中落地完整写入保护——服务账号（`service`）调用写工具一律拒绝；强制校验合法 `app/operation_id`（缺失或非法返回 `INVALID_ARGUMENT` / `not_sent`）；在 SDK 参数转换前基于原始 JSON 计算规范 `args_digest`；需确认写工具强制核验 `app/confirmation` 并经 `DBMCPStore` 原子消费 `t_mcp_confirmation_jti`（重放、错配、过期或同库多实例并发重放均返回 `CONFIRMATION_INVALID` / `not_sent`，执行失败或取消绝不退回），低风险免确认写工具必填 `app/operation_id` 但免 `app/confirmation`；将源端 `OperationConflictError` 映射为 `OPERATION_CONFLICT` / `not_sent`，并在执行期通过 `before_http`（强制写请求标记与单次写派发）及 `on_write_dispatch`（自动承接 `CallRunner.run_*(write=True)`）精确追踪派发与完成证据，完整写入 `log_tool_audit`。
3. **同仓双实例自环回归与删除 `scripts/joint_mcp/`**：构建单仓 `pytest` 双实例自环集成套件，由应用实例 A（真实出站 `RunTools`、`MCPTransport`、`StandardSigner`、`mcp_operations`、`mcp_receipts`）直连应用实例 B（真实入站 `/mcp`），完整覆盖静态直连、双用户交错权限、15 项错误码映射、写确认同意/拒绝/改参/重放/指纹冲突、模拟响应丢失自动经 `get_operation_receipt` 恢复与双端审计对账；同时**彻底删除旧跨仓脚本目录 `scripts/joint_mcp/`**，不保留历史兼容壳。

## 规格与设计依据

- **规格依据**：[用户故事 6、7、11、15、18、19、20、24](../spec.md#user-stories) · [实现决策 5、6、8（自环回归与删除旧脚本）](../spec.md#implementation-decisions) · [验收清单 EM05、EM06（写审计）、EM08](../spec.md#验收清单)
- **设计依据**：[§2.2–2.3 存储与管线](../design.md#23-工具编译与入站调用管线深度模块-mcptoolruntime) · [§4 回执协议](../design.md#4-公开扩展接口appextensions) · [数据结构 §1–3](../design.md#数据结构) · [关键流程 1–2 写确认与响应丢失恢复](../design.md#2-同仓双实例写确认响应丢失与回执恢复闭环)

### 对后续工单的交接契约

- 向 `05` 提供完整的写工具暴露、自动 `get_operation_receipt` 与双实例自环测试能力，供设备集成示例直接接入并验证。

## 验收

本单承接 `EM05`、`EM06`（写审计）与 `EM08`。

- [ ] **写工具启动期强校验与自动回执隔离（EM05）**：暴露任意 `WriteOperation` 工具而未配置 `BusinessApp.mcp_receipt_provider` 时在启动和生产预检阶段直接失败；配置后自动注册 `get_operation_receipt(operation_id)`，验证同主体命中返回完整 `OperationReceiptResult`，无记录与跨应用/跨主体查询统一返回 `found=false, receipt=null`。
- [ ] **入站写确认消费、多实例防重放与写守卫（EM05）**：验证服务账号调写工具被拒；验证缺失/非法 `app/operation_id` 返回 `INVALID_ARGUMENT`、`OperationConflictError` 返回 `OPERATION_CONFLICT`；验证需确认写工具缺确认返回 `CONFIRMATION_REQUIRED`，原始参数篡改/过期/错受众/同实例重放/双应用实例共享库重放均返回 `CONFIRMATION_INVALID` 且失败/取消后 `jti` 不退回；验证低风险免确认写工具必填 `app/operation_id` 且免 `app/confirmation`；验证 `@direct_tool(resource=...)` 写工具的 `before_http` 单次派发守卫与 `on_write_dispatch` 证据追踪正确生效。
- [ ] **双端写入与回执审计对账（EM06）**：验证入站写工具与 `get_operation_receipt` 调用均落盘 `log_tool_audit`（含 `effect`、`confirmation_mode`、`operation_id`、`request_id`、`upstream_state`），不写入 `t_write_operation` 且不含 JWT 原文。
- [ ] **同仓双实例自环回归与删除旧 `scripts/joint_mcp/`（EM08）**：应用实例 A（出站）直连应用实例 B（入站 `/mcp`）的自环集成测试全部通过，覆盖静态绑定、双用户权限、15 项错误码映射、写确认同意/拒绝/改参/重放/指纹冲突、模拟响应丢失自动查回执恢复与双端审计对账；`scripts/joint_mcp/` 目录已彻底删除，全仓无对 `joint_mcp` 的失效引用。
