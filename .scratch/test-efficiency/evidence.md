# 本地 Python 测试验收记录

[规格](spec.md) · [设计](design.md) · [实施工单](issues/)

## 环境与方法

2026-12-19，本地 Windows，20 个逻辑处理器，32 GiB 内存，CPython 3.13.9，uv 0.9.26，AgentScope 2.0.12。起点为 `82ee9cd`，`8897fda` 仅加入测试效率的规格、设计和工单。工作区独立，不含并行开发的未提交修复。

先用 `uv sync --locked --offline` 准备依赖。用 PowerShell 的 `Diagnostics.Stopwatch` 对每条命令从启动到退出计时，将标准输出和错误一起写入临时日志。开启 uv 离线模式，禁止加载开发用 dotenv，不设置专项测试变量。记录测试过程返回的成功、失败、跳过和退出码。完整回归比较后端与模板脚本的合计墙钟时间。进程导入、收集、分发、清理与退出计入，首次安装依赖不计入。

## 原执行方式

后端命令在 `backend/` 执行。局部样本将进程的 `PYTHONPATH` 设为 `tests`，全量前恢复。脚本命令在仓库根目录通过同一 uv 项目解释器执行。

```powershell
uv run --locked python -m unittest framework.test_imports.ImportPolicy.test_dependency_matrix
uv run --locked python -m unittest framework.test_imports framework.test_runtime framework.test_generation.GenerationTests.test_invalid_configuration
uv run --locked python -m unittest framework.test_generation
uv run --locked python -m unittest framework.test_generation framework.test_tool_boundary
uv run --locked python -m unittest discover -s tests -v
uv run --locked --project backend python -m unittest discover -s scripts/tests -v
```

旧版后端 429 项中通过 423 项、跳过 6 项，含启动用时 373.77 秒（unittest 自计 366.687 秒）。模板脚本 10 项中通过 9 项、跳过 1 项，用时 36.45 秒（自计 36.127 秒）。合计 **410.22 秒**。首次快速组在全新开发环境中耗时 47.91 秒，其中 unittest 自计 1.248 秒。两次复查分别为 6.42 和 6.61 秒，首次差异主要出现在测试计时之外。保留全部三次，未归因于具体系统服务。

## pytest 局部验证

集成版本 `08d717a`，pytest 9.2.0、pytest-xdist 3.9.0。以下命令从 `backend/` 执行，未设置额外的 PYTHONPATH。三次快速组均通过。模块和跨模块的选择包含下沉后的规则用例。

```powershell
uv run --locked pytest -q tests/framework/fast/test_imports.py::ImportPolicy::test_dependency_matrix
uv run --locked pytest -q tests/framework/fast
uv run --locked pytest -q tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py
uv run --locked pytest -q tests/framework/test_generation.py tests/framework/fast/test_generation_rules.py tests/framework/test_tool_boundary.py
uv run --locked pytest --collect-only -q
```

| 场景 | 旧版用例与耗时 | 新版用例与耗时 | 目标 |
| --- | --- | --- | --- |
| 导入规则单例 | 1 项，0.28 秒 | 1 项，1.58 秒 | ≤ 5 秒 |
| 快速组 | 13 项，47.91 / 6.42 / 6.61 秒，中位 6.61 秒 | 17 项，4.84 / 4.20 / 4.06 秒，中位 4.20 秒 | ≤ 15 秒 |
| 生成参数 | 10 项，18.04 秒 | 15 项，11.99 秒 | ≤ 30 秒 |
| 生成参数与工具授权 | 14 项，22.77 秒 | 19 项，14.42 秒 | ≤ 60 秒 |

单例的端到端耗时增加约 1.3 秒，新版 pytest 自计执行仅 0.03 秒。其余局部场景缩短，全部达到目标。运行基准期间有其他任务在独立工作区做定向检查，数字反映本机开发体验，不能据此推断其他环境的固定倍数。

## 范围与跳过

