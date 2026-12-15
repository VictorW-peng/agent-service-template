# 20: 原生 Agent 与工具接入

Status: done

Blocked by: [19 运行协调与恢复](19-run-lifecycle.md)

## 交付目标

开发者在同一个聊天助手上通过 AgentScope 原生声明、中间件或 Agent 子类定制每轮执行。工具调用按授权运行，用户能看到允许公开的结果及必要步骤成败。验证只使用中性测试配置。

**负责人**　Codex（工单 20）

**共享接口**　保留 `app.extensions` 的公开声明及每轮能力。SDK 适配层构造原生工具和每轮绑定，工具目录提供调用、复核和审计。继续使用既有调用标识、公开事件与历史结构，使本工单可以在原聊天页面上独立验证。

**规格与验收**　[用户故事 6–12、15、19–26](../spec.md#user-stories) · [分层验收](../spec.md#分层验收) · [对应项 02、06–10、15–21](../design.md#验收对应表)

**设计章节**　[业务开发者使用的接口](../design.md#3-业务开发者使用的接口) · [SDK 适配与工具授权](../design.md#4-sdk-适配与工具授权) · [工具调用、审计与公开视图](../design.md#3-工具调用审计与公开视图) · [从流式回答到业务成功](../design.md#2-从流式回答到业务成功) · [测试接缝与正式入口](../design.md#测试接缝与正式入口)

## 验收

- [x] **原生扩展**　用同一助手的临时声明分别接入原生 `AgentData`、`MiddlewareBase` 和 `Agent` 子类。至少一次从正式入口加载，核对每轮绑定、模型多次推理中的预查复用、流式回答、定向停止、状态保存与跨会话隔离。
  - **结果**　无示例模板在 `app.business` 导出临时声明，经 `app.main:app` 启动真实 SDK、SQLite 与可控模型。两会话四轮中 `run_for`、中间件提示词与保存回调的运行标识一致。`test_extensions` 覆盖多轮推理复用和停止。
- [x] **工具职责与授权**　用中性函数和受控 MCP 端点核对本地注册、精确版本、重名和撤权。分开验证 `tools` 与 `modelTools` 的实际收件记录、发送前复核与重连。SDK 工具包装只在适配层构造。
  - **结果**　`test_catalog`、`test_local_tools`、`test_tool_boundary` 与 `test_mcp_acceptance` 验证本地和远端重名、精确版本、模型子集、发送前撤权、重连及收件。SDK 包装位于 `framework/agentscope/tools.py`。
- [x] **公开结果**　核对网页原有详情、HTTP、SSE、重连与历史中的调用标识、发起方、来源和状态。隐藏原始预查结果，分别验证允许的摘要、未配置摘要、摘要失败、拒绝和结果未知。审计无私有标记或凭据。
  - **结果**　临时本地函数与 `chatOptions.renderers` 经真实入口展示，刷新后仍显示自定义结果。`test_mcp_acceptance`、`test_stream_calls` 和浏览器契约核对公开内容、调用配对、异常、拒绝及私有信息隔离。
- [x] **可选输入和路由**　用不透明引用验证上下文校验、授权、切换后重试和撤权。仅在声明后挂载相对路由，通过运行与路由两种公开事务入口读写测试记录，核对独立提交、回滚与过期调用拒绝。业务代码无需穿透运行存储。
  - **结果**　`test_business_context`、`test_business_routes` 与 `test_business_database.TransactionTests` 验证授权、原引用重试、可选路由、两种事务提交与回滚、过期访问拒绝。
- [x] **必要步骤**　暂停、失败或取消保存后的回调，核对正文可读、终态和成功起点。已写入但确认丢失后，测试回调用原始运行标识查重。连续重试、事务重试和重新手动提问分别符合约定。
  - **结果**　`test_archive` 及 `test_runs` 验证暂停、取消、失败与终态事务重试。丢失确认后连续重试按 original_run_id 只写一次，手动重提产生新写入。
- [x] **恢复默认配置**　撤下测试声明后复跑后端回归和正式网页问答，核对无需工具、业务凭据、上下文、专属路由和业务数据。模板内没有新增领域规则或演示应用。
  - **结果**　撤销临时声明并重建。无示例派生仓库后端 179 项通过、3 项需 PostgreSQL。正式网页与 HTTP 再次交叉问答，`/api/app` 和模型请求均无工具，无业务上下文、路由或表声明。

## 合入前评审复验

- [x] `test_invalid_local_tool_schema_fails_before_serving_requests` 使用真实 SDK 构造不支持的参数类型，应用装配失败并指出 `local_tools` 下的函数名。
- [x] `test_business_summary_is_the_only_public_mcp_result` 经 `run.call_mcp` 验证未配置摘要、选择性公开、摘要函数抛错。运行查询、会话历史、SSE 与审计均不含私有标记和凭据。两项均纳入无示例后端回归。
- [x] 二次复审增加 `test_local_tools_must_accept_sdk_keywords_without_being_called`。启动预检按 SDK 生成的必填和全部参数分别绑定签名，拒绝仅限位置参数和未绑定实例方法，接受带可选关键字参数的异步函数。验证期间未调用工具。
