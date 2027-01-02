# 业务函数复用模板的 HTTP／SDK 调用能力

> **状态　部分修订**　[0016](0016-tool-result-visibility.md) 区分两侧结果，[0029](0029-system-integration-runtime.md) 补充受控客户端与阻塞隔离。见[集成指南](../current/agent-service.md#系统集成与受控外部资源)。

业务团队通过 Python 函数接入已有 HTTP 接口或第三方 SDK，负责具体协议、参数含义和返回内容的转换。端点和凭据由服务端配置。优先复用项目已有依赖、AgentScope 和 Python 标准库，模板只补齐两种调用方式与运行管理、授权和结果展示之间的衔接。

沿用 [ADR 0005](0005-business-agent-execution.md) 的分工，业务团队用 `@direct_tool` 声明直连函数的执行规则。必查步骤由业务代码通过 `run.call_direct` 传入函数引用并主动调用。模型只能选择业务团队在 `BusinessApp.local_tools` 中显式注册的函数。两种调用方式复用同一个函数，已有普通本地工具的注册和调用方式保持不变。

## 复用原生客户端和工具机制

已有 `@direct_tool(http=factory)` 可继续使用原生 `httpx.AsyncClient`。新接入可注册受控 `HttpClient`，通过 `@direct_tool(resource=...)` 复用连接池，由应用统一初始化和释放。业务适配器负责协议转换及与 SDK 的衔接。

工具定义和模型调用沿用 AgentScope 的 `FunctionTool` 和现有工具调度。两种调用方式复用已有的参数校验能力。模板在调用边界关联运行、检查执行权限和时限，将异常转为可公开的错误，避免把第三方异常原文、请求头或凭据带入对话。

## 执行与超时

受控异步调用受剩余时限和并发策略约束。同步阻塞 SDK 使用 `CallRunner.run_blocking`，超时或取消只结束等待，线程退出后才释放并发名额。已发出的操作仍可能在第三方完成。

## 记录与展示

通过模板直连能力发起的调用都关联本次运行，记录调用名称、发起方和状态。业务代码主动调用时可取得完整结果，自行决定哪些信息可进入模型上下文。对话详情默认隐藏这次调用，业务代码显式提供公开摘要后才展示。

模型可选的直连函数须声明 `public_result` 或 `ToolResultRule`。模型可见与用户公开结果可分别筛选，事件和历史只使用公开侧内容。审计与耗时见 [ADR 0024](0024-run-usage-and-tool-audit.md)。