将旧命令的详细输出与 pytest 的收集结果按模块文件名、测试类与方法名比对。原有 439 个标识均唯一且在新版中保留。两份测试模块移到快速组，另增 5 项参数规则和 3 项测试辅助回归，共 437 项后端测试、10 项模板脚本测试。pytest 单独报告的子测试不叠加到该数字。原 26 组非法配置与保留的真实启动检查见 [03 迁移清单](issues/03-fast-rules.md#迁移清单)，建库与等待的实测见 [02 验证记录](issues/02-db-wait.md#验证记录)。

离线运行跳过业务库迁移 1 项、PostgreSQL 存储 4 项、存储启动 1 项和真实镜像交付 1 项。未启用数据库与镜像专项，不连接真实模型，不运行前端、独立重启脚本或 Compose。此改动不涉及前端、产品存储或实际重启逻辑。业务测试自动发现、受控失败、空选择、清理及生产依赖比对见 [01 验证记录](issues/01-pytest-offline.md#验证记录)。

**跳过计数的读法。** 447 个测试方法中有 6 个方法整体跳过（5 个 PostgreSQL、1 个 Docker）。另有 1 个存储切换方法先跑 SQLite，只有 `storage="PostgreSQL"` 子测试跳过。使用 `-q` 时 pytest 同时报告这个父方法通过和该子测试跳过，所以汇总是 441 passed、7 skipped。另报的 303 个通过子测试不重复计入方法数。旧版 unittest 的 6 个后端跳过也包含这个子测试。完整对照中 Nacos SDK 的 Pydantic 配置弃用警告按进程重复显示，未屏蔽。

## 全量并行对照

相对局部验证版本，`1db94d0` 唯一新增的代码变化是将临时业务迁移移出源码扫描范围，保持原有节点与行为。每批独立执行，按实际执行顺序列出。多进程使用 pytest-xdist 的 worksteal 调度，空闲进程可分担未开始的用例。数据库锁、外部进程重启、真实时钟及脚本用例均保留，无额外串行清单。针对共享文件的复现、正序、反序和并发检查见 [04](issues/04-parallel-evidence.md)。

```powershell
uv run --locked pytest -q -n 4 --dist worksteal --durations=15
uv run --locked pytest -q -n 2 --dist worksteal --durations=15
uv run --locked pytest -q -n 0 --durations=15
uv run --locked pytest -n 4 --dist worksteal
```

| 模式 | 墙钟耗时 | 通过 / 跳过 / 通过子测试 | 退出码 |
| --- | ---: | --- | ---: |
| 4 进程，含慢用例报告 | 107.41 秒 | 441 / 7 / 303 | 0 |
| 2 进程，含慢用例报告 | 163.55 秒 | 441 / 7 / 303 | 0 |
| 单进程，含慢用例报告 | 287.00 秒 | 441 / 7 / 303 | 0 |
| 4 进程，复验时省略 `-q` 与慢用例报告 | 105.76 秒 | 441 / 6 / 未单列 | 0 |

**建议全量使用 4 个工作进程。** 从 `backend/` 运行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`，保留子测试跳过原因和慢用例列表。四进程两轮均低于 120 秒，按原始计时取中位数为 106.58 秒，较原执行方式节约 303.64 秒（74.0%）。单进程相较原执行方式缩短 30.0%，这个差值包含执行器与测试实现共同变化。四进程相较新版单进程再缩短 62.9%。日常选例保留单进程，用 `-n 0` 排查并行差异。性能目标仅用于评估，未增加 PR 限时要求。

第一轮四进程中，跨版本升级保留业务目录（11.62 秒）、重启恢复已提交记录（10.85 秒）和发布流程中断恢复（9.97 秒）耗时较长。真实文件锁和运行期限也存在不可省略的等待，保留这些检查。资源较紧的机器可以使用单进程或两进程执行相同集合。

### 核对 6 与 7 的报告差异

对四轮报告逐条比对，全部跳过相同的 6 个测试方法，均为整项跳过。复验未展示 PostgreSQL 子测试。在同一版本、相同环境下只复跑这个节点，两次均退出 0。

```powershell
$node = "tests/framework/test_storage_startup.py::StorageStartupTests::test_external_lookup_and_storage_switch"
uv run --locked pytest $node
uv run --locked pytest -q $node
```

前者显示 1 通过。后者显示 1 通过、1 跳过，原因是 `SUBSKIPPED(storage='PostgreSQL')`。锁定版 pytest 9.2.0 在默认输出级别下不展示通过和跳过的子测试，`-q` 会列出。失败子测试在两种模式下均会报告。这解释了汇总差异，四轮执行范围一致。

## 行为对照

在旧版与每轮完整回归中核对以下测试模块及观察结果。除生成参数的规则拆分和迁移用例的临时目录外，表中原有行为断言保持不变。模块名均相对 `backend/tests/framework/`。

| 行为 | 代表模块 | 公开结果与故障场景 |
| --- | --- | --- |
| 规则和模型 | `test_generation`、`test_runs` | 参数映射、错误字段和脱敏，模型失败写入历史且不暴露上游凭据 |
| 工具授权与可见性 | `test_tool_boundary`、`test_tool_results` | 未授权工具无法被动态启用，模型与公开侧各自的标记在查询和事件回放中保持隔离 |
| 结构化终稿与追问 | `test_integrated_results`、`test_structured_results` | 本地、直接调用及模拟 MCP 与结构化结果联用。校验通过后可继续追问，回调失败、停止和截断不能交付候选结果或推进上下文 |
| 停止、超时及补读 | `test_runs`、`test_timeouts`、`test_committed_stream` | 指定运行停止、首包与空闲期限、终态前的已提交事件、按 Last-Event-ID 补读 |
| 持久化与恢复 | `test_runs`、`test_sqlite_concurrency`、`test_storage_startup`、`test_sqlite_storage` | 真实写锁、提交确认丢失、写入恢复、重启后回放与继续历史。不同工作区无历史串用 |

## 开发自审复验

2026-12-19，基于 `8c64ee3` 逐项验证本节所在提交的修复。复用集成工作树锁定的 Python 3.13.9 环境，设置 `PYTHONDONTWRITEBYTECODE=1`，在模板或临时派生样本的 `backend/` 运行。此轮仅复验受影响的行为，无跳过，未运行模板全量或真实服务。

| 范围 | 结果 |
| --- | --- |
| 临时派生样本 | 仅复制收集配置，放入框架、脚本和 `orders_test.py` 各 1 项，以及故意失败的 `test.py` 和 `testOrders.py`。修复前 `-n 0` 和 `-n 4 --dist worksteal` 均仅通过 3 项、退出 0。修复后均报 2 失败、3 通过、退出 1。撤销故障后均通过 5 项。 |
| 环境隔离 | 修复前 `test_create_and_read` 在 `AGENT_SITE` 指向不存在的目录时收集失败、退出 4，单设 `RUN_TIMEOUT_SECONDS=0.01` 时运行失败、退出 1。修复后同时注入两者、其他 6 个超时、品牌和生成参数哨兵，5 项通过。临时样本 `tests/test_environment.py` 另验证系统、uv、pytest 和自定义业务变量均保留。 |
| 活动任务 | 5 项及 4 个子测试通过。临时样本 `-c pyproject.toml <样本>/tests/test_run_tasks.py` 验证辅助模块未引入 `app.main`，找不到任务时默认抛出 `KeyError`，允许已结束时返回 `None`。 |
| 终态与事件 | 第 5 次提交后用事件暂停，原等待方式耗尽 15 秒仍未读取公开终态。改用 HTTP 轮询后，读到 `completed` 再开始 4 秒计时并放行第 6 次尝试。工具流同样从公开终态开始等待实时结果，仍限 10 秒。连同等待超时、终态重读和受理确认丢失，5 项通过。 |

下列三组后端命令依次对应环境隔离、活动任务、终态与事件。派生样本和临时探针使用相同的 pytest 启动参数。

```powershell
$pytestArgs = '-B', '-m', 'pytest', '-p', 'no:cacheprovider', '-q'
python @pytestArgs tests/framework/test_runs.py::RunTests::test_create_and_read `
    tests/framework/test_runs.py::RunTests::test_business_branding_and_environment_overrides `
    tests/framework/test_timeouts.py::TimeoutTests::test_connection_and_headers_have_distinct_budgets `
    tests/framework/test_catalog.py::CatalogTests::test_invalid_timeout_is_rejected_without_logging_input `
    tests/framework/test_generation.py::GenerationTests::test_endpoint_switch
python @pytestArgs tests/framework/test_store.py tests/framework/test_committed_stream.py `
    -k "cancelled_executor_releases or stop_cancelling_executor_child or final_batch_precedes_terminal or stop_wakes_blocked_producer or irrecoverable_write_wakes_executor"
python @pytestArgs tests/framework/test_runs.py::RunTests::test_terminal_connection_loss_retries_commit_without_replaying_model `
    tests/framework/test_tool_results.py::LocalExecutionTests::test_blocked_generator_publishes_status_but_no_partial_result `
    tests/framework/test_http_fixture.py::HTTPFixtureTests `
    tests/framework/test_runs.py::RunTests::test_lost_admission_commit_ack_releases_session_without_replaying_input --tb=short
```

## 最终集成复验

开发自审修复 `e3afa13` 合入 `2aeaad2` 后，测试发现规则、配置隔离和公共等待逻辑均有变动。沿用前述本机环境与计时方法，在 `backend/` 执行以下命令。

```powershell
uv run --locked pytest --collect-only -q
uv run --locked pytest -q -n 4 --dist worksteal --durations=15
```

收集耗时 8.44 秒，退出码 0，与自审前的 447 个方法标识逐项一致，覆盖原 439 项及新增 8 项。四进程全量首轮耗时 138.74 秒，超过 120 秒目标，因此用同一命令复验一次，耗时 127.94 秒。两轮均为 441 项通过、7 项跳过、303 个子测试通过，退出码 0。跳过原因与前述带 `-q` 的三轮一致。未执行的专项范围不变。

最终版本四进程两轮的中位数为 **133.34 秒**，较起点 410.22 秒缩短 276.88 秒（67.5%）。中位数比 120 秒目标高 13.34 秒。自审前的对照用来选择并行度，单进程与双进程的全量结果沿用前述记录，最终版单独统计。

首轮慢项包括进程重启与历史恢复（11.85 秒）、不可用路径和 SQLite 锁定错误（11.26 秒）、跨版本升级保留业务目录（10.58 秒）。这些检查包含真实进程、文件竞争或 Git 操作。并行时多项重叠，耗时不能直接相加。两处恢复 HTTP 观察时序的用例均未进入该轮最慢 15 项。现有记录不足以将波动归因于单个因素。保留真实超时、锁与恢复检查。

### 六进程补测

由于四进程两次均未达到 120 秒目标，在这台有 20 个逻辑处理器、32 GiB 内存的机器上补测一次，同样在 `backend/` 运行。

```powershell
uv run --locked pytest -q -n 6 --dist worksteal --durations=15
```

耗时 **103.85 秒**，比原方式缩短 306.37 秒（74.7%）。退出码 0，441 项通过、7 项跳过、303 个子测试通过。逐项比对后，两次四进程与六进程的跳过方法、子测试和原因一致。Nacos SDK 弃用警告每个进程 1 条。

日常选例保持单进程。项目全量推荐经过重复验证的四进程，有余量的开发机可选六进程。六进程只有一次实测，尚不能确认在不同负载或较小机器上稳定达到目标。

## 合入前验证

2026-12-19，将开发分支相对 `82ee9cd` 的测试优化应用到 `origin/main` 的 `41c1a2d`，实际验证提交为 `386bebe`。目标分支新增输出类型 9 项、结构化终稿 2 项、工具结果 1 项。本次共 459 个方法，历史基准的 447 项仅用于此前的性能对照。

在 `backend/` 使用相同计时方式，执行 `uv run --locked pytest -q -n 6 --dist worksteal --durations=15`。端到端 **122.24 秒**，pytest 自计 121.23 秒。退出码 0，453 项通过，另有 312 个子测试通过。5 个 PostgreSQL 方法、1 个 PostgreSQL 子测试及 1 个 Docker 方法按条件跳过。6 条警告均来自 Nacos SDK 的 Pydantic 配置弃用提示。

本轮比 120 秒目标多 2.24 秒，耗时靠前的用例包括进程重启与历史恢复（15.78 秒）、发布恢复（15.27 秒）和跨版本升级（15.06 秒）。完整回归保留这些检查。性能指标用于评估，不作为 PR 限时条件。改动仅涉及本地测试和文档，未运行前端、独立强制重启脚本、真实模型、真实 PostgreSQL、镜像发布或 Compose 专项。
