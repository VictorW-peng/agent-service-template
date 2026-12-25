# MVP 任务 11 · 系统集成与受控外部资源运行时底座 设计

规格：[spec.md](spec.md)　｜　设计状态：已评审并实现　｜　评审人：已完成正式评审　｜　工时：已完成

评审可从[核心接口取舍](#2-核心接口取舍design-it-twice)、[模块目录与依赖矩阵](#3-目标目录改动落点与单向依赖矩阵)、[公开扩展接口](#4-公开扩展接口appextensions)、[异常映射与写状态协同](#3-核心数据结构与异常映射表)、[关键流程时序](#关键流程)或[验收覆盖矩阵](#3-验收覆盖矩阵si01si09--用户故事-124)进入。

## 模块与接口

### 1. 设计依据与现状核对

按 [spec.md](spec.md)、[术语表](../../docs/GLOSSARY.md) 和 [ADR 0029](../../docs/adr/0029-system-integration-runtime.md) 实施，修订 [ADR 0011](../../docs/adr/0011-direct-service-calls.md) 并保持存量向后兼容。经逐项对照现行代码，**未发现与已确认方向冲突的分歧**，核对出的现状差异与设计处理如下：

| 核对项 | 现状代码事实 | 本设计处理 |
| --- | --- | --- |
| 枚举命名避让 | `backend/app/framework/runtime/contracts.py` 已有内部数据类 `ExecutionState`（承载会话快照），且 `agentscope/service.py` 直接导入它。 | 对外导出的上游执行事实枚举命名为 `UpstreamExecutionState`（值域 `not_sent` / `rejected` / `completed` / `unknown`），直接对齐审计字段 `upstream_state`，消除跨层同名冲突。 |
| 直连 HTTP 客户端 | `direct.py` 在 `business.access is not None` 时按运行尝试新建/关闭 `httpx.AsyncClient`，同步函数裸用 `asyncio.to_thread`。 | 保留 `@direct_tool(http=...)` 100% 兼容；新增 `@direct_tool(resource="...")` 直接绑定受控 `HttpClient` 并复用延迟写守卫，同时支持多资源 Gateway 在普通 `@direct_tool` / `@tool_policy` 中按需取用 `current_resource(...)` 与 `CallRunner`。 |
| 写工具异常结算 | `db/operations.py:settle` 已支持按 `record.upstream_state in {"completed","not_sent","rejected"}` 更新 `t_write_operation.state` 与 `t_tool_confirmation.execution`，`RunOperations.reconcile` 仅在 `evidence.state == "unknown"` 时查回执并封锁后续写。 | 进程内捕获 `DependencyError` / `BusinessError` / `CapabilityUnavailableError` 时同步写入 `invocation.upstream_state` 与 `permit.evidence = WriteEvidence(state, "error")`，无缝复用既有写入账本与回执核对。 |
| 停机脚本窗口 | `serve.py` 硬编码 `timeout_graceful_shutdown=2`；`scripts/linux/service.sh` 固定等 30s；Windows `process-job.cs` 仅等 4s、`common.ps1` 固定等 25s；`scripts/windows/tests/RepeatedStart.Tests.ps1` 桩函数返回 3 行 `scripts.listener` 输出。 | 新增 `AGENT_SHUTDOWN_TIMEOUT_SECONDS`（默认 10s，上限 60s），`scripts/listener.py` 输出第 4 行停机秒数（脚本兼容 3 行旧桩并同步更新测试）；Linux 落盘 `.wait-seconds`，Windows 写入 `service.json` 的 `shutdownSeconds` 并传入 `TemplateProcessJob.Stop(waitMs)`。 |
| 业务升级保护 | `backend/scripts/template.py` 已按目录前缀保护整个 `app/business/`。 | 推荐业务目录 `app/business/integrations/` 与 `app/business/tools/` 天然受升级保护，无需改动挂载保护清单。 |

---

### 2. 核心接口取舍（Design-It-Twice）

按 `codebase-design` 的**深度（Depth）**、**接缝（Seam）**、**杠杆（Leverage）**与**局部性（Locality）**原则，对三处核心接口做双方案对比并给出最终选型：

#### 2.1 应用级受控资源的访问接缝

- **方案 A（构造期闭包注入，仿原 `mcp-service-template` `ModuleDefinition.register_tools`）**：由框架在资源注册后回调工厂动态构造工具函数。缺点：破坏当前 `BusinessApp(local_tools=(fn1, fn2))` 静态声明习惯，且使 `validate_local_tools`、函数身份比较（`fn in business.local_tools`）和 `create_app` 多实例测试复杂度陡增。
- **方案 B（深度运行时上下文接缝，推荐采纳）**：`BusinessApp` 新增 `resources: Callable[[ResourceRegistry], None] | None = None`，每个 `create_app()` 实例独占一份 `AppResources` 与 `ExecutionSupervisor`（零进程级可变全局单例，天然支持同进程多实例测试）；提供三个极简入口覆盖全部调用面：
  1. 工具函数及系统集成 Gateway 内：`current_resource(name: str) -> Any`（通过活动 `ContextVar` 读取，不污染工具参数与 LLM JSON Schema）；
  2. 普通业务路由（`business.router`）内：`resource_for(request: Request, name: str) -> Any`（与现有 `principal_for(request)`、`business_transaction(request)` 对称）；
  3. 业务钩子（`bind(run)` / `after_result`）内：`run.resource(name: str) -> Any`（自带 `run._check_active()` 校验）。

**选型理由**：方案 B 仅新增 1 个声明字段和 3 个单行读取接口，保持 `BusinessApp` 静态声明零破坏、工具签名零侵入、多实例零状态串扰，且后续特性二（内置 `/mcp`）只需进入同一 `ContextVar` 接缝即可零改写复用全部工具。

#### 2.2 `HttpClient` 与直连 `request_guard` 的无环接缝

- **约束**：依据 `tests/framework/fast/test_imports.py`，`framework/integrations/` 必须零 `agentscope`、零 `fastapi`、零 `sqlalchemy` 依赖；而 `agentscope/direct.py` 的 `request_guard` 需要在发包前校验当前主体、委托、读写标记并执行写操作单次 `permit.arm()` / `permit.claim()`。
- **方案 A（`HttpClient` 反向依赖 `direct.py` 或让业务手动传 guard 回调）**：要么破坏单向依赖矩阵，要么把安全守卫泄漏给每个业务调用方，丧失局部性。
- **方案 B（`IntegrationCallContext` 内部接缝 + `@direct_tool(resource=...)`，推荐采纳）**：
  - 在 `framework/integrations/context.py` 定义极小内部接缝 `IntegrationCallContext`（`run_id`、`invocation_id`、`request_id`、`operation_id`、可选异步钩子 `before_http(client, request)`、`on_write_dispatch()` 及撤销标志 `active`），由一个 `ContextVar` 承载。
  - `HttpClient` 在请求发送前仅做两件事：① 校验固定 Origin 与路径安全；② 读取当前 `IntegrationCallContext`——存在 `before_http` 时先 `await before_http(self, request)`，开启 `propagate_correlation=True` 且 Origin 匹配时附加 `X-Agent-Run-ID` / `X-Agent-Invocation-ID`。在 `business.router` 中调用时上下文为 `None`，自动跳过工具守卫与对账头，仍保留固定 Origin 与字节限流。
  - `@direct_tool` 新增可选参数 `resource: str | None = None`（与 `http=` 互斥）：
    - 指定 `resource="mes.http"` 时：函数首参仍是位置参数 `(client, /, ...)`（与原 `@direct_tool(http=...)` 签名完全一致，一行代码平滑升级），`direct.py` 从当前 `AppResources` 取出受控 `HttpClient` 并注入完整延迟写 `request_guard`（只有标记 `write_request_extensions()` 的单次请求触发 `permit.arm()` 与 `permit.claim()`，支持先读后写）。
    - `http` 与 `resource` 均未指定时（例如多适配器 Gateway 调用 `current_resource(...)`）：`direct.py` 在调用入口执行 `permit.arm()` / `permit.claim()`，同时注入轻量 `before_http` 守卫（复核运行未停、主体与委托一致、并严禁只读工具发出带 `write_request_extensions()` 的 HTTP 请求）。

**选型理由**：在 `IntegrationCallContext` 这一个极小接缝上已存在三个真实适配器（`agentscope` 进程内调用、`business.router` 直调、特性二 `/mcp` 入站调用），严格遵守“一个接缝服务多适配器”原则，且零破坏既有依赖矩阵。

#### 2.3 上游异常分类的统一局部性

- 在 `framework/integrations/errors.py` 收口唯一的纯映射函数 `classify_integration_error(exc) -> IntegrationFailure | None`，统一处理 `DependencyError`、`BusinessError` 与 `CapabilityUnavailableError`（含子类）。
- `agentscope/direct.py` 与 `agentscope/results.py`（本地工具）共用同一个异常记录辅助路径，避免在两个执行适配器中重复编写审计字段、安全文案与 `unknown` 提示拼接逻辑；同时 `IntegrationFailure` 的 15 项 `PublicErrorCode` 直接为特性二 `/mcp` 失败信封复用。

---

### 3. 目标目录、改动落点与单向依赖矩阵

以下路径以 `backend/` 为根，`F/` 表示 `app/framework/`。

#### 3.1 新增框架集成层（`app/framework/integrations/`）

| 文件 | 职责与核心模块 |
| --- | --- |
| `F/integrations/__init__.py` | 包入口与清晰导出边界。 |
| `F/integrations/errors.py` | `DependencyErrorCode`、`UpstreamExecutionState`、`PublicErrorCode`、`DependencyError`、`BusinessError`、`CapabilityUnavailableError`（及 `Disabled`/`NotReady`/`Startup` 子类）、`IntegrationFailure` 与统一映射函数 `classify_integration_error`。 |
| `F/integrations/policy.py` | 不可变 `ExecutionPolicy`、硬上限常量、`with_overrides` 与从环境变量构造默认策略的解析校验函数 `load_execution_policy` / `resolve_shutdown_timeout`。 |
| `F/integrations/context.py` | 内部接缝 `IntegrationCallContext`、`integration_call_context(...)`、`current_integration_context()`、`current_resources()` / `app_resources_context(...)`、`current_resource(name)`（退出作用域或跨取消后立即失效）。 |
| `F/integrations/blocking.py` | `BlockingExecutor`：有界 `ThreadPoolExecutor`，每次提交复制 `ContextVar` 快照，跟踪真实在途工作数，支持异步 `wait_idle()` 与非阻塞 `aclose()`。 |
| `F/integrations/runner.py` | `CallRunner`（单调 `budget()`、并发准入与排队、`run_async`、`run_blocking` 延迟归还名额、`finish_with` 延迟收尾）与全局 `ExecutionSupervisor`（统一绝对停机排空预算）。 |
| `F/integrations/resources.py` | `ManagedClient` 协议、`CapabilityStatus`、`AppResources`（按序 `start()`、失败回滚、逆序 `close()`、就绪判断与非敏感状态快照）、`ResourceRegistry`（名称校验、暴露应用 `execution` 与 `environment`）。 |
| `F/integrations/http.py` | 无状态受控长连接池 `HttpClient`（固定 Origin、路径/头/标量参数校验、流式增量解压字节上限拦截、禁重定向/禁 Cookie/禁环境代理、集成 `IntegrationCallContext.before_http` 与 `propagate_correlation` 对账头透传、支持 `extensions`）。 |
| `F/integrations/query.py` | `QueryLimits`、`QueryPage`、`QueryWindow`（`validate_requested`、`select`/`apply`、`collect` 严格游标与总数完整性校验）。 |
| `F/integrations/results.py` | `ResultSource`、`ResultMeta`、`build_result_meta`、`PageInfo`、`TruncationReason`、`ListResult[T]`（全部严格 `extra="forbid"` 与不变量校验）。 |

#### 3.2 既有框架与脚本改动落点

| 文件 | 改动内容 |
| --- | --- |
| `app/framework/config/environment.py` | `CONFIG_KEYS` 新增 11 个集成策略与停机配置键；新增 `resolve_shutdown_timeout(environ)`（纯标准库，供运行时与 `scripts/listener.py` 共用）。 |
| `app/framework/config/settings.py` | 读取并校验 `shutdown_timeout` 与应用级默认 `ExecutionPolicy`（供 `bootstrap.py` 与 `serve.py` 使用）。 |
| `app/framework/config/health.py` | 保持既有 `--check-health` 校验兼容（HTTP 200 且 `status="ok"`、`model_configured=true`），不因新增 `resources` 字段误报。 |
| `app/framework/extensions.py` 与 `app/extensions.py` | 导出集成层全部公开类型及 `current_resource`、`resource_for`；`BusinessApp` 新增 `resources` 字段；`Run` 新增 `resource(name)`；`DirectTool` / `direct_tool` 新增 `resource: str | None = None`（与 `http` 互斥）；`DirectCallError` 扩展可选安全 `message`、`code` 与 `execution_state` 属性（保留原有 `kind` 构造完全兼容）。 |
| `app/bootstrap.py` | `validate_business` 校验 `business.resources` 签名；`_runtime_settings` 解析并校验 `ExecutionPolicy`、`shutdown_timeout` 及已注册 `@direct_tool(resource=...)` 引用的资源名合法性；`lifespan` 创建应用专属 `ExecutionSupervisor` 与 `AppResources`，在接收流量前按序启动、绑定 `app.state.resources` / `app.state.supervisor` / `app.state.shutting_down`，退出时先排空在途调用再逆序关闭资源；`check_production` 覆盖新策略与停机配置预检。 |
| `app/framework/api/app.py` | `/api/health` 新增 `resources: state.resources.statuses()`；当 `state.shutting_down` 为真或 `not state.resources.ready()` 时返回 HTTP 503（`status="unavailable"`），否则返回 HTTP 200（`status="ok"`）。 |
| `app/serve.py` | `AgentServer` 读取 `resolve_shutdown_timeout(os.environ)` 作为 `timeout_graceful_shutdown`；重写 `shutdown()` 在调用 `super().shutdown()` 前立即置 `app.state.shutting_down = True`（使 `/api/health` 立即 503）、调用 `runs.begin_shutdown()` 并调用 `supervisor.stop_admission()` 停止新集成调用准入。 |
| `app/framework/agentscope/service.py` | `open_agent_service` 接收 `resources` 与 `execution_policy` 并注入 `AgentService` / `Attempt` / `Run._get_resource`。 |
| `app/framework/agentscope/direct.py`、`results.py`、`tool_access.py`、`tools.py` | ① `direct.py` 支持 `@direct_tool(resource=...)` 校验与受控 `HttpClient` 注入（复用完整延迟 `request_guard`），并在活动直连/本地调用中进入 `app_resources_context` 与 `integration_call_context`（共享单调截止时间与对账头上下文）；② 共享 `handle_integration_error` 辅助路径将 `DependencyError` / `BusinessError` / `CapabilityUnavailableError` 精准映射至审计、写状态与安全 `DirectCallError`；③ `validate_local_tools` 校验 `DirectTool(resource=...)` 名称合法性与资源已声明。 |
| `backend/.env.example` | 补充 11 个新配置项（带中文说明、单位、非敏感标记与默认值）。 |
| `scripts/listener.py` | 启动预检增加集成策略与停机超时校验；输出追加第 4 行 `shutdown_seconds`（正浮点数/整数字符串）。 |
| `scripts/linux/service.sh` | `prepare_start` 读取第 4 行计算外层等待窗口 `ceil(2 * shutdown_seconds + 15)` 写入 `.runtime/<project>.wait-seconds`（原子替换）；`stop_service` 读取该文件动态控制等待循环并在停止后清理（缺文件时回退默认 45s）。 |
| `scripts/windows/{common.ps1,project.ps1,worker.ps1,process-job.cs}` | `project.ps1` 将 `shutdownSeconds` 写入 `service.json`（兼容 3 行旧桩默认 10s）；`common.ps1` 增加 `Get-ShutdownBudgets($State)` 计算 `InnerWaitMs` 与 `OuterWaitSeconds`；`worker.ps1` 传 `InnerWaitMs` 给 `TemplateProcessJob.Stop(int waitMs = 4000)`；`Stop-OwnedService` 使用 `OuterWaitSeconds`。 |
| `examples/equipment-integration/`（根级，不在 `backend/` 下） | 新增四数据源防腐层参考示例与离线验证脚本 `verify.py`（详见 §3.4）。 |

#### 3.3 静态导入依赖矩阵更新（`backend/tests/framework/fast/test_imports.py`）

新增 `integrations` 一级层，保持严格无环单向依赖：

```python
DEPENDENCIES = {
    "runtime": (),
    "config": (),
    "integrations": (*CONTRACTS, "config"),
    "prompts": (*CONTRACTS, "config"),
    "extensions": (*CONTRACTS, "db.declarations", "prompts.declarations", "integrations"),
    "knowledge": (*CONTRACTS, "config"),
    "api": ("runtime", "extensions", "knowledge", "integrations"),
    "agentscope": (*CONTRACTS, "extensions", "tools", "config", "knowledge", "prompts", "integrations"),
    "tools": ("config",),
    "db": (*CONTRACTS, "config"),
    "outputs": ("runtime", "extensions"),
}
```

第三方库禁令同步扩展：`app/framework/integrations/` 与 `knowledge/`、`prompts/` 同级，**禁止**导入 `agentscope`、`fastapi`、`starlette`、`sqlalchemy`、`alembic`、`mcp`。

#### 3.4 参考示例目录结构（`examples/equipment-integration/`）

位于仓库根级 `examples/equipment-integration/`（不注册在默认 `backend/app/business/agent.py`，`template.py` 与 `release.py` 均不打包该目录，`test_imports.py` 禁止任何 `app/` 或 `tests/` 代码导入 `examples`）：

- `README.md`：说明四数据源防腐层分层思路、运行与验证命令。
- `integrations/`：
  - `gateway.py`：领域 `EquipmentGateway` 协议与领域对象（不感知大模型与 MCP）；
  - `adapters/{http.py,async_sdk.py,sync_sdk.py,query.py}`：四种数据源适配器，统一经 `HttpClient`、`CallRunner`（`run_async` / `run_blocking`）与 `QueryLimits` 实现；
  - `resources.py`：`register_equipment_resources(registry: ResourceRegistry)` 注册必要/可选受控资源；
  - `mock/{data.py,sdk.py,transport.py}`：完全离线的模拟设备数据、慢阻塞 SDK 桩与 `httpx.MockTransport`。
- `tools/`：
  - `schemas.py`：严格 Pydantic 返回模型（`DeviceStatusResult`、`AlarmListResult(ListResult[AlarmItem])`、`AckResult`）；
  - `equipment_tools.py`：只读工具（`@direct_tool(operation=ReadOnly(), result=...)`）与写入确认工具（`@direct_tool(operation=WriteOperation(identify=..., describe=..., receipt=...))`），演示 `build_result_meta`、`DependencyError`、`BusinessError`；
  - `routes.py`：示范普通业务路由（`APIRouter`）通过 `resource_for(request, ...)` 复用同一份 Gateway。
- `application.py`：独立组装示范 `BusinessApp`，不修改模板默认 `backend/app/business/agent.py`。
- `verify.py`：一键离线验证入口，覆盖四种数据源切换、权限越界拒绝、查询超限裁剪/拒绝、慢阻塞超时、写操作确认与回执核对以及业务路由共用资源。

---

### 4. 公开扩展接口（`app.extensions`）

业务代码全部从 `app.extensions` 导入，禁止导入 `app.framework.*`。

| 分类 | 接口签名与契约要点 |
| --- | --- |
| **资源声明与取用** | `BusinessApp(..., resources: Callable[[ResourceRegistry], None] | None = None)`<br/>`ResourceRegistry.register(name: str, *, factory: Callable[[], ManagedClient], required: bool, enabled: bool = True) -> None`<br/>`ResourceRegistry.execution: ExecutionPolicy`、`ResourceRegistry.environment: Literal["local","test","production"]`<br/>`current_resource(name: str) -> Any`（活动工具调用内）<br/>`resource_for(request: Request, name: str) -> Any`（普通业务路由内）<br/>`Run.resource(name: str) -> Any`（运行钩子内，自动 `check_active()`）<br/>资源名规则：正则 `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$`（最长 64 字符），同应用禁止重名。 |
| **资源生命周期协议与异常** | `ManagedClient`：`start() -> Awaitable[None] | None`、`close() -> Awaitable[None] | None`<br/>`CapabilityUnavailableError(RuntimeError)`（基类，`execution_state = UpstreamExecutionState.NOT_SENT`）<br/>子类：`CapabilityDisabledError(name)`、`CapabilityNotReadyError(name)`、`CapabilityStartupError(name)`（公开文案绝不回显资源名或底层异常原文）。 |
| **执行策略与调用器** | `ExecutionPolicy(...)`（不可变 `dataclass(frozen=True, slots=True)`，含 10 个受限字段 + 私有 `_supervisor`）<br/>`ExecutionPolicy.with_overrides(**values) -> ExecutionPolicy`（`None` 继承，拒绝未知键、布尔、非有限数、超硬上限）<br/>`CallRunner(policy, name="call", *, max_concurrency=None, queue_max_size=None, queue_timeout_ms=None, blocking_max_workers=None)`<br/>`runner.budget(timeout_seconds: float | None = None)`（同步/异步上下文，只缩不延）<br/>`await runner.run_async(operation, *, write=False)`、`await runner.run_blocking(operation, *, write=False)`<br/>`await runner.finish_with(finalizer)`（无在途立即释放，有在途延迟至最后一个调用退出后释放）<br/>`BlockingExecutor(max_workers=4, *, name="blocking")` |
| **受控 HTTP 客户端** | `HttpClient(base_url, *, policy, headers=None, auth=None, transport=None, name="http", propagate_correlation=False, max_response_bytes=None)`<br/>`await client.request(method, path, *, params=None, json=None, headers=None, extensions=None) -> httpx.Response`（附 `get`/`post` 快捷方法）<br/>默认禁重定向、禁自动重试、禁环境代理、无共享 Cookie；响应按解压后字节限流；支持传 `extensions=read_request_extensions()` / `write_request_extensions()`。 |
| **受控直连升级** | `@direct_tool(*, http=None, resource=None, timeout=20, public_result=None, operation=None, result=None)`<br/>`http` 与 `resource` 不可同时设置；设置 `resource` 时首参为位置参数 `(client, /, ...)`，运行期校验对应资源为 `HttpClient` 实例并自动挂载延迟写 `request_guard`。 |
| **受控查询限额** | `QueryLimits(max_rows=100, overflow_mode="truncate")`（`1..1000`，`"truncate"|"reject"`）<br/>`validate_requested(requested: int) -> int`、`select(items, *, has_more: bool) -> QueryWindow[T]`（别名 `apply`）、`await collect(fetch_page) -> QueryWindow[T]`<br/>`QueryPage(items, has_more, next_cursor=None, total=None)`、`QueryWindow(items, truncated, total=None)` |
| **结果元数据与列表模型** | `ResultSource(code, name)`、`ResultMeta(sources, data_time, generated_at, request_id, source_ref=None)`<br/>`build_result_meta(*, sources, data_time, source_ref=None) -> ResultMeta`<br/>`PageInfo(has_next, next_cursor=None)`、`TruncationReason`（`row_limit`/`size_limit`/`pagination`）、`ListResult[T]`（元数据字段固定为 `result_meta: ResultMeta`，可选分页字段为 `page_info: PageInfo | None = None`，对齐既有 `tools/runtime.py` 默认元数据键 `"result_meta"`） |
| **依赖与业务异常** | `UpstreamExecutionState`（`not_sent` / `rejected` / `completed` / `unknown`）<br/>`DependencyErrorCode`（9 项依赖错误码）<br/>`DependencyError(code, execution_state, public_message)`<br/>`BusinessError(*, business_code, public_message, execution_state)`（`business_code` 匹配 `^[A-Z][A-Z0-9_]{1,63}$`，`public_message` 非空 ≤ 300 字符）<br/>`DirectCallError(kind, message=None, *, code=None, execution_state=None)`（向后兼容原 `DirectCallError(kind)`）。 |

---

### 5. 配置项、硬上限与 `/api/health` 契约

#### 5.1 新增环境变量（纳入 `CONFIG_KEYS` 与 `.env.example`）

所有变量均为非敏感，支持在 `.env.<APP_ENV>` 或进程环境变量中覆盖，启动与 `check production` 均严格校验（拒绝布尔样式、非有限值、负数、前导下划线数字及超过硬上限的值）：

| 环境变量 | 默认值 | 允许范围 / 硬上限 | 单位 | 说明 |
| --- | --- | --- | --- | --- |
| `AGENT_SHUTDOWN_TIMEOUT_SECONDS` | `10` | `[1, 60]` | 秒 | 停机在途调用共享排空预算与优雅停机窗口 |
| `AGENT_INTEGRATION_TIMEOUT_SECONDS` | `10` | `(0, 60]` | 秒 | 外部系统集成单次默认总时限 |
| `AGENT_INTEGRATION_HTTP_CONNECT_TIMEOUT_SECONDS` | `3` | `(0, 60]` | 秒 | 受控 HTTP 连接超时 |
| `AGENT_INTEGRATION_HTTP_READ_TIMEOUT_SECONDS` | `8` | `(0, 60]` | 秒 | 受控 HTTP 读取超时 |
| `AGENT_INTEGRATION_HTTP_MAX_CONCURRENCY` | `20` | `1..100` | 个 | 单个受控 HTTP 客户端最大并发数 |
| `AGENT_INTEGRATION_ASYNC_MAX_CONCURRENCY` | `20` | `1..100` | 个 | 单个通用异步调用器最大并发数 |
| `AGENT_INTEGRATION_BLOCKING_MAX_WORKERS` | `4` | `1..32` | 个 | 单个同步阻塞线程池最大工作线程数 |
| `AGENT_INTEGRATION_QUEUE_MAX_SIZE` | `20` | `>= 0` | 个 | 调用器并发满额后的最大排队长度 |
| `AGENT_INTEGRATION_QUEUE_TIMEOUT_MS` | `500` | `>= 0` | 毫秒 | 调用器排队等待超时 |
| `AGENT_INTEGRATION_QUERY_MAX_ROWS` | `100` | `1..1000` | 条 | 受控查询单次默认最大返回条数 |
| `AGENT_INTEGRATION_HTTP_MAX_RESPONSE_BYTES` | `2097152` | `1..10485760` | 字节 | 受控 HTTP 解压后最大响应字节数（默认 2 MiB，上限 10 MiB） |

#### 5.2 `/api/health` 响应契约

- **正常就绪（HTTP 200）**：
  ```json
  {
    "status": "ok",
    "app": "sample-agent",
    "version": "1.0.0",
    "model_configured": true,
    "template_version": "0.2.0",
    "resources": {
      "mes.http": "ready",
      "fdc.optional_cache": "error",
      "legacy.sdk": "disabled"
    }
  }
  ```
- **未就绪或停机排空中（HTTP 503）**：任意 `required=True` 资源不为 `ready`，或 `app.state.shutting_down` 为 `True` 时返回 HTTP 503，载荷保持同结构且 `"status": "unavailable"`。未注册任何资源时 `"resources": {}`，返回 200，与既有探针和 `python -m app.framework.config.health` 100% 兼容。

---

## 数据结构

### 1. 数据库变更

**本特性零数据库表结构变更，不新增 Alembic 迁移。** 全部工具调用审计与写操作状态继续复用既有 `log_tool_audit`、`t_write_operation` 和 `t_tool_confirmation` 表。

### 2. 核心内存状态机与不变量

- **`CapabilityStatus` 状态转换**：
  - `enabled=False` → 固定 `disabled`（跳过工厂和启停，取用抛 `CapabilityDisabledError`）；
  - `enabled=True` → 初始 `configured` → `start()` 成功转 `ready` → `close()` 释放回 `configured`（关闭期 `self._closing=True`，取用抛 `CapabilityNotReadyError`）；
  - `start()` 抛异常 → 清理自身后转 `error`（`startup_failed=True`）：若 `required=True` 则回滚已启动资源并抛 `CapabilityStartupError` 阻断启动；若 `required=False` 则允许启动，取用抛 `CapabilityStartupError`。
- **`IntegrationCallContext` 不可逆撤销不变量**：
  - 随单次工具执行创建可变 `_active = True` 绑定对象存入 `ContextVar`；退出上下文时立即设 `_active = False` 并重置 token。
  - 若工具函数内部派生后台子任务或线程，继承的 `ContextVar` 副本仍指向同一绑定对象：工具结束后子任务调用 `build_result_meta()` 或触发 `before_http` 均立即识别 `_active == False` 并抛出 `RuntimeError` / `DirectCallError("denied")`。
  - `request_id` 取自服务端为本次工具调用生成的公开不透明标识（进程内默认新生成 32 位十六进制 ID，并在结束前写入 `invocation.request_id`，与外部客户端 HTTP 头解耦）。

### 3. 核心数据结构与异常映射表

`classify_integration_error(exc)` 将三类规范异常统一归并为 `IntegrationFailure(public_code, audit_status, audit_reason, direct_kind, upstream_state, public_message)`：

| 源异常 / 错误码 | `public_code`（复用至特性二） | `audit_status` | `audit_reason` | `direct_kind` | `upstream_state` | 安全文案策略 |
| --- | --- | --- | --- | --- | --- | --- |
| `DependencyError(QUERY_SCOPE_DENIED)` | `ACCESS_DENIED` | `denied` | `access_denied` | `denied` | 沿用异常值 | 有界安全文案（`unknown` 自动追加“执行结果未知，请勿自动重试。”） |
| `DependencyError(QUERY_LIMIT_EXCEEDED \| RESPONSE_TOO_LARGE)` | `LIMIT_EXCEEDED` | `failed` / `unknown` | `limit_exceeded` | `failed` | 沿用异常值 | 同上 |
| `DependencyError(CONCURRENCY_EXCEEDED)` | `CONCURRENCY_EXCEEDED` | `failed` | `concurrency_exceeded` | `failed` | 沿用异常值（通常 `not_sent`） | 同上 |
| `DependencyError(DEPENDENCY_TIMEOUT)` | `DEPENDENCY_TIMEOUT` | `timeout` | `dependency_timeout` | `timeout` | 沿用异常值（`not_sent` 或 `unknown`） | 同上 |
| `DependencyError(DEPENDENCY_UNAVAILABLE \| DEPENDENCY_CONNECTION_FAILED)` | `DEPENDENCY_UNAVAILABLE` | `failed` / `unknown` | `dependency_unavailable` | `failed` | 沿用异常值 | 同上 |
| `DependencyError(DEPENDENCY_REJECTED)` | `DEPENDENCY_REJECTED` | `failed` | `dependency_rejected` | `failed` | 沿用异常值（通常 `rejected`） | 同上 |
| `DependencyError(DEPENDENCY_INVALID_RESPONSE)` | `DEPENDENCY_INVALID_RESPONSE` | `failed` / `unknown` | `dependency_invalid_response` | `failed` | 沿用异常值 | 同上 |
| `BusinessError` | `BUSINESS_ERROR` | `failed` / `unknown` | `business_error` | `failed` | 沿用异常值 | 校验过且有界（≤300 字）的安全业务文案（`unknown` 自动追加提醒） |
| `CapabilityUnavailableError`（及 3 个子类） | `DEPENDENCY_UNAVAILABLE` | `failed` | `capability_unavailable` | `failed` | `not_sent` | 固定通用提示“依赖暂不可用，无法完成本次操作。”，**绝不泄露资源名** |

> 注：当 `audit_status` 标为 `failed / unknown` 时，若 `invocation.dispatched` 为真且 `upstream_state == unknown`，记 `invocation.record("unknown", reason=audit_reason)`；否则记 `invocation.record("failed", reason=audit_reason)`。

### 4. 启停脚本运行时记录扩展

- **Linux（`.runtime/<project>.wait-seconds`）**：纯正整数文本文件，值为 `ceil(2 * shutdown_seconds + 15)`（覆盖 ASGI HTTP 排空 + `ExecutionSupervisor` 排空 + 资源逆序关闭与退出余量），原子写（`.next` + `mv`），`stop_service` 完成后删除，同步加入 `check_process_records` 异常符号链接校验。
- **Windows（`.runtime/windows/service.json`）**：新增可选数值字段 `shutdownSeconds`（由 `scripts/listener.py` 第 4 行写入）。`Get-ShutdownBudgets($State)` 计算：
  - `GraceSeconds = ceil(shutdownSeconds)`
  - `InnerWaitMs = ceil((GraceSeconds + shutdownSeconds + 5) * 1000)` → 传入 `TemplateProcessJob.Stop(InnerWaitMs)`
  - `OuterWaitSeconds = ceil(GraceSeconds + shutdownSeconds + 15)` → `Stop-OwnedService` 外层轮询截止时间。

---

## 关键流程

### 1. 应用装配、资源探活与健康状态

```mermaid
sequenceDiagram
    participant Boot as bootstrap.create_app / lifespan
    participant Reg as ResourceRegistry / AppResources
    participant Sup as ExecutionSupervisor
    participant Ext as 外部系统客户端 (R1 required, R2 optional)
    participant API as /api/health

    Boot->>Boot: validate_business + _runtime_settings (校验 ExecutionPolicy / shutdown / resource 引用)
    Boot->>Sup: 创建 ExecutionSupervisor(shutdown_timeout)
    Boot->>Reg: 调用 business.resources(ResourceRegistry(execution=policy, environment=APP_ENV))
    Boot->>Reg: await resources.start()
    Reg->>Ext: R1.start() (required=True)
    alt R1 启动失败
        Reg->>Reg: 释放部分状态并逆序关闭已启动资源
        Reg-->>Boot: 抛出 CapabilityStartupError（阻止应用启动）
    else R1 就绪
        Reg->>Ext: R2.start() (required=False)
        alt R2 启动失败
            Reg->>Reg: 标记 R2=error（不阻断启动）
        end
        Boot->>API: 绑定 app.state.resources / supervisor, shutting_down=False
        API-->>API: GET /api/health → 200 {status:"ok", resources:{R1:"ready", R2:"error"}}
    end
```

### 2. 进程内直连工具调用受控 `HttpClient` / `CallRunner` 与异常结算

1. **进入调用与预算绑定**：
   - `direct.py:dispatch` 或 `results.py:execute_local` 开启外层运行超时，并同时建立 `app_resources_context(attempt.resources)`、`integration_call_context(...)`（写入新生成的公开 `request_id`、`run_id`、`invocation_id`、`operation_id` 与对应 `before_http` 守卫）以及 `CallRunner` 共享截止时间预算（取 `rule.timeout` 与运行剩余时间的较小值）。
2. **两类受控 HTTP 守卫路径**：
   - **路径 A（`@direct_tool(resource="mes.http")`）**：在进入工具前通过 `current_resource("mes.http")` 解析并校验对象为 `HttpClient`；注入完整延迟写 `request_guard` 作为 `before_http`；每次发包前 `HttpClient` 先校验固定 Origin，再调用 `before_http` 复核运行活动态、主体、委托及 `read_request_extensions()` / `write_request_extensions()` 匹配性，写工具仅在唯一写请求触发 `permit.arm()` + `permit.claim(invocation.dispatch)`（暂停传输倒计时期间防误超时）。
   - **路径 B（普通 `@direct_tool` / `@tool_policy` 内通过 Gateway 调用 `current_resource(...)`）**：在调用入口完成 `permit.arm()` + `permit.claim()`；`before_http` 轻量守卫仍每次发包前复核运行未停、主体与委托未变，并拒绝只读工具携带 `write_request_extensions()`。
3. **对账头透传**：若 `HttpClient(propagate_correlation=True)` 且最终请求 URL（经 `httpx.Auth` 钩子后）仍与固定 Origin 一致，自动附加 `X-Agent-Run-ID` 与 `X-Agent-Invocation-ID`；否则显式剥离这两个保留头。
4. **响应体积与异常映射**：
   - 响应流经增量解压字节计数，超限立即中断读取并抛 `DependencyError(RESPONSE_TOO_LARGE, UNKNOWN, ...)`；
   - 捕获 `(DependencyError, BusinessError, CapabilityUnavailableError)` 时经 `classify_integration_error` 统一处理：写入 `invocation.request_id` / `invocation.upstream_state` / `invocation.record(audit_status, reason=audit_reason)`；若为写工具且已派发，设置 `permit.evidence = WriteEvidence(upstream_state, "error")`（`unknown` 自动触发 `permit.reconcile()` 查源端回执并封锁本轮后续写；`not_sent` / `rejected` 按真实状态精准回写 `t_write_operation` 与 `t_tool_confirmation`）；向上抛出带安全文案的 `DirectCallError`，向模型/用户返回脱敏结果。

### 3. 同步阻塞 SDK 超时与迟到线程保护

1. 业务适配器通过 `await runner.run_blocking(sync_sdk_call)` 提交调用；`CallRunner._acquire(blocking=True)` 先检验停机状态、截止时间与 `blocking_max_workers` 并发名额，满额按 `queue_max_size` / `queue_timeout_ms` 排队，排队超限或超时抛 `DependencyError(CONCURRENCY_EXCEEDED, NOT_SENT, ...)`。
2. 拿到名额后通过 `BlockingExecutor.submit` 复制当前 `ContextVar` 快照提交到有界线程池。
3. 若在剩余预算内未返回：`future.cancel()` 成功（任务尚未被线程拾取）→ 立即归还名额并抛 `DependencyError(DEPENDENCY_TIMEOUT, NOT_SENT, ...)`；若已在线程中运行无法取消 → 标记 `abandoned=True` 并立即向调用方抛 `DependencyError(DEPENDENCY_TIMEOUT, UNKNOWN, ...)`，**不归还名额**，直到工作线程真正退出触发 `done_callback` 时才安全归还名额并在归零时唤醒 `finish_with` 延迟清理回调。

### 4. 共享停机排空与双端脚本协同

```mermaid
sequenceDiagram
    participant Script as service.sh / service.ps1 (外层预算)
    participant Server as AgentServer (serve.py)
    participant App as FastAPI lifespan / ExecutionSupervisor
    participant Res as AppResources (逆序释放)

    Script->>Server: SIGTERM (Linux) / CTRL_BREAK (Windows Job)
    Server->>App: app.state.shutting_down = True (/api/health → 503)
    Server->>App: runs.begin_shutdown() + supervisor.stop_admission()
    Server->>Server: Uvicorn 优雅排空 HTTP (timeout_graceful_shutdown = shutdown_timeout)
    Server->>App: 进入 lifespan 退出阶段
    App->>App: await supervisor.shutdown(remaining_budget) (等待在途，超时取消可取消异步任务)
    App->>Res: await resources.close() (逆序关闭；HttpClient / 阻塞适配器用 runner.finish_with 延迟收尾)
    App->>App: await runs.close() + 关闭 DB / Catalog / Knowledge
    Server-->>Script: 进程退出，清理 PID / wait-seconds / service.json
```

---

## 测试设计

### 1. 测试接缝（与 `spec.md` 一致）

不新增生产调试路由或专用测试后门，严格复用仓库最高层既有接缝：
1. **应用装配 / HTTP / 端到端运行接缝**：通过 `create_app`、`check_production`、`TestClient` / `httpx.AsyncClient`（`/api/health` + `business.router`）及既有 `with_model` + `httpx.MockTransport` + 同步/异步阻塞桩验证端到端外部可观察行为；
2. **快速规则与静态架构边界接缝**：在 `backend/tests/framework/fast/` 新增集成纯规则测试，并扩展 `test_imports.py` 静态依赖矩阵检查；
3. **双端脚本与参考示例独立验证接缝**：扩展 `backend/scripts/tests/` 与 `backend/scripts/windows/tests/` 验证停机等待预算及模板挂载纯净性，运行 `examples/equipment-integration/verify.py` 验证参考示例闭环。

### 2. 新增与修改测试模块规划

| 测试文件 | 验证重点 |
| --- | --- |
| `backend/tests/framework/fast/test_imports.py`（修改） | 补充 `integrations` 层允许/禁止导入用例（验证零 `agentscope`/`fastapi`/`starlette`/`sqlalchemy`/`alembic`/`mcp` 依赖，禁止 `app/` 引用 `examples/`）。 |
| `backend/tests/framework/fast/test_integrations_rules.py`（新增） | 毫秒级纯规则覆盖：`ExecutionPolicy` 硬上限与 `with_overrides`、`QueryLimits` 游标/总数不变量、`ResultMeta`/`ListResult` 严格模型不变量、`DependencyError`/`BusinessError` 参数校验与 `classify_integration_error` 全表映射、新增 11 个环境变量与 `.env.example` 校验。 |
| `backend/tests/framework/test_integration_resources.py`（新增） | 应用级 `AppResources` 按序启停、逆序关闭与单项关闭失败隔离、`required=True` 启动回滚与 503、`required=False` 降级 200、`business.router` 与工具共用实例、`/api/health` 扩展与 `--check-health` 兼容、`check_production` 预检拦截。 |
| `backend/tests/framework/test_integration_execution.py`（新增） | `CallRunner` 并发上限/排队/超时、共享 `budget()` 只缩不延、`BlockingExecutor` 迟到线程延迟归还名额、`finish_with` 延迟释放、`HttpClient` 固定 Origin/禁重定向/无 Cookie/gzip&deflate 解压字节硬上限（含压缩炸弹）/对账头条件透传、`ExecutionSupervisor` 共享停机排空与 503 切换。 |
| `backend/tests/framework/test_integration_direct_tools.py`（新增） | `@direct_tool(resource=...)` 延迟写守卫与 `read_request_extensions`/`write_request_extensions`、普通 Gateway 工具 `before_http` 防只读写标记、进程内 `DependencyError`/`BusinessError`/`CapabilityUnavailableError` 到 `log_tool_audit`（`reason`/`upstream_state`/`request_id`）及 `t_write_operation`/`t_tool_confirmation` 回执与写阻断的端到端联动、以及存量 `@direct_tool(http=...)` 向后兼容回归。 |
| `backend/scripts/tests/test_listener_shutdown.py`（新增）与 `backend/scripts/windows/tests/RepeatedStart.Tests.ps1` / `ShutdownBudget.Tests.ps1`（修改/新增） | 验证 `scripts/listener.py` 4 行输出与配置校验、Windows `Get-ShutdownBudgets` / `service.json` 记录及 Linux `.wait-seconds` 边界逻辑。 |
| `examples/equipment-integration/verify.py`（新增） | 独立离线校验四数据源适配器切换、权限拒绝、超限裁剪/拒绝、写操作确认回执及业务路由共用资源；配合 `backend/scripts/tests/test_lifecycle.py` 与 `test_release.py` 验证不进入业务挂载与发布包。 |

### 3. 验收覆盖矩阵（`SI01`–`SI09` & 用户故事 1–24）

| 规格验收项 | 覆盖用户故事 | 对应设计章节 | 验证测试模块 |
| --- | --- | --- | --- |
| **SI01** 框架分层、依赖矩阵与配置校验 | US4, US21, US23 | §3.1, §3.3, §5.1 | `fast/test_imports.py`, `fast/test_integrations_rules.py`, `test_integration_resources.py` |
| **SI02** 受控外部资源生命周期、就绪分级与跨层共用 | US1, US2, US3, US19, US20 | §2.1, §3.1, §4, §5.2, 关键流程 1 | `test_integration_resources.py` |
| **SI03** 不可变执行策略、有界并发与慢阻塞线程隔离 | US5, US6, US10 | §3.1, §4, 关键流程 3 | `fast/test_integrations_rules.py`, `test_integration_execution.py` |
| **SI04** 无状态受控 `HttpClient`、直连守卫协同与对账头透传 | US7, US8, US9 | §2.2, §4, 关键流程 2 | `test_integration_execution.py`, `test_integration_direct_tools.py` |
| **SI05** 受控查询限额与游标分页完整性 | US11 | §3.1, §4 | `fast/test_integrations_rules.py` |
| **SI06** 结构化结果元数据、错误体系与进程内审计/反馈映射 | US12, US13, US14 | §2.3, §4, 数据结构 §3, 关键流程 2 | `fast/test_integrations_rules.py`, `test_integration_direct_tools.py` |
| **SI07** 现有直连与本地工具向后兼容 | US16, US17, US18 | §1, §2.2, §4 | `test_integration_direct_tools.py` + 既有 `test_direct_tools.py` / `test_tool_confirmations.py` / `test_runs.py` |
| **SI08** 共享停机排空预算与双端启停脚本对齐 | US22 | §1, §3.2, §5.1, 数据结构 §4, 关键流程 4 | `test_integration_execution.py`, `scripts/tests/test_listener_shutdown.py`, `scripts/windows/tests/*.ps1` |
| **SI09** 四数据源防腐层参考示例与模板挂载纯净性 | US15, US24 | §3.4 | `examples/equipment-integration/verify.py`, `scripts/tests/test_lifecycle.py`, `scripts/tests/test_release.py` |

### 4. 分级验证策略

- 开发与单工单验收：按修改范围仅运行对应测试模块（如 `.\service.ps1 test -q tests/framework/fast/test_imports.py tests/framework/fast/test_integrations_rules.py`）。
- 脚本专项：Windows 在本机运行 PowerShell 脚本测试，Linux 停机等待窗口路径通过单元/Shell 检查覆盖（如在 Linux 环境再做实机停机复核）。
- 合入 `main` 前：在本地补跑一次完整离线 Python 测试（`.\service.ps1 verify` 或等价命令）及 `examples/equipment-integration/verify.py`。

---

## 待确认问题

当前无阻塞实施的未决架构或接口问题。实施阶段若需评审人或工时安排，请补填页头“评审人 / 工时”。

---

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-24 | 初稿完成 | 基于已确认的 [spec.md](spec.md) 与 [ADR 0029](../../docs/adr/0029-system-integration-runtime.md) 展开模块接口、依赖矩阵、数据结构、关键流程与测试设计。 |
| 2026-12-25 | 同步实施与正式评审确认细节 | ① `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 下限严格对齐规格 `[1, 60]`（`c972318`）；② `§4` 明确 `ListResult[T]` 字段名为 `result_meta` / `page_info`，与既有出站默认键 `"result_meta"` 及正式评审 `R03`（`6da162b`）一致；③ 确认 `HttpClient.request` 的 `before_http` 在获取并发槽位后、紧邻发包前执行并在返回后重算剩余传输超时（`R01`，`6da162b`）。 |
