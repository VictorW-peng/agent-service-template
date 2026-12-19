# 04 · 并行隔离与性能验收

Status: done

**交付行为**　消除共享资源干扰，验证全部离线场景并选择默认执行方式。由集成负责人统一执行基准命令和记录证据，实施者处理并行隔离代码与回归测试。

**Blocked by**　01 pytest 入口与离线边界，02 SQLite 建库与运行等待，03 快速单元组与用例分层

**实施归属**　impl-04。共享接口与其他工单的职责见[设计 §3、§5–7](../design.md)及[分工](../design.md#8-工单分工)。

## 验收

- [x] A03、A06 核对切换前后的收集清单、拆分对照、成功及条件跳过，验证完整离线行为。
- [x] A07 迁移文件和导入扫描无竞态，检查独立会话、工作区、锁与计时用例的连续、换序和并发结果。
- [x] A08 单进程、2 和 4 个工作进程同范围运行，记录全部结果与默认策略复验。
- [x] A09 五档场景对照，包含脚本、启动与退出开销，记录性能差距和未解决风险。

## 验证记录

### A07 资源隔离

2026-12-19，Windows，Python 3.13.9、pytest 9.2.0、pytest-xdist 3.9.0。在 `backend/` 复用集成分支的锁定开发环境，以下 `python` 指该环境的解释器。

在 `08d717a` 的多迁移头用例中先增加目录断言，原目录落在 `app/` 内，单独执行该节点时断言失败。修复版 `f6057be` 为每个迁移用例创建独立临时业务根目录，禁止在 `app/` 和 `tests/` 内写入临时修订。保留业务声明路径校验、真实迁移文件和仓库扫描。单跑业务数据库模块与仓库扫描，6 项、10 个子测试通过，仅真实业务迁移因需要 PostgreSQL 跳过。

单独以两个进程运行仓库扫描与多迁移头用例，分别在 `gw0`、`gw1` 通过。下列组合按正序、反序和四进程各运行一次，每轮 13 项和 4 个子测试通过，0 跳过。为复用同一标记 `marker`，每轮保留两次 HTTP 辅助模块的收集。四进程时两次标记用例分别在 `gw1`、`gw2` 通过。仅原库重开可见历史，独立库会话列表为空，按原运行 ID 查询返回 404。真实 SQLite 写锁超时后可重新受理，回环服务的心跳没有延长首包或空闲期限。

模板脚本测试在独立临时仓库内切换目录，清理时先恢复原目录。MCP、停机和超时测试都由系统分配回环端口，未发现需要串行执行的冲突。全量结果和策略见下文。

```powershell
$env:PYTHONDONTWRITEBYTECODE = "1"
$runner = @("-B", "-m", "pytest", "-p", "no:cacheprovider")
$scan = "tests/framework/fast/test_imports.py::ImportPolicy::test_repository"
$heads = "tests/framework/test_business_database.py::MigrationTests::test_multiple_heads_abort_before_schema_creation"
python @runner tests/framework/test_business_database.py $scan -q
python @runner -n 2 -v $scan $heads
$cases = @(
    $scan
    $heads
    "tests/framework/test_http_fixture.py"
    "tests/framework/test_timeouts.py::TimeoutTests::test_loopback_heartbeats_cannot_extend_first_or_idle_wait"
    "tests/framework/test_sqlite_concurrency.py::SQLiteConcurrencyTests::test_external_writer_timeout_leaves_no_admission"
    "tests/framework/test_sqlite_storage.py::SQLiteRestartTests::test_restart_preserves_history_only_in_original_workspace"
    "tests/framework/test_mcp_transport.py::TransportTests::test_registered_http_transports_list_and_call_original_name"
    "../scripts/tests/test_lifecycle.py::Lifecycle::test_upgrade_rejects_ignored_business_alias"
    "tests/framework/test_http_fixture.py"
)
$reverse = $cases.Clone()
[array]::Reverse($reverse)
python @runner --keep-duplicates -v --disable-warnings @cases
python @runner --keep-duplicates -v --disable-warnings @reverse
python @runner --keep-duplicates -v --disable-warnings -n 4 @cases
```

### A03、A06、A08、A09 全量与性能

集成负责人在 `1db94d0` 完成全量验证。旧版 439 个测试方法均保留，含新增项共收集 447 项。详见[行为对照](../evidence.md#行为对照)及[跳过原因](../evidence.md#范围与跳过)。

在自审前的版本上，[局部验证](../evidence.md#pytest-局部验证)与[全量对照](../evidence.md#全量并行对照)共五档均达到目标。单进程、双进程与两次四进程均退出 0，每次 441 通过、6 个方法整体跳过。带 `-q` 的三轮另报 1 个子测试跳过和 303 个子测试通过，已用单节点核实显示差异。默认局部单进程，离线全量在 `backend/` 推荐 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`，保留 `-n 0` 单进程复现。无额外串行项。

自审修复后的全量单独计时，复验结果和与目标的差距见[最终集成复验](../evidence.md#最终集成复验)。性能目标作为评估依据，不作为验收时限。
