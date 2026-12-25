# 02: 有界并发调用器、阻塞线程隔离与无状态受控 HTTP 客户端

Status: done

Blocked by: 01: 受控外部资源生命周期、执行策略配置与健康就绪

## What to build

在系统集成框架层交付面向外部业务系统（MES / FDC / WMS）的受控执行与传输引擎，并在应用装配期接入统一的 `ExecutionSupervisor`：

1. **有界并发与阻塞线程隔离**：提供 `BlockingExecutor` 与 `CallRunner`，支持可嵌套且只缩不延的单调截止时间 `budget()`、异步与阻塞调用的并发槽位准入与排队（满额或排队超时返回 `CONCURRENCY_EXCEEDED` / `not_sent`），以及同步阻塞调用超时/取消后的“迟到线程持续占用名额直至真正退出”保护与 `finish_with(finalizer)` 延迟资源释放机制。
2. **无状态受控长连接池 `HttpClient`**：实现符合 `ManagedClient` 协议的共享连接池客户端，强制固定 Origin 相对路径校验、默认禁跟随重定向、禁自动重试、禁环境代理自动信任、无跨调用共享 Cookie；对无压缩与 `gzip`/`deflate` 响应执行流式增量解压字节硬上限拦截（防范压缩炸弹）；支持透传 `extensions` 与 `IntegrationCallContext.before_http` 钩子；当业务对受信下游显式开启 `propagate_correlation=True` 且最终目标匹配固定 Origin 时透传 `X-Agent-Run-ID` / `X-Agent-Invocation-ID`（默认不发送且禁止静态默认头伪造保留头）。

## 规格与设计依据

- **规格依据**：[用户故事 5–7、9、10](../spec.md#user-stories) · [实现决策 3、4（受控 HTTP 与对账头透传）](../spec.md#implementation-decisions) · [验收清单 SI03、SI04（传输与对账头部分）](../spec.md#验收清单)
- **设计依据**：[§2.2 HttpClient 无环接缝](../design.md#22-httpclient-与直连-request_guard-的无环接缝) · [§3.1 框架集成层模块](../design.md#31-新增框架集成层appframeworkintegrations) · [§4 公开扩展接口](../design.md#4-公开扩展接口appextensions) · [关键流程 3 阻塞线程保护](../design.md#3-同步阻塞-sdk-超时与迟到线程保护)

### 对后续工单的交接契约

- 向 `03` 提供稳定可用的 `HttpClient`（含 `before_http` 接缝、`extensions` 透传、对账头透传）与 `CallRunner`（含 `budget()`、`run_async`/`run_blocking` 与 `DependencyError` 分类）。
- 向 `04` 提供挂载于 `ExecutionPolicy._supervisor` 的全局 `ExecutionSupervisor`（`attach`、`stop_admission`、`shutdown(timeout_seconds)`）及 `CallRunner.finish_with`。

## 验收

本单承接 `SI03` 以及 `SI04` 的受控 HTTP 传输与对账头透传部分（`SI04` 的直连守卫协同由 `03` 承接）。

- [x] **共享预算与并发排队拒载（SI03）**：验证 `CallRunner.budget()` 内层只能缩短不能延长外层剩余时间；验证异步与阻塞调用达到并发上限后按 `queue_max_size` / `queue_timeout_ms` 排队，满队或排队超时精确返回 `DependencyError(CONCURRENCY_EXCEEDED, NOT_SENT)`；验证 `run_async` 拿到名额后才创建协程。
- [x] **慢阻塞线程名额保护与延迟清理（SI03）**：验证 `run_blocking` 超时或被取消时调用方立即收到超时异常（未执行即取消标 `not_sent`，已进入线程标 `unknown`），但工作线程真正退出前名额不归还、新请求继续受并发限制；验证 `finish_with` 在无在途时立即释放、有迟到线程时延迟至最后一个调用真正结束后自动执行清理。
- [x] **固定 Origin 与传输安全加固（SI04）**：验证 `HttpClient` 拒绝带凭据/查询串的 `base_url`、拒绝反斜杠或跨 Origin 路径、不跟随 3xx 重定向、不跨请求共享 Cookie、拒绝非白名单调用请求头与非法查询参数。
- [x] **增量解压字节上限防 OOM（SI04）**：验证未压缩响应以及 `gzip`/`deflate` 压缩响应在超过 `max_response_bytes`（含声明超长与压缩炸弹实际解压超长）时立即中止读取并返回 `DependencyError(RESPONSE_TOO_LARGE, UNKNOWN)`；未超限时返回完整可读的已缓冲 `httpx.Response`。
- [x] **对账头条件透传与防伪造（SI04）**：验证默认 `propagate_correlation=False` 不发送 `X-Agent-Run-ID` / `X-Agent-Invocation-ID`；开启 `propagate_correlation=True` 且处于活动 `IntegrationCallContext` 时仅向匹配固定 Origin 的请求透传有效标识，无活动上下文时不发空头；禁止客户端默认头预设保留对账头。
- [x] **全局排空协调器契约（SI03、为 04 铺路）**：验证通过应用策略派生的 `CallRunner` 自动附着到 `ExecutionSupervisor`，`shutdown(timeout)` 停止新准入、唤醒排队者返回 `DEPENDENCY_UNAVAILABLE` / `not_sent`、在预算内等待在途结束并在超时后取消可取消异步任务。

## 验证记录

- 集成分支：`feat/system-integration-runtime`（实现提交 `a78c9d6`，合入 `482f2d7`，代码评审修复 `c972318` 补齐 `zlib.flush()` 零多 MB 分配、截断流 `eof` 拦截、`Accept-Encoding` 大小写无关及发包前 `before_http` 槽位/超时解耦）
- 关联测试：`.\.venv\Scripts\python.exe -E -X utf8 -m pytest -q tests/framework/fast/ tests/framework/test_integration_resources.py tests/framework/test_integration_execution.py tests/framework/test_extensions.py` → 220 passed（合入后）；代码评审修复后 359 passed, 2 skipped (Linux-only), 124 subtests passed
