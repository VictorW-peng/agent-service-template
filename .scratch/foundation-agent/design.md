# 第二批 · Agent 对接设计

## 模块与接口

后端从 [business.application](../../backend/app/business/__init__.py) 经 [bootstrap](../../backend/app/bootstrap.py) 装配。[默认助手](../../backend/app/business/agent.py) 未声明 `access`，也没有台账工具。按[业务扩展指南](../../docs/business-agent.md#开发业务-agent)在 `backend/app/business/` 提供可选装配，分别接入 `BusinessApp.access`、`local_tools` 与结果处理钩子。身份适配可独立保留，替换台账示例不影响登录。建议派生组合沿用 `AGENT_BRIDGE_ENABLED=true` 显式装配，即使 local 也选 `AGENT_AUTH_MODE=required`，缺少服务信任配置拒绝启动。保留模板单人开发模式原用途。

[RequestAccess](../../backend/app/framework/api/access.py) 在解析正文前校验。默认前缀下 `/api/health` 只探活，`/api/business` 下检查应用准入，`/api/app`、运行、历史与事件还检查助手准入。Java 内部操作只由 Agent 出站调用，不挂到 [business.router 或公开 API](../../backend/app/framework/api/app.py)。第四批可替换 `resolve/decide` 背后的实现，继续使用同一套运行逻辑和验收样例。

## 数据结构

### 给应用仓的最小输入

以应用仓 [v1 传输与共用样例](../../../app-project-templates/.scratch/foundation-agent/design.md#传输与共用样例)及[错误与目标表](../../../app-project-templates/.scratch/foundation-agent/design.md#决策与失效)为准。2026-12-27 平台已确认此约定。三项内部 POST 仅向固定的 `AGENT_BRIDGE_BASE_URL` 发送，服务头 `X-Agent-Service-Token` 独立注入。沿用[首批认证与防护](../../../app-project-templates/.scratch/foundation-local/design.md#会话与请求)，不扩展四个公共操作。

01 提供 `app.business.access.build_access(client)` 和异步方法 `client.in_use(*, user_id, session_ref, run_id, invocation_id)`。四项为字符串，客户端固定查询范围。方法返回经过校验的在用工装列表，每项含整数 id 和名称 name。明确拒绝抛出 `PermissionError`，无法核验抛出 `RuntimeError`，均不得带回敏感原文。02 注入等价替身开发，05 组合实际客户端和工具。

| 操作 | 需要的语义 |
| --- | --- |
| resolve | 每个受保护 HTTP 请求只转交本应用 Cookie 或 API Bearer 之一，以及校验所需的原请求方法、Origin、网页标记。返回稳定成员 ID 和同次登录稳定、不同登录不同的非空 `session_ref`。不能把内部 POST 当作原网页的写方法。 |
| decide | 受信应用和环境、成员、原登录引用、白名单目标。复核该次登录、到期、成员状态及当前授权，区分拒绝和无法核验。受限许可须能标识原数据范围，历史复用核对原范围。判定不取台账。 |
| 只读台账 | 再核服务身份、原登录和当前助手及 `business:example:query` 权限。只返回获准的在用项标识及名称，支持关联 `run_id`、`invocation_id`。由 Java 从 [ExampleService](../../../app-project-templates/java-backend-template/app-business/src/main/java/com/app/business/example/service/ExampleService.java) 的结构化状态筛选，公开列表的 `description` 仅供展示。 |

服务鉴别独立于用户凭据，限定受信目标、应用和环境。Java [TokenService](../../../app-project-templates/java-backend-template/app-core/src/main/java/com/app/core/web/service/TokenService.java) 已按次缓存及撤销登录，Agent 不解析令牌或直读缓存。单独的服务凭据、成员编号或引用均不授权业务。后台复核及查询不携带原始用户凭据。引用只供服务端复核，禁止进入公开响应、模型、历史、日志与审计。

### 访问映射

将稳定十进制成员 ID 映射成 `Login(principal=Principal(user_id=...), session_ref=...)`。[AccessTarget](../../backend/app/framework/runtime/contracts.py) 只映射样例列出的字段，不发送原始上下文。原始用户凭据只在 resolve 短暂使用。

- `app` 要求当前成员，`agent` 另查 `business:agent:use`。允许返回 `Permit()`。助手权和 `business:example:query` 分开判定，管理操作始终留在管理区。
- `tool` 只认模型发起、无参的 `("local", "app.business.tooling", "list_in_use_tooling")`，校验 `run_id` 和两项权限。只接受 `scope_ref=tooling:in-use:v1`。按样例用 `Permit(scope_ref=..., delegation=login.session_ref)` 经[本地调用上下文](../../backend/app/framework/agentscope/results.py)传递原登录引用。这里的 `delegation` 仅供 Java 复核，不能当用户凭据或授权结论。缺引用拒绝，禁止 `public=True`。
- `reuse` 按 `run_id`、`origin_run_id`、带原类别的 `source`、`initiator` 与原 `scope_ref` 检查完整覆盖。拒绝则丢弃混合快照。重建时排除失权范围的旧回答、工具结果及引用，用户能回看不代表模型可再使用。异常停止。未声明的 `object/data/tool/knowledge_manage` 等一律拒绝。页面对象仅定位，本例无需传入台账或用户信息。

## 关键流程

### 运行和工具

1. [原登录和订阅](../../backend/app/framework/runtime/events.py)已有定期复核，默认间隔 15 秒，单轮共享 5 秒预算。[BoundAccess](../../backend/app/framework/runtime/run_access.py) 重查用过的范围，[运行管理](../../backend/app/framework/runtime/runs.py) 按 `same_login` 关闭失效登录。保留按应用及成员归属的历史。重点补测同成员不同登录的待确认决定，现有 `UserRuns.decide` 直接调用存储，不能只靠网页标记。
2. 模型通过既有工具发现调用 `local_tools` 中的无参 `ReadOnly` 函数。只把 Java 已核验的 `items` 用作本次名单依据。示例问法在交付前按本轮查询结果生成名单，未成功取数不发布模型猜测或预览。其余对话沿用原流程。复用[工具调度与结果复核](../../backend/app/framework/agentscope/operations.py)、[逐次确认与审计](../../docs/current/agent-service.md#工具操作确认与写入恢复)。

### 对话挂载

[模块入口](../../frontend-module/index.ts) 已导入样式。React 的 [模块注册](../../../app-project-templates/react-frontend-template/src/app/modules/registry.ts) 和 [身份通知](../../../app-project-templates/react-frontend-template/src/app/modules/ModuleIdentityBridge.tsx) 由宿主接线。同一 `ChatProvider` 配置 `baseUrl={paths.apiBaseUrl + "/agent"}`、默认 `same-origin`、`getAuthHeaders={() => ({"X-App-Client": "browser"})}`，不读取 Cookie。身份过渡先遮断旧内容并调用 `resetChatIdentity()`，同步清空宿主选择，复核成功才重开。兼顾同成员重新登录，不只比较成员编号。

`ChatOptions.onIdentityInvalidated` 是可选的宿主通知。仅当前身份请求的 401 或 409 `viewer_changed` 触发，分别传入 `unauthenticated` 或 `viewer_changed`。覆盖首次打开、普通请求和订阅。旧回包、单资源拒绝和其他冲突不触发。宿主复核当前登录，不自动退出。

- 台账用 `useChatBinding({key: "ledger"})` 和受控 `<ChatDrawer binding={binding} open={open} onClose={onClose} />`。同一绑定可供 `ChatPanel` 或 `ChatWidget`，独立页才配 `ChatPage` 的 `home` 与路由。仅 API 无模块、导航和相关依赖。
- [Vite](../../../app-project-templates/react-frontend-template/vite.config.ts) 已支持优先将 `<base>api/agent/*` 重写至 `/api/*`，需启用 Agent 目标。生产代理同序，保留查询串、对应凭据、Origin、网页标记、`X-Chat-Viewer` 和 `Last-Event-ID`。关闭 SSE 缓冲和缓存，网页入口剥离 `X-Agent-Service-Token`，两条代理均不得访问根 `/mcp` 或内部接口。
- [现有依赖表](../../docs/business-agent.md#宿主前端的四处接入点)与 [test-host 清单](../../test-host/package.json) 为准。复用 React/DOM，补齐 11 个直接运行包及两项类型依赖，含异步导入，不需要 `react-markdown`。应用仓提供 `combinations/react-agent/` 清单和锁，初始化器按选项装配，不复制测试宿主。

## 测试设计

[01](issues/01-access.md)、[02](issues/02-ledger.md)、[03](issues/03-runtime.md)、[04](issues/04-chat.md) 可按各自替身并行，应用仓共用样例约束 01、02 的传输实现。[05](issues/05-composition.md) 独占组合入口，汇总 [A1–A6](spec.md#testing-decisions)。各单先复现缺口，通过已有能力能满足的场景只补证据。纯文档阶段只核内容与链接。

## 应用标识映射

**平台已确认。** [service_identity()](../../backend/app/framework/config/settings.py) 从 `AGENT_PRINCIPAL_ID` 和 `AGENT_ID` 派生内部编号，经 [AgentService](../../backend/app/framework/agentscope/service.py) 和 bootstrap 写入 `AccessTarget.app_id`。该编号继续用于运行、存储与历史。启用对接时必须显式配置 `AGENT_ID`。适配层先核对目标属于当前内部运行域，再以固定的 `AGENT_ID` 填写服务间 JSON 的 `app_id`。它与应用后端的 `AGENT_BRIDGE_APP_ID` 完全相同。样例用 `tools-agent`。缺失、错绑或目标运行域不符时拒绝，不能用来自页面、模型或用户参数的标识覆盖。
