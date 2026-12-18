# 评审记录

## 评审摘要

- 当前轮次　常规 3 / 3，用户授权追加 2 / 2
- 本次操作　追加第 2 轮增量复审，仅审查 PostgreSQL 单账号调整及受影响的回归路径。
- 评审结论　**正式评审通过**，适用于 `codex/sqlite-storage` 上 `f2758f0` 加本轮单账号差异。
- 未解决阻塞项　0 项，待复验 0 项。R01 已通过。R02 保留原版本的复验记录，R02、R03 涉及的人工改表场景均已移出验收范围。
- 非阻塞建议　0 项
- 必要验收　工作区 12 / 12 项通过，整项取消 0 项，失败 0 项。第 10 项按单账号要求通过。第 02 项沿用 `f2758f0` 已通过的独立容器验收，原始补证与勾选记录单独提交。
- 下一步　单账号调整可以提交。合入目标分支并验证后，按项目流程同步现行文档并关闭规格。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | [事务与并发](design.md#事务与并发)、[工单 02](issues/02-concurrent-writes.md)。已受理运行提交终态时，另一连接持有 SQLite 写锁超过 5 秒 | 修复前任务退出后运行仍占用会话，解锁后追问返回 409 | `9934147` 实测写锁和读事务分别阻塞终态写入，解锁后均正常完成，追问成功 |
| R02 | P1 | 原版本已通过，现已移出范围 | 人工新增独立唯一索引或默认值为 SQL 空值的必填列妨碍写入 | 此类改动可能在写入时才暴露错误 | 第 3 轮的通过结论适用于 `f6ba79c`。本次删除对应专项检查和测试，无需继续保证识别这些改动 |
| R03 | P1 | 范围调整，已关闭 | 第 3 轮样本人工添加了带文本默认值的必填列，超出用户确认的[兼容范围](spec.md#本地文件和写入) | 原版本的默认值试写可能误拒此类文件 | 第 3 轮复现结果保留。试写逻辑已删除，未将人工改表场景计为复验通过 |

### R01　首次评审时写锁超时后，后台任务退出但运行没有终态

按[现行运行规则](../../docs/current/agent-service.md#L15)，数据库临时不可用时允许推迟终态确认。`a3b9460` 一旦丢失负责收尾的任务，锁释放后仍无法自行确认终态。

1. 用 `with_model(default_storage=True)` 和可控模型从常规入口运行。在 `RunHooks.after_saved` 暂停，用同一进程的第二条连接对该文件执行 `BEGIN IMMEDIATE`，再放行回调。
2. 持锁 5.8 秒。日志记录 `Could not persist run … (StorageError)`，运行仍为 `running`，但 `runs.active` 已没有该任务。
3. 回滚释放写锁，等待 1.5 秒。运行仍为 `running`，归档回调执行 1 次。同会话追问返回 409，指向原运行。停止返回 202，状态变成 `stopping`，没有任务继续收尾。

[Store.finish](../../backend/app/framework/db/store.py#L345) 通过 [`_write`](../../backend/app/framework/db/store.py#L115) 获取写锁。[异常转换](../../backend/app/framework/db/store.py#L30)将本次 SQLite 锁超时转为 `StorageError`，[提交重试](../../backend/app/framework/runtime/recovery.py#L9)只捕获 `DatabaseUnavailable`。[任务完成回调](../../backend/app/framework/runtime/runs.py#L84)随后移除任务并记录错误。[现有测试](../../backend/tests/framework/test_sqlite_concurrency.py#L56)在受理阶段持有真实写锁，另一个场景[直接抛出可重试异常](../../backend/tests/framework/test_sqlite_concurrency.py#L112)，未覆盖终态写入的实际异常转换。

复验时让可识别的终态提交在临时锁冲突解除后完成，保留受理超时返回 503 且不派发的行为。确认仅有一个 `run.ended`，同会话可以追问并使用正确的成功记录，模型、工具和归档都不重复执行。重试范围限于已有的可识别提交，结构错误等永久故障不能进入重试。

### R02　两种不兼容的文件都能通过启动检查

按[本地文件和写入](spec.md#本地文件和写入)及 [ADR 0009](../../docs/adr/0009-agent-storage-selection.md)，应在启动时识别不兼容文件并保留原库。以下用两个独立的临时工作区，从常规入口各初始化一次，关停后分别修改测试库，保持格式号不变，再从原工作区启动。

| 启动前的改动 | 实测结果 | 原因 |
|---|---|---|
| 完成一轮对话后执行 `CREATE UNIQUE INDEX extra ON t_run(session_id)` | 健康检查 200，同会话第二次 `POST /api/runs` 返回 503 | [唯一约束与索引检查](../../backend/app/framework/db/sqlite.py#L74)只逐个查找预期索引，额外的独立唯一索引未被识别，导致历史运行也占用唯一键 |
| 在空库执行 `ALTER TABLE t_run ADD COLUMN required TEXT NOT NULL DEFAULT NULL` | 健康检查 200，首次 `POST /api/runs` 返回 503 | [额外列检查](../../backend/app/framework/db/sqlite.py#L61)只判断默认值是否为 Python 的 `None`。反射结果为字符串 `"NULL"`，无法给必填列提供有效值 |

复验时分别断言启动失败并提示备份和重新初始化，原文件内容及已有标记保持不变，没有创建替代空库。另用兼容文件验证重复启动、读历史和同会话追问正常。

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本　目标分支 `main`，共同祖先 `365f551`，交付分支 `codex/sqlite-storage`，HEAD 为 `a3b9460`。检查 `git diff main...HEAD`、`git diff HEAD` 和未跟踪文件。实施提交包括 `5187032`、`013ecd2`、`157cc14`、`01e8a04`、`d589a48`、`e0f3904`。最后一次代码变更至交付版本仅更新验收记录。工作区另有术语表、ADR 0002 和 0010 至 0013 的无关变更，未计入本次交付。
- 检查范围与证据　对照[规格](spec.md)、[设计](design.md)、ADR 0004、0005、0006、0008、0009 和五张工单，从统一启动入口追踪环境变量选库、文件初始化、业务 schema、事务、HTTP/SSE、重启恢复和失败路径。下表按[验收清单](spec.md#验收清单)原顺序记录，06、08 的新增反例改变了原交付记录中的通过判断。
- 结论与依据　R01、R02 均在 `a3b9460` 复现，评审未通过。第 02、10 项仍缺必要证据。

| 验收项 | 结论 | 版本与证据 |
|---|---|---|
| 01 首次启动 | 通过 | [工单 03](issues/03-environment-selection.md) · `157cc14`，未设置和留空配置均走 SQLite，完成运行后可读历史 |
| 02 常规交付 | 待补证 | [工单 03](issues/03-environment-selection.md) · 本机按镜像的非开发依赖流程验证通过，缺少 Docker，实际容器启动未验证 |
| 03 正常重启和补读 | 通过 | [工单 04](issues/04-session-recovery.md) · `01e8a04`，跨进程补读事件并核对模型收到原标记 |
| 04 异常重启 | 通过 | `157cc14` 交付记录包含两种存储的五个强退时点，`a3b9460` 本轮复跑 SQLite 全部通过 |
| 05 停止、失败和重试 | 通过 | [工单 04](issues/04-session-recovery.md) · `01e8a04`，核对重试来源、后续输入和删除后重启 |
| 06 并发与写入 | 失败 | `5187032` 同会话受理和跨会话交错场景通过，`a3b9460` 终态写锁超时复现 R01 |
| 07 缺少模型配置 | 通过 | [工单 04](issues/04-session-recovery.md) · `01e8a04`，既有历史可读，新运行返回 503 |
| 08 本地库异常 | 失败 | `013ecd2`、`e0f3904` 已覆盖部分结构异常，`a3b9460` 两种额外约束复现 R02 |
| 09 PostgreSQL 配置或连接异常 | 通过 | [工单 03](issues/03-environment-selection.md) · `157cc14`，错误配置、连接和迁移失败均阻止启动，未切回 SQLite |
| 10 PostgreSQL 回归和切换 | 待补证 | [工单 05](issues/05-postgres-business.md) · `d589a48` 真实单账号及仅变更环境变量的切换通过，迁移锁已有证据，缺少独立迁移账号和运行账号的权限隔离验证 |
| 11 模板业务表 | 通过 | [工单 05](issues/05-postgres-business.md) · `d589a48`，缺少 PostgreSQL 时拒绝启动，配置后核对业务 schema、迁移记录和读写 |
| 12 业务组自接数据源 | 通过 | [工单 05](issues/05-postgres-business.md) · `d589a48`，外部业务查询不改变 Agent 选库 |

本轮执行 `git diff main...HEAD --check` 通过。在 `backend/` 使用已有虚拟环境、独立临时工作区和隔离的数据库配置执行以下检查。

- `.venv/Scripts/python.exe -B -m unittest discover -s tests -p 'test_sqlite*.py'`，12 项通过。
- `.venv/Scripts/python.exe -B tests/check_restart.py`，SQLite 的 `accepted`、`partial`、`preview`、`sdk-saved`、`committed` 五个时点通过。
- `.venv/Scripts/python.exe -B -`，通过测试辅助入口和独立 SQLite 连接分别执行 R01、R02 的复现步骤，三种触发条件均复现。

全量回归沿用[集成验收记录](spec.md#验收清单)中 `e0f3904` 的结果。实施方在获准的 PostgreSQL 测试库运行 `uv run --locked python -m unittest discover -s tests`，256 项通过，0 项跳过。本轮未另连真实数据库，未运行容器。

## 第 1 轮实施方修复记录

2026-12-18，集成分支 `codex/sqlite-storage`，修复前版本 `a3b9460`，复验版本 `9934147`。以下为实施方回归结果，首次评审结论保留至设计方复验。

### R01　待复验 · `fde44cf`

修复前，真实写锁超时后运行未结束。现在仅将 SQLite 返回的 `SQLITE_BUSY` 归入临时不可用，沿用原有可识别提交的重试逻辑。受理流程未改。

- 第二条连接在归档回调期间取得写锁，观测到实际超时后释放。无需重启，原运行完成，仅一个 `run.ended`。模型执行工具请求和结果回答各一次，工具与归档各一次。追问返回 202，以该成功运行为起点，模型收到原回答。
- 受理写锁超时仍返回 503，未派发模型。删除测试库事件表后，终态提交产生不可重试的存储错误。

### R02　待复验 · `9934147`

修复前，已有历史的库加上 `t_run(session_id)` 唯一索引、空库增加 `NOT NULL DEFAULT NULL` 列，均能启动。现在核对独立唯一索引并识别 SQL 空值默认值。两例均由默认入口拒绝启动，提示备份及重新初始化。含标记的原文件逐字节一致，未创建替代库。兼容文件重启、历史读取、补读及追问回归通过。

### 验证命令与范围

在 `backend/` 运行，隔离本机配置，不连接外部数据库。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHON_DOTENV_DISABLED='1'
$env:PYTHONPATH='tests'
uv run --locked python -m unittest framework.test_sqlite_concurrency framework.test_sqlite_storage framework.test_storage_startup
uv run --locked python -m unittest framework.test_sqlite_concurrency.SQLiteViewTests.test_missing_table_is_not_a_retryable_lock_timeout framework.test_runs framework.test_committed_stream
git diff a3b9460...HEAD --check
```

首条测试命令在添加缺表用例前执行，21 项中 20 项通过，1 项跳过（未配置专用库，跳过 PostgreSQL 切换部分）。第二条包含新增缺表用例，38 项全部通过。差异检查通过。第 02、10 项容器和双账号验证仍待补证。

## 第 2 轮 · 增量复审

2026-12-18，**评审未通过**。R01 已通过，R02 重新打开。原验收第 06 项通过，第 08 项仍失败。其余沿用第 1 轮结果，第 02、10 项无新增证据。

- 比较基准与交付版本　目标分支 `main`，共同祖先仍为 `365f551`。核对 `git diff a3b9460 HEAD`、工作区和未跟踪文件。新增 `fde44cf` 和 `9934147`，涉及两个数据库模块及其测试。规格、设计、相关 ADR 和工单均无变更。已核对本文件中的实施方修复记录，其他文档改动与本次复审无关。
- 检查范围与证据　检查 SQLite 锁超时的异常转换、可识别提交的重试、受理失败行为、独立唯一索引和额外必填列的兼容性检查，复跑常规启动、历史读取及追问路径。

### R01　已通过 · `fde44cf`

[异常转换](../../backend/app/framework/db/store.py#L42)识别 `SQLITE_BUSY`，复用已有终态和带来源标识事件的提交重试。[并发测试](../../backend/tests/framework/test_sqlite_concurrency.py#L75)核对模型、工具和归档没有重放。受理超时仍返回 503 且不派发，缺表错误未进入重试。

另从默认入口在 `after_saved` 暂停，分别用第二条连接执行 `BEGIN IMMEDIATE` 和 `BEGIN` 后读取 `t_run`，各持锁 5.8 秒。两次均观察到重试，释放锁后原运行在同一进程内完成，只有一次归档和一个 `run.ended`。追问均返回 202 并完成，`base_run_id` 指向原运行。

### R02　重新打开 · `9934147`

[新增启动测试](../../backend/tests/framework/test_storage_startup.py#L67)和独立复验均确认，原两例已拒绝启动，错误提示包含备份和重新初始化，原文件逐字节不变且未创建替代库。独立唯一索引的修复已通过。

剩余问题在[额外必填列的默认值检查](../../backend/app/framework/db/sqlite.py#L61)。当前只比较去除首尾空白并转为大写后的文本是否为空串或 `NULL`。以下两个默认表达式都会产生 SQL 空值，无法满足必填列约束。

1. 在两个独立临时工作区用默认入口初始化空库，关闭应用。分别执行 `ALTER TABLE t_run ADD COLUMN required TEXT NOT NULL DEFAULT ((NULL))` 和 `ALTER TABLE t_run ADD COLUMN required TEXT NOT NULL DEFAULT (CAST(NULL AS TEXT))`，保留原格式号。
2. 在原工作区重启。SQLAlchemy 反射值分别为 `(NULL)` 和 `CAST(NULL AS TEXT)`。两例的 `GET /api/health` 都返回 200，首次 `POST /api/runs` 都返回 503。通过 SQLAlchemy 的 `handle_error` 确认底层错误均为 `NOT NULL constraint failed: t_run.required`。
3. 对照组分别添加带引号的文本默认值 `DEFAULT 'NULL'` 和普通非唯一索引。两例均能启动，首次提问均返回 202 并完成。

复验要求沿用第 08 项。两种无效默认表达式都应在启动时被识别，提示备份和重新初始化，保留原文件和标记，不创建替代库。保留上述对照组及首轮用例，确认有效的文本默认值仍可写入。

### 本轮验证

- `git diff a3b9460...HEAD --check` 通过。
- 在 `backend/` 运行 `.venv/Scripts/python.exe -B -m unittest -v framework.test_sqlite_concurrency framework.test_sqlite_storage framework.test_storage_startup`，共 22 项，21 项通过，1 项跳过（未配置专用库，跳过 PostgreSQL 切换子场景）。
- 在 `backend/` 用 `.venv/Scripts/python.exe -B -`、`with_model(default_storage=True)` 和独立临时 SQLite 文件执行上述复验，隔离本机连接配置。本轮未连接真实 PostgreSQL 或启动容器。

## 第 2 轮实施方修复记录

### R02　待复验 · `f6ba79c`

2026-12-18，基于 `9934147`。修复前，两项评审反例及 `NULLIF(1, 1)` 均能错误启动。`f57a037` 改为仅对额外必填列在独立内存表试写默认值，避免在原文件执行试写。自审发现给无引号文本统一加括号会误拒兼容库，`f6ba79c` 已修正。

- 原独立唯一索引、直接 NULL、双层括号 NULL、CAST 和 NULLIF 均拒绝启动，提示备份和重新初始化。含标记的原文件逐字节不变，无替代库。
- 普通非唯一索引和文本默认值可同时使用。首次提问返回 202 并完成，实际写入文本 `NULL` 和 `hello`。兼容文件重启、历史读取及追问通过。
- 检查仅验证启动时的试写结果，不能保证非确定性表达式在未来每次插入时均返回非空值。

在 backend 下隔离 dotenv 和外部数据库，设置 PYTHONPATH=tests 后执行。

- `f57a037`，`.venv/Scripts/python.exe -B -m unittest framework.test_sqlite_concurrency framework.test_sqlite_storage framework.test_storage_startup`，23 项中 22 项通过，跳过 PostgreSQL 切换子场景。
- `f6ba79c`，`.venv/Scripts/python.exe -B -m unittest framework.test_sqlite_storage framework.test_storage_startup`，16 项中 15 项通过，同一子场景跳过。`git diff 9934147...HEAD --check` 通过。
- R01 沿用设计方通过结论。第 02、10 项容器与双账号证据无变化。

## 第 3 轮 · 增量复审

2026-12-18，**评审暂停，待人工决策**。R02 的原有问题均已修复。本轮改动引入了兼容文件被误拒的回归，单列 R03。常规轮次已用完，未启动追加评审。

- 比较基准与交付版本　目标分支 `main`，共同祖先 `365f551`。核对 `git diff 9934147 HEAD`、`git diff HEAD` 和未跟踪文件。`f57a037` 引入独立内存表试写，`f6ba79c` 修正部分无引号文本。交付差异仅涉及 SQLite 适配器和启动测试，工作区另有本记录中的修复说明。术语表和其他 ADR 的变动与本次复审无关。
- 检查范围与证据　沿用原规格、设计、ADR 0009 及工单 01，重点检查必填列默认值的反射及试写、启动失败时的文件保护和兼容文件重启。第 2 轮通过的 R01 无相关改动，沿用原结论。

### R02　已通过 · `f6ba79c`

`9934147` 已拦截独立唯一索引及直接的 SQL 空值，仍漏掉可求值为空的表达式。本轮从默认入口复测独立唯一索引、`NULL`、`((NULL))`、`(CAST(NULL AS TEXT))`、`(NULLIF(1,1))`。五例均在启动阶段拒绝，提示备份及重新初始化，标记可读，原文件逐字节不变，没有替代库。

在同一兼容文件中增加普通非唯一索引和三个必填列，默认值分别为 `'NULL'`、`hello`、`0`。重启后能按原标识读取历史，追问返回 202 并完成，起点是原成功运行。两行分别读回相同的文本和数字。

### R03　兼容文件的有效文本默认值被改写后误拒 · P1

[默认值试写](../../backend/app/framework/db/sqlite.py#L56)用 Python 的 `isidentifier()` 判断是否给反射出的默认值加括号。SQLite 能直接使用 `DEFAULT "ready"` 写入文本，试写时却变成 `DEFAULT ("ready")`，建表报错 `default value of column [value] is not constant`。合法的无引号文本 `test$1` 也会走到这个分支。触发条件是已有文件多出采用这类默认值的必填列，模板原样生成的文件不受此例影响。

1. 在独立临时工作区用默认入口完成一轮对话，关停后执行 `ALTER TABLE t_run ADD COLUMN label TEXT NOT NULL DEFAULT "ready"`。另用一份独立文件将默认值换为 `test$1`。
2. 在 `f6ba79c` 重启，两例均报结构不兼容并提示备份、重新初始化。原文件未改写，应用无法访问原会话。
3. 对同一文件，仅在测试进程内将 `_verify_table` 替换为 `git show 9934147:backend/app/framework/db/sqlite.py` 中的上一版函数。两例均启动成功，历史查询 200，追问 202 并完成，原记录和新记录均能读出预期文本。还原当前检查后再次启动仍被拒绝。单引号 `DEFAULT 'ready'` 在两版检查下都通过。

复验应保留原默认值语义，验证以上两种文件可直接重启、读取历史、继续对话及写入正确的文本。保留 R02 的拒绝用例和原文件保护检查。无需改写已有文件。

### 本轮验证与待决事项

- `git diff 9934147...HEAD --check` 通过。
- 在 `backend/` 隔离 dotenv 和外部数据库，运行 `.venv/Scripts/python.exe -B -m unittest -v framework.test_sqlite_storage framework.test_storage_startup`。16 项中 15 项通过，跳过 1 项 PostgreSQL 切换子场景。
- 在 `backend/` 运行 `.venv/Scripts/python.exe -B -`，使用 `with_model(default_storage=True)`、独立 SQLite 文件和可控模型，执行上述 R02 复验及 R03 对照实验。未启动容器或连接真实 PostgreSQL。
- 待用户决定是否继续修复 R03 并授权追加 1 轮增量复审。若决定收窄兼容范围或接受该具体风险，需记录适用范围。第 02、10 项的验收缺口不随该决定自动取消。

## 人工决策 · SQLite 兼容范围调整

2026-12-18，用户确认 SQLite 只保证模板自行生成的表结构，人工改动不纳入兼容要求。适用于 `f6ba79c`，保留第 3 轮历史，不增加轮次。

- **R03 关闭。** 两个反例均需手工向 `t_run` 添加列。按[修订后的设计](design.md#初始化与兼容性)，人工改表后能否启动或读写均不参与交付判定。未修改代码，原复现结果仍然有效。R01、R02 的历史复验结论保留。
- **第 03、08 项通过。** 第 03 项沿用[工单 04](issues/04-session-recovery.md)的模板原库跨进程重启、事件补读和追问结果。第 08 项沿用[工单 01](issues/01-sqlite-file.md)和第 3 轮 `f6ba79c` 的文件测试，覆盖不可写位置、文件损坏、缺失或未知格式号、原文件保留及处理提示。移出人工改表样本后，范围内没有失败项。
- **代码评审通过，验收待完成。** 仍需[工单 03](issues/03-environment-selection.md)的实际容器启动和[工单 05](issues/05-postgres-business.md)的 PostgreSQL 双账号权限隔离证据。本次决定未取消任何整项验收。

## 追加第 1 轮 · 精简 SQLite 兼容逻辑

2026-12-18，用户明确授权针对本次精简追加 1 轮增量复审。常规轮次保留 3 / 3，追加轮次已用 1 / 1。

- **比较基准与交付版本**　目标分支 `main`，共同祖先 `365f551`。上轮版本与当前 HEAD 均为 `f6ba79c`，`git diff f6ba79c HEAD` 为空。核对 `git status --short`、`git diff HEAD` 和相关未跟踪文件。后端差异限于下述三个文件，新增 17 行、删除 107 行。规格、设计、ADR 0009 和工单按已确认的人工决策核对。其他特性的改动不计入本次评审。
- **启动与结构检查**　从[选库入口](../../backend/app/framework/db/startup.py#L20)追踪到[初始化](../../backend/app/framework/db/sqlite.py#L96)与[结构检查](../../backend/app/framework/db/sqlite.py#L50)。已删除对额外必填列默认值的内存试写及额外独立唯一索引的专项判断。保留模板声明的列、键、约束、索引和活动运行过滤条件检查。既有文件仍先验格式和结构，再通过可回滚的短事务检查可写性，失败不会补表、清库或换库。
- **测试覆盖**　[文件测试](../../backend/tests/framework/test_sqlite_storage.py#L78)使用真实运行数据验证缺失及未知格式号时原文件不变，另覆盖损坏文件和缺少 SDK 表的文件。[常规启动测试](../../backend/tests/framework/test_storage_startup.py#L51)删除手工改表的拒绝与放行样本，保留默认入口、历史读取、事件补读和追问。运行期缺表测试用于区分永久错误与锁超时，仍保留。R01 的重试路径、环境变量选库及 PostgreSQL 代码未改动。
- **验证结果**　[工单 01](issues/01-sqlite-file.md#兼容范围精简与回归)记录本次实际命令和隔离条件。后端 258 项中 251 项通过、7 项因无专用 PostgreSQL 连接跳过、0 项失败。SQLite 五个强退窗口全部通过。`git diff --check` 对本次变更通过。
- **结论**　未发现新的阻塞项或非阻塞建议。代码评审通过，验收待完成。规格 10 / 12 项通过。第 02 项的实际容器启动、第 10 项的 PostgreSQL 双账号权限隔离仍待补证，未关闭规格。

## 2026-12-18 第 02 项补证

`f2758f0` 在 WSL 2 的 CentOS10 内完成真实镜像构建和 Compose 启动。固定镜像、命令、应用身份和工作区，依次使用 SQLite、专用 PostgreSQL、原 SQLite，三次健康检查和会话查询均返回 200。详见[工单 03](issues/03-environment-selection.md)。本次仅补验收证据，不增加评审轮次。第 10 项双账号待验。

## 2026-12-18 PostgreSQL 单账号调整与第 10 项验收

用户明确要求只配置一个账号。第 10 项改为核对单账号迁移、权限校验、应用读写、重启及存储切换。旧记录中的双账号权限隔离要求已取消，保留原评审时的判断供追溯。

基于 `f2758f0` 的工作区已完成后端、专用库和独立迁移验证，见[工单 03](issues/03-environment-selection.md#单账号启动回归)和[工单 05](issues/05-postgres-business.md#单账号回归)。本次记录只更新验收依据，未将此前 SQLite 兼容精简的正式评审结论扩展至单账号改动。

## 追加第 2 轮 · PostgreSQL 单账号增量复审

2026-12-18，用户授权仅针对本次单账号调整追加一轮。常规 3 / 3，追加 2 / 2。

- **范围**　目标分支 `main`，共同祖先 `365f551`。上轮实施结果为 `f2758f0`，`git diff f2758f0 HEAD` 为空。本轮核对 `git diff HEAD` 和 `git status --short`，只审查单账号差异。未重开 R01 至 R03。
- **启动与迁移**　按 [ADR 0009](../../docs/adr/0009-agent-storage-selection.md) 和[设计](design.md#启动与关闭)追踪 [Web 装配和独立迁移](../../backend/app/bootstrap.py) 到[数据库入口](../../backend/app/framework/db/startup.py)。只用 `POSTGRESQL_DATABASE_URL` 选库，迁移、校验和运行共用一个引擎。迁移或校验失败时释放引擎并阻止启动，不改写本地文件。缺少连接时，独立迁移和声明模板业务表的应用均明确失败。
- **权限与兼容**　[迁移](../../backend/app/framework/db/migrations.py)保留事务锁、分域修订和业务 schema 检查。[权限校验](../../backend/app/framework/db/permissions.py)核对表和序列，无跨账号授权或回收操作。未改修订及业务声明接口。[部署指南](../../docs/first-deployment.md#已有环境升级)已说明已有对象的权限和所有权要求。
- **复测**　在 `backend/` 隔离 dotenv 和真实连接，设置 `PYTHONPATH=tests`，额外保留一条无效的旧迁移配置。运行 `.venv/Scripts/python.exe -B -m unittest framework.test_store_migrations framework.test_business_database framework.test_storage_startup`，共 27 项，25 项通过，2 项因未提供专用库跳过。旧配置未干扰默认 SQLite、单引擎启动和异常处理。
- **验收依据**　复用[工单 05](issues/05-postgres-business.md#单账号回归)同一实现的真实专用库全量 257 项、两库各 5 个强退时点、独立迁移和迁移锁结果。核对测试中的 3 秒锁等待反例与切换场景的 45 秒等待，应用超时未改。容器验收使用独立任务提供的 `f2758f0` 证据，本轮未重建镜像。提交范围内 `git diff --check` 通过。
- **结论**　正式评审通过。未发现新增阻塞项或非阻塞建议，无待补验收证据。第 02 项的独立补证保留在工作区，本轮提交仅包含单账号调整及其评审记录。
