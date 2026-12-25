---
status: accepted
---

# 应用内建受控外部资源与系统集成运行时底座

平台收敛为单一 [Agent 服务模板](../GLOSSARY.md) 后，对接 MES、FDC、WMS 等厂内业务源系统的主路径回归应用内[系统集成层](../GLOSSARY.md)与进程内工具直连，源系统对 MCP 保持零感知。此前 [ADR 0011](0011-direct-service-calls.md) 仅提供轻量的原生 `httpx.AsyncClient` 工厂（正式认证下每次运行尝试重建连接池）以及裸 `asyncio.to_thread` 阻塞调用，缺少跨请求受控连接池、有界并发、慢同步 SDK 线程保护、响应字节上限、受控游标分页与停机在途排空能力。本决策修订 [ADR 0011](0011-direct-service-calls.md)，在框架层沉淀独立的 `backend/app/framework/integrations/` 底座，并保持既有 `@direct_tool(http=...)` 写法向后兼容。

## 应用级受控外部资源与跨层共用

在 `BusinessApp` 增加应用级 `resources` 注册入口，由框架 `ResourceRegistry` 在 ASGI `lifespan` 中按登记顺序启动、逆序释放，并与 `business.router` 普通业务接口、进程内直连工具及可选内置 MCP 暴露端共用同一套[受控外部资源](../GLOSSARY.md)和系统集成防腐层（推荐置于受升级保护的 `app/business/integrations/`，与 `app/business/tools/` 分层解耦）。

- **必要与可选分级就绪**：`required=True` 的资源启动失败直接阻止应用启动，运行中关闭或不可用时 `/api/health` 返回 503；`required=False` 的资源启动失败记为 `error`，应用正常启动且 `/api/health` 保持 200（仅调用该资源的路径返回不可用错误）。`/api/health` 在保持既有字段与 `--check-health` 兼容的前提下，新增非敏感的 `resources` 状态摘要。
- **有界执行与阻塞线程保护**：提供不可变 `ExecutionPolicy`、`CallRunner` 与 `BlockingExecutor`，在硬上限内约束总时限、异步/HTTP 并发、阻塞线程数、队列长度与排队超时。同步阻塞 SDK 通过 `CallRunner.run_blocking` 执行，超时或取消仅停止等待，线程真正结束后才归还并发名额，防止慢 SDK 拖垮单进程事件循环。
- **无状态受控 `HttpClient` 与受控查询**：提供固定 Origin 长连接池 `HttpClient`（默认禁重定向、禁自动重试、无共享 Cookie、按解压后字节数限流），保留与直连 `request_guard` 及读写标记的集成，并支持按受信下游显式开启 `X-Agent-Run-ID` / `X-Agent-Invocation-ID` 对账头透传（本阶段不引入 Prometheus `/metrics` 及新指标依赖）；提供 `QueryLimits`（`truncate` / `reject` 与可信游标分页防重防漏）。
- **既有写法向后兼容**：既有 `@direct_tool(http=...)` 继续可用不破坏存量业务代码，新接入 MES/FDC 等外部系统推荐基于 `ResourceRegistry`、`HttpClient` 与 `CallRunner` 编写防腐层并在 `@direct_tool` / `@tool_policy` 中复用。

## 结构化结果与错误规范的分层采用

框架导出 `ResultMeta`（强制区分真实 `data_time` 与生成时间，未知时置空）、`ListResult[T]`（约束条数、总数与截断原因不变量）、`DependencyError`、`BusinessError` 与 `ExecutionState`（`not_sent` / `rejected` / `completed` / `unknown`）：

- **进程内工具按需选用**：普通本地或直连工具仍可返回原有文本或字典配合 [ToolResultRule](0016-tool-result-visibility.md)；一旦采用 `DependencyError` / `BusinessError` 等规范异常，框架在进程内同样将其分类与 `ExecutionState` 自动映射至工具调用审计与安全错误提示。
- **跨服务暴露强制守约**：凡纳入[内置 MCP Service](../GLOSSARY.md) 对外暴露的工具，强制满足严格输入输出模型、结果元数据、字节上限裁剪与统一错误信封（详见 [ADR 0030](0030-embedded-mcp-service.md)）。

## 共享停机排空预算与双端脚本协同

新增 `AGENT_SHUTDOWN_TIMEOUT_SECONDS`（默认 10 秒，硬上限 60 秒）作为全局共享排空预算，取代此前 `serve.py` 中硬编码的 2 秒优雅停机窗口。停机信号到达时，服务立即撤销就绪、调用 `runs.begin_shutdown()` 并停止准入新的集成与入站调用，在统一截止时间内等待在途调用结束；超时后取消可取消的异步任务，同步阻塞资源的释放通过 `runner.finish_with(...)` 延迟至活动调用结束后执行，避免卡死逆序资源清理。Linux `service.sh` 与 Windows `service.ps1` 的外层停机等待窗口同步与该预算对齐。
