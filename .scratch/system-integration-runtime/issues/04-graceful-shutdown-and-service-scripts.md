# 04: 共享停机排空预算与双端启停脚本协同

Status: done

Blocked by: 02: 有界并发调用器、阻塞线程隔离与无状态受控 HTTP 客户端

## What to build

打通从应用服务器信号处理到 Linux / Windows 外层启停脚本的共享停机排空链路，取代此前硬编码的 2 秒 Uvicorn 优雅停机、30 秒 Linux 固定循环与 4 秒 Windows Job 等待：

1. **应用与服务器共享排空**：`AgentServer`（`serve.py`）改为读取 `AGENT_SHUTDOWN_TIMEOUT_SECONDS`（默认 10s，硬上限 60s）作为 `timeout_graceful_shutdown`；收到停机信号时立即置 `app.state.shutting_down = True`（使 `/api/health` 立即返回 HTTP 503）、调用 `runs.begin_shutdown()` 并通知 `ExecutionSupervisor` 停止新准入；在 `lifespan` 退出阶段按同一剩余预算排空在途集成调用（超时取消可取消异步任务，再逆序关闭托管资源，慢阻塞资源通过 `finish_with` 延迟收尾不卡死退出）。
2. **启动预检与双端启停脚本等待窗口对齐**：`scripts/listener.py` 在启动前校验集成执行策略与停机预算配置并输出第 4 行 `shutdown_seconds`；Linux `service.sh` 原子记录 `.runtime/<project>.wait-seconds` 并在 `stop` 时按动态窗口等待与清理；Windows `project.ps1` / `common.ps1` / `worker.ps1` / `process-job.cs` 将 `shutdownSeconds` 写入 `service.json`，通过 `Get-ShutdownBudgets` 计算内层（`InnerWaitMs`）与外层（`OuterWaitSeconds`）窗口并传给 `TemplateProcessJob.Stop(waitMs)`。

## 规格与设计依据

- **规格依据**：[用户故事 20、22](../spec.md#user-stories) · [实现决策 7（共享停机排空与脚本协同）](../spec.md#implementation-decisions) · [验收清单 SI08](../spec.md#验收清单)
- **设计依据**：[§1 停机脚本窗口核对](../design.md#1-设计依据与现状核对) · [§3.2 脚本改动落点](../design.md#32-既有框架与脚本改动落点) · [§5.1 停机配置项](../design.md#51-新增环境变量纳入-config_keys-与-envexample) · [数据结构 §4 运行时记录扩展](../design.md#4-启停脚本运行时记录扩展) · [关键流程 4 共享停机排空](../design.md#4-共享停机排空与双端脚本协同)

### 分工与平台验证说明

- 本单与 `03` 相互独立，在 `02` 完成后即可并行推进。
- 涉及共享配置加载与双端启停脚本，须同时覆盖 Python 单元测试、Windows PowerShell 脚本测试，以及 Linux `service.sh` 停机等待记录与边界逻辑检查。

## 验收

本单承接 `SI08`。

- [x] **应用停机立即摘流与共享排空（SI08）**：验证收到停机信号或调用 `AgentServer.shutdown()` 后，`/api/health` 立即切换为 HTTP 503、新集成调用立即被拒（`DEPENDENCY_UNAVAILABLE` / `not_sent`）、排队等待者立即唤醒；在 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 预算内完成的在途调用平滑结束，超出预算的可取消异步任务被取消，随后资源按逆序关闭且阻塞客户端延迟收尾不阻塞进程退出。
- [x] **Uvicorn 与 `listener.py` 预检及输出（SI08）**：验证 `AgentServer` 读取 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 传入 `timeout_graceful_shutdown`；验证 `scripts/listener.py` 拦截非法集成策略/停机配置并输出包含第 4 行停机秒数的完整结果。
- [x] **Windows 启停脚本与 Job 等待窗口对齐（SI08）**：验证 `project.ps1`、`common.ps1`、`worker.ps1` 与 `process-job.cs` 正确持久化 `shutdownSeconds`、按 `Get-ShutdownBudgets` 计算覆盖最大 60 秒配置的内外层等待预算并传入 `TemplateProcessJob.Stop(waitMs)`；兼容既有重复启动测试并补充预算边界测试通过。
- [x] **Linux 启停脚本动态等待与清理（SI08）**：验证 Linux `service.sh` 原子写入 `.runtime/<project>.wait-seconds`（覆盖最大 60 秒预算，不再受 30 秒固定循环截断）、拒绝符号链接或非法记录、`stop` 按记录动态等待并在停止或清理陈旧 PID 时移除记录文件。

## 验证记录

- 集成分支：`feat/system-integration-runtime`（实现提交 `3bf5bf4`，合入 `987ecfe`，代码评审修复 `c972318` 将 `AGENT_SHUTDOWN_TIMEOUT_SECONDS` 环境变量下限严格对齐至规格 `1..60`）
- 关联测试：
  - `.\.venv\Scripts\python.exe -E -X utf8 -m pytest -q tests/framework/fast/test_imports.py tests/framework/test_integration_execution.py tests/framework/test_service.py tests/framework/test_shutdown.py scripts/tests/test_listener_shutdown.py` → 全部通过（含 Windows `ShutdownBudget.Tests.ps1` / `RepeatedStart.Tests.ps1` 与 Git Bash 下 `scripts/linux/service.sh` 函数级动态等待与清理测试；Linux 实机后台启停用例在 Windows 环境跳过）
  - `pwsh -NoProfile -File scripts/windows/tests/ShutdownBudget.Tests.ps1` → 通过（exit 0）
