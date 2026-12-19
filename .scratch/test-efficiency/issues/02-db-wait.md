# 02 · SQLite 建库与运行等待

Status: done

**交付行为**　优化测试库准备与对话等待，用公开返回值复验，保留每个调用方的独立状态、真实锁和时序。

**Blocked by**　无，可立即开始

**实施归属**　impl-02。共享接口与其他工单的职责见[设计 §3、§5–7](../design.md)及[分工](../design.md#8-工单分工)。

## 验收

- [x] A06 正常回答、模型错误、停止、流中断及提交确认丢失均通过。运行详情取自 HTTP，并核对 SSE 回放、历史和后续上下文。
- [x] A07 独立文件、同路径重开、异常回滚与释放、已结束运行、等待超时后继续完成、WAL 读视图和真实写锁超时恢复均通过。并行验证由 04 负责。

## 验证记录

2026-12-19，Windows，基线 `8897fda` 与本工单提交。复用后端开发环境的 Python 3.13.9、AgentScope 2.0.12、SQLAlchemy 2.1.10、aiosqlite 0.22.1。在 `backend/` 用该环境的 Python 执行下列选择，13 项通过、0 跳过，unittest 报告 27.336 秒。新增 3 项均在 `framework.test_http_fixture`。未改生产存储、迁移和重启路径。`check_restart.py` 仅从该辅助模块导入模型与事件回放函数，自行等待进程边界。本工单未执行重启专项和外部服务联调。

```powershell
$env:PYTHONPATH = "tests"
$env:PYTHON_DOTENV_DISABLED = "1"
$env:POSTGRESQL_DATABASE_URL = $env:STORE_TEST_POSTGRESQL_URL = $null
$cases = @(
    "framework.test_http_fixture"
    "framework.test_runs.RunTests.test_create_and_read"
    "framework.test_runs.RunTests.test_lost_admission_commit_ack_releases_session_without_replaying_input"
    "framework.test_runs.RunTests.test_terminal_connection_loss_retries_commit_without_replaying_model"
    "framework.test_runs.RunTests.test_shutdown_cancels_finalization_during_database_outage"
    "framework.test_runs.RunTests.test_conflict_stop_and_late_stop_are_scoped_to_run"
    "framework.test_runs.RunTests.test_stream_replay_reset_and_last_event_id"
    "framework.test_runs.RunTests.test_model_failure_persisted_without_upstream_secrets"
    "framework.test_timeouts.TimeoutTests.test_interrupted_stream_drains_preview_before_ending_and_keeps_last_good_context"
    "framework.test_sqlite_concurrency.SQLiteViewTests.test_run_reads_keep_the_view_where_the_session_was_visible"
    "framework.test_sqlite_concurrency.SQLiteConcurrencyTests.test_finish_recovers_after_real_writer_timeout_without_replaying_work"
)
python -B -m unittest -v @cases
```

### 局部对照

同机在以上环境通过 `python -B -` 运行进程内探针。每组 7 个全新临时文件，用 `time.perf_counter()` 测量进入 `sqlite_database(path)()` 到返回引擎的时长。对话使用同一 `with_model` 客户端，顺序发起 5 个独立会话，模型立即返回 `ok`。用请求钩子记录 `wait_run` 期间针对各运行的详情 GET，并核对运行 ID、终态及回答。以下数据包含首个样本。各轮本机有其他开发任务，数值仅用于选择辅助模块实现，完整命令耗时由 04 记录。

| 项目 | 改动前 | 改动后 |
| --- | --- | --- |
| 建库（毫秒） | 391.5、385.3、444.3、429.5、434.7、483.0、412.6，中位 429.5 | 仅改建库时 182.7、163.4、169.1、147.8、151.7、149.0、141.7，中位 151.7。两处优化后 110.5、104.7、112.0、120.9、122.4、113.1、139.4，中位 113.1 |
| 详情 GET（次） | 17、6、6、5、6，中位 6 | 1、1、1、1、1，中位 1 |
| 等待（毫秒，含运行执行） | 650.7、185.4、187.1、181.8、172.6，中位 185.4 | 611.6、143.4、124.7、113.6、124.2，中位 124.7 |

在 SDK 建表后注入异常，原实现留下 97 个表和索引。显式事务覆盖应用和 SDK 建表后，无残留且文件可重命名。保留按路径独立建库和存在性检查，未引入空库复制或共享文件。

普通对话先在应用事件循环内等待活动任务，超时不取消运行。额外观察一轮，原实现读到受理、运行中和终态，改动后只读到终态。受理确认丢失时后台可能尚在补写且没有活动任务，保留原有 HTTP 查询，共用一个截止时间。
