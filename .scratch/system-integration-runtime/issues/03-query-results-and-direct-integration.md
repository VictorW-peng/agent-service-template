# 03: 受控查询限额、结果元数据模型与直连工具守卫／审计融合

Status: done

Blocked by: 02: 有界并发调用器、阻塞线程隔离与无状态受控 HTTP 客户端

## What to build

完成系统集成底座面向业务工具层的完整闭环，使业务开发者可以用统一范式开发受控读/写工具并与现有 Agent 运行时、直连守卫、确认账本与独立审计无缝衔接：

1. **受控查询限额与严格结果模型**：交付 `QueryLimits`（`validate_requested`、`select`/`apply` 与严格游标 `collect`）和严格结果模型（`ResultSource`、`ResultMeta`、`build_result_meta`、`PageInfo`、`TruncationReason`、`ListResult[T]`），确保真实业务数据时间（未知必为 `null`）、条数/总数一致性、游标防重防漏以及派生子任务调用结束后禁止再构造 `ResultMeta` 的安全不变量。
2. **直连工具托管资源升级与安全守卫协同**：为 `@direct_tool` 新增可选 `resource="资源名"`（与 `http=` 互斥，启动期校验已注册工具引用的资源名合法且存在），运行期注入受控 `HttpClient` 并挂载完整延迟单次写 `request_guard`（支持 `read_request_extensions` / `write_request_extensions` 先读后写）；对未指定 `resource` 的多适配器 Gateway 工具自动挂载轻量 `before_http` 守卫（复核运行态、主体、委托并禁止只读工具携带写扩展标记），同时保证在 `business.router` 中直接调用同一 `HttpClient` 不受阻。
3. **规范异常统一映射与零退化兼容**：交付 `BusinessError` 与单一纯映射函数 `classify_integration_error`，在进程内直连和本地工具执行路径自动将 `DependencyError`、`BusinessError` 与 `CapabilityUnavailableError` 精准映射至 `log_tool_audit`（安全 `reason`、`upstream_state`、`request_id`）、`t_write_operation` / `t_tool_confirmation`（`unknown` 自动触发回执核对与后续写阻断，`not_sent`/`rejected` 准确回写状态）以及脱敏模型/用户提示；同时完整保留存量 `@direct_tool(http=...)`、普通 `local_tools` 与 `ToolResultRule` 行为向后兼容。

## 规格与设计依据

- **规格依据**：[用户故事 8、11–14、16–18](../spec.md#user-stories) · [实现决策 4（直连守卫衔接）、5、6](../spec.md#implementation-decisions) · [验收清单 SI04（直连守卫部分）、SI05、SI06、SI07](../spec.md#验收清单)
- **设计依据**：[§2.2–2.3 直连无环接缝与异常局部性](../design.md#22-httpclient-与直连-request_guard-的无环接缝) · [§4 公开扩展接口](../design.md#4-公开扩展接口appextensions) · [数据结构 §2–3 不可逆撤销与异常映射表](../design.md#3-核心数据结构与异常映射表) · [关键流程 2 进程内直连与异常结算](../design.md#2-进程内直连工具调用受控-httpclient--callrunner-与异常结算)

### 对后续工单的交接契约

- 向 `05` 提供完整的受控查询、结果元数据、直连托管资源与读写异常结算能力，供四数据源防腐层参考示例直接演示。
- 向特性二（`embedded-mcp-service`）预留 `IntegrationFailure`（15 项 `PublicErrorCode`）、`IntegrationCallContext` 与严格结果模型契约，零重复实现。

## 验收

本单承接 `SI04`（直连守卫部分）、`SI05`、`SI06` 与完整 `SI07`。

- [x] **受控查询限额与游标防错（SI05）**：验证 `validate_requested` 在 I/O 前拒载超限请求（`QUERY_LIMIT_EXCEEDED` / `not_sent`）；验证 `select`/`apply` 与 `collect` 在 `truncate` 与 `reject` 模式下的裁剪与拒绝行为；验证非布尔 `has_more`、缺失游标、重复游标、空页宣称有下一页及矛盾 `total` 均抛出 `DEPENDENCY_INVALID_RESPONSE`。
- [x] **结果元数据与列表模型不变量（SI06）**：验证 `ResultMeta` 强制至少 1 个业务来源、带时区或 `null` 的 `data_time`、UTC `generated_at` 与活动调用公开 `request_id`；验证无活动调用上下文或工具结束后在子任务中调用 `build_result_meta` 抛 `RuntimeError`；验证 `ListResult[T]` 的条数、总数与截断原因全部不变量校验。
- [x] **直连托管资源与双向守卫协同（SI04）**：验证 `@direct_tool(resource="...")` 与 `http=` 互斥且在启动期校验资源名；验证其与 `read_request_extensions` / `write_request_extensions` 协同实现写工具单次派发预留与授权委托复核；验证普通 Gateway 工具中通过 `current_resource` 调用 `HttpClient` 时同样复核运行/主体/委托且拦截只读工具发出写扩展标记，而在 `business.router` 中调用同一 `HttpClient` 正常通过。
- [x] **规范异常到审计、写账本与脱敏反馈映射（SI06）**：端到端验证进程内工具抛出 `DependencyError`（覆盖 `QUERY_SCOPE_DENIED`、`DEPENDENCY_TIMEOUT`、`CONCURRENCY_EXCEEDED` 等）、`BusinessError` 与 `CapabilityUnavailableError` 时，`log_tool_audit` 准确落盘安全 `reason`、`upstream_state` 与 `request_id`（不泄露异常原文或资源名）；`unknown` 状态向模型与用户附带“执行结果未知，请勿自动重试”提醒，且在写工具场景自动触发回执核对与本轮写阻断，`not_sent` / `rejected` 按实回写 `t_write_operation` 与 `t_tool_confirmation`。
- [x] **存量工具向后兼容（SI07）**：回归既有 `@direct_tool(http=...)`、普通同步/异步 `local_tools`、写操作确认与 `ToolResultRule` 测试套件，确认无行为退化。

## 验证记录

- 集成分支：`feat/system-integration-runtime`（实现提交 `c732781`，合入 `3ebd4c3`，代码评审修复 `c972318` 与审计回归修正 `5b85c7d`）
- 关联测试：`.\.venv\Scripts\python.exe -E -X utf8 -m pytest -q tests/framework/test_mcp_acceptance.py tests/framework/test_mcp_operations.py tests/framework/test_integration_direct_tools.py tests/framework/test_confirmation_audit.py tests/framework/test_write_reconciliation.py tests/framework/test_direct.py tests/framework/fast/test_imports.py` → 121 passed, 138 subtests passed；`tests/framework/fast/` + 直连与确认全套 359 passed, 2 skipped (Linux-only)
