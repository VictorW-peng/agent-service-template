# 01: 受控外部资源生命周期、执行策略配置与健康就绪

Status: done

Blocked by: None (can start immediately)

## What to build

在 Agent 后端建立一级系统集成框架层并打通应用级[受控外部资源](../../../docs/GLOSSARY.md)生命周期：业务开发者在 `BusinessApp.resources` 中按逻辑名称注册必要（`required=True`）或可选（`required=False`）外部系统客户端，应用启动时按登记顺序探活初始化、关闭时逆序释放，且单项关闭异常不阻断其余资源清理；普通业务路由（经 `resource_for(request, name)`）、运行钩子（经 `run.resource(name)`）与活动工具调用上下文（经 `current_resource(name)`）共用同一套应用独占的资源实例（多 `create_app()` 实例互不串扰）。

同步交付不可变 `ExecutionPolicy`（含 10 项执行字段与硬上限校验、`with_overrides` 受控派生）、11 项非敏感环境变量配置与 `.env.example` 规范说明，以及 `check production` 启动前预检拦截；扩展 `/api/health` 输出非敏感的 `resources` 状态摘要，并在必要资源未就绪或应用进入停机态时返回 HTTP 503（可选资源失败保持 HTTP 200），同时保持既有 `--check-health` 与零资源默认助手 100% 兼容。

## 规格与设计依据

- **规格依据**：[用户故事 1–5、16–21、23](../spec.md#user-stories) · [实现决策 1、2、3（策略配置）、7（健康检查与配置）](../spec.md#implementation-decisions) · [验收清单 SI01、SI02、SI07（基线）](../spec.md#验收清单)
- **设计依据**：[§1 现状核对](../design.md#1-设计依据与现状核对) · [§2.1 资源访问接缝](../design.md#21-应用级受控资源的访问接缝) · [§3.1–3.3 框架分层与依赖矩阵](../design.md#3-目标目录改动落点与单向依赖矩阵) · [§4 公开扩展接口](../design.md#4-公开扩展接口appextensions) · [§5 配置项与健康契约](../design.md#5-配置项硬上限与-apihealth-契约) · [数据结构 §2 状态机](../design.md#2-核心内存状态机与不变量) · [关键流程 1](../design.md#1-应用装配资源探活与健康状态)

### 对后续工单的交接契约

- 向 `02` 提供 `ExecutionPolicy`（含私有 `_supervisor` 附着槽）、`IntegrationCallContext` 与 `app_resources_context` 内部上下文接缝，以及 `UpstreamExecutionState` / `DependencyErrorCode` / `DependencyError` / `CapabilityUnavailableError` 基础异常层级。
- 向 `04` 提供 `resolve_shutdown_timeout`、应用级 `app.state.shutting_down` 标志及 `/api/health` 503 就绪切换机制。

## 验收

本单承接 `SI01`、`SI02` 及零资源场景的 `SI07` 基线。

- [x] **框架分层与静态依赖矩阵（SI01）**：系统集成框架层保持零代理 SDK、零 Web 框架、零 ORM、零 MCP 依赖；静态导入矩阵校验通过，禁止业务跳过公共扩展层导入框架内部模块，且新增类型全部经公共扩展层统一导出。
- [x] **执行策略硬上限与配置预检（SI01）**：11 项新增配置变量纳入配置白名单与 `.env.example`（含中文说明、单位与非敏感标记）；`ExecutionPolicy.with_overrides` 拒绝未知键、布尔值、非有限数字和超出硬上限的值；应用启动与 `check production` 拦截非法配置值。
- [x] **资源按序启停、逆序释放与失败分级（SI02）**：必要资源启动失败时回滚清理已启动资源并抛出安全启动异常阻止启动；可选资源启动失败记为 `error` 但主应用正常启动；资源按逆序关闭且单项关闭抛错不阻断其余清理；禁用、未就绪/关闭中、启动失败分别抛出对应资源异常（`execution_state=not_sent`）且不泄露凭据。
- [x] **跨层共用与多实例隔离（SI02）**：普通业务路由通过 `resource_for(request, name)`、运行钩子通过 `run.resource(name)` 与工具内通过 `current_resource(name)` 取用同一托管实例；两个并存的 `create_app()` 实例彼此资源隔离。
- [x] **健康检查扩展与默认兼容（SI02、SI07 基线）**：`/api/health` 新增非敏感 `resources` 映射；必要资源就绪且可选资源异常时返回 HTTP 200（`status="ok"`），必要资源不可用或应用进入停机态时返回 HTTP 503（`status="unavailable"`）；未注册资源的默认最小助手与 `--check-health` 校验全部保持兼容。

## 验证记录

- 集成分支：`feat/system-integration-runtime`（实现提交 `0df8f09`，合入 `ce4caae`，代码评审收口 `c972318` / `5b85c7d`）
- 关联测试：`.\.venv\Scripts\python.exe -E -X utf8 -m pytest -q tests/framework/fast/ tests/framework/test_integration_resources.py tests/framework/test_preflight.py tests/framework/test_business_routes.py tests/framework/test_extensions.py` → 235 passed, 116 subtests passed（合并后复验通过）
- 全量离线测试（含代码评审修复后）：`tests/ scripts/tests/ ../scripts/tests/` 通过（1552 passed + 审计优先级修复后 121 passed 专项复验）
