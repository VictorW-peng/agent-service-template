# 应用内建受控外部资源与系统集成运行时底座

> **状态　现行**　受控资源按生命周期报告就绪，队列参数非负，公开枚举为 `UpstreamExecutionState`。见[集成指南](../current/agent-service.md#系统集成与受控外部资源)。

平台收敛为单一 [Agent 服务模板](../GLOSSARY.md) 后，对接 MES、FDC、WMS 等厂内业务源系统的主路径回归应用内[系统集成层](../GLOSSARY.md)与进程内工具直连，源系统对 MCP 保持零感知。此前 [ADR 0011](0011-direct-service-calls.md) 仅提供轻量的原生 `httpx.AsyncClient` 工厂（正式认证下每次运行尝试重建连接池）以及裸 `asyncio.to_thread` 阻塞调用，缺少跨请求受控连接池、有界并发、慢同步 SDK 线程保护、响应字节上限、受控游标分页与停机在途排空能力。本决策修订 [ADR 0011](0011-direct-service-calls.md)，在框架层沉淀独立的 `backend/app/framework/integrations/` 底座，并保持既有 `@direct_tool(http=...)` 写法向后兼容。

## 应用级受控外部资源与跨层共用

在 `BusinessApp` 增加应用级 `resources` 注册入口，由框架 `ResourceRegistry` 在 ASGI `lifespan` 中按登记顺序启动、逆序释放，并与 `business.router` 普通业务接口、进程内直连工具及可选内置 MCP 暴露端共用同一套[受控外部资源](../GLOSSARY.md)和系统集成防腐层（推荐置于受升级保护的 `app/business/integrations/`，与 `app/business/tools/` 分层解耦）。

- **分级就绪**　必要资源启动失败阻断启动，可选资源失败记为 `error`。`/api/health` 根据注册与生命周期状态返回非敏感摘要，必要资源未就绪或服务进入排空时返回 503。该接口不逐个主动探测上游。
- **有界执行与阻塞线程保护**：提供不可变 `ExecutionPolicy`、`CallRunner` 与 `BlockingExecutor`，对总时限、异步与 HTTP 并发、阻塞线程数设定上限。队列长度和排队超时只要求非负，无统一最大值。同步阻塞 SDK 通过 `CallRunner.run_blocking` 执行，超时或取消仅停止等待，线程真正结束后才归还并发名额，防止慢 SDK 拖垮单进程事件循环。
- **无状态受控 `HttpClient` 与受控查询**：提供固定 Origin 长连接池 `HttpClient`（默认禁重定向、禁自动重试、无共享 Cookie、按解压后字节数限流），保留与直连 `request_guard` 及读写标记的集成，并支持按受信下游显式开启 `X-Agent-Run-ID` / `X-Agent-Invocation-ID` 对账头透传；提供 `QueryLimits`（`truncate` / `reject` 与可信游标分页防重防漏）。
- **既有写法向后兼容**：既有 `@direct_tool(http=...)` 继续可用不破坏存量业务代码，新接入 MES/FDC 等外部系统推荐基于 `ResourceRegistry`、`HttpClient` 与 `CallRunner` 编写防腐层并在 `@direct_tool` / `@tool_policy` 中复用。

## 结构化结果与错误规范的分层采用

框架导出 `ResultMeta`（强制区分真实 `data_time` 与生成时间，未知时置空）。`build_result_meta` 检查活动工具调用，直接构造模型不校验上下文。另提供 `ListResult[T]`（约束条数、总数与截断原因不变量）、`DependencyError`、`BusinessError` 与 `UpstreamExecutionState`（`not_sent` / `rejected` / `completed` / `unknown`）：

- **进程内工具按需选用**：普通本地或直连工具仍可返回原有文本或字典配合 [ToolResultRule](0016-tool-result-visibility.md)；一旦采用 `DependencyError` / `BusinessError` 等规范异常，框架在进程内同样将其分类与 `UpstreamExecutionState` 自动映射至工具调用审计与安全错误提示。
- **跨服务暴露强制守约**：凡纳入[内置 MCP Service](../GLOSSARY.md) 对外暴露的工具，强制满足严格输入输出模型、结果元数据、字节上限裁剪与统一错误信封（详见 [ADR 0030](0030-embedded-mcp-service.md)）。

## 共享停机排空预算与双端脚本协同

新增 `AGENT_SHUTDOWN_TIMEOUT_SECONDS`（默认 10 秒，硬上限 60 秒）作为全局共享排空预算，取代此前 `serve.py` 中硬编码的 2 秒优雅停机窗口。停机信号到达时，服务立即撤销就绪、调用 `runs.begin_shutdown()` 并停止准入新的集成与入站调用，在统一截止时间内等待在途调用结束；超时后取消可取消的异步任务，同步阻塞资源的释放通过 `runner.finish_with(...)` 延迟至活动调用结束后执行，避免卡死逆序资源清理。Linux `service.sh` 与 Windows `service.ps1` 的外层停机等待窗口同步与该预算对齐。
