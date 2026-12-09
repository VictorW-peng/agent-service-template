# 接入生命周期与运行入口

Status: done

> 本工单的完成状态仅适用于首版 HTTP 实现。[官方 SDK 接入规格](../spec.md)单独验收。

Blocked by: 无

负责人：后端运行入口。依据[首版设计](../design.md)。

main.py、agent.py 与运行入口测试。使用 02 的 open_catalog()、for_run(run_id)、toolkit、unavailable、call，测试可注入替身。

- [x] 以可控目录和模型运行 `test_runs.py`，8 项测试通过。验证 lifespan 在首个请求前开启目录、两种响应保留工单结果并说明设备状态无法核实、目录刷新计入 90 秒总超时，以及原有本地时钟、追问与截断处理。完整目录和注册适配器合入后的全量回归由 04 记录。
