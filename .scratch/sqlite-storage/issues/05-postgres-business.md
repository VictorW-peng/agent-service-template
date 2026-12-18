# 05: PostgreSQL 回归与业务存储验证

Status: done

Blocked by: [03 环境变量选库与统一启动](03-environment-selection.md)

## 交付目标

PostgreSQL 只配置 `POSTGRESQL_DATABASE_URL`，同一账号负责应用迁移、权限校验和日常读写，保留原有修订和数据。业务团队可在同库独立维护业务表，也可自行接入外部数据源。切换 Agent 存储时，两边历史独立保留。

**协作约定**　复用工单 03 的启动和重启测试入口。负责 PostgreSQL、切换与业务接入用例及相关行为修复。真实联调仅使用已获准的专用测试库。缺少授权或可用实例时先完成可离线验证的部分，真实库验收保留未勾选。

**规格依据**　[用户故事 3、6、7、14、15、16、17、18](../spec.md#user-stories) · [验收 10、11、12](../spec.md#验收清单)

**设计依据**　[已确认范围与现状差异](../design.md#已确认范围与现状差异) · [启动与关闭](../design.md#启动与关闭) · [事务与并发](../design.md#事务与并发) · [内部约束与执行检查](../design.md#内部约束与执行检查)

## 验收

- [x] 在获准测试库用同一个账号执行应用启动、独立迁移及日常读写，核对迁移锁、各域修订和所需权限。未设置 `POSTGRESQL_DATABASE_URL` 时独立迁移明确失败，不创建 SQLite 文件。
- [x] 用两个连接验证 PostgreSQL 写锁期间可读取已提交的快照和事件。复测提交回执丢失、删除与补读交错、进程重启后的会话历史和成功上下文。核对实际数据库类型并记录结果。
- [x] 固定应用启动命令、参数、工作区和身份。`POSTGRESQL_DATABASE_URL` 留空时在 SQLite 保存 A，填写连接并重启后在 PostgreSQL 看不到 A、可保存 B。清空该变量并重启后可见 A、不可见 B。全程不复制、不删除两边数据。
- [x] 对声明模板业务表的应用，未配置 PostgreSQL 时启动即提示依赖。配置后验证同库独立业务 schema 的迁移、所需权限及业务读写，原有 Agent 运行数据仍可查询。
- [x] 对只接入外部业务系统的应用，通过可控业务接口完成查询。仅提供业务侧连接时 Agent 运行数据写入 SQLite，添加模板 PostgreSQL 连接后改写入 PostgreSQL。业务侧无需向模板注册第二套数据源。
- [x] 将上述可重复场景纳入回归测试，核对业务扩展接口不变、无新增 PostgreSQL 修订或跨库迁移。区分离线结果和专用库实测证据，不在记录中暴露凭据。

## 验证记录

以下为原版本验证结果。单账号调整后的复测单独记录。

2026-12-18，Windows，Python 使用主仓库 backend 虚拟环境，在工作树 backend 运行。禁用自动加载本机配置，仅从主仓库 .env 读取获准的运行连接并映射到 STORE_TEST_POSTGRESQL_URL。

- 离线，合并工单 04 后的 a139ba1，设 PYTHONPATH=tests，运行 `python -B -m unittest framework.test_storage_startup framework.test_business_database`。14 项执行成功，含 3 项 PostgreSQL 相关跳过。声明业务表且无连接时报错，外部设备路由可在 SQLite 下查询。
- 专用库，d589a48，`python -B -` 通过 unittest.main 运行 framework.test_storage_startup、framework.test_business_database、framework.test_store_postgres，16 项全部通过。含两连接下写锁期间读取快照和事件、提交回执丢失、删除与事件补读交错。用随机独立 schema 和最小业务修订验证版本、运行权限、提交后读回及原会话可见。测试后移除该 schema。未改业务扩展、生产修订或新增数据迁移。
- 切换另以 `python -B -c <固定测试脚本>` 启动四个独立进程，每次使用 app.main:app、同一临时工作区、身份及模型替身。仅改变 `POSTGRESQL_DATABASE_URL`。SQLite 写 A，PostgreSQL 对 A 返回 404 并写 B，SQLite 对 A 返回 200、B 返回 404，PostgreSQL 再次读取 B 返回 200。验收后才删除该脚本创建的 B。回归用例另以同一业务路由查询独立的设备库，两侧均返回 pump。
- 集成验证，157cc14，`uv run --locked python tests/check_restart.py` 在 SQLite 和专用 PostgreSQL 各通过 5 个强退窗口。单账号独立迁移、迁移锁等待后成功由集成方验证。该版本未验证账号隔离，现已按用户决定移出范围。

- 在 backend 执行 `python -m app.migrate`。013ecd2 在 PostgreSQL 15.17 用另一连接持有 AgentDB1 事务锁，pg_locks 可见迁移等待，释放后退出码 0。547733b 在隔离工作区移除连接后退出码 1，报 PostgreSQL runtime URL configuration failed，未创建 SQLite 文件。两次之间 PostgreSQL 迁移流程未改动。

## 单账号回归

2026-12-18，Windows，`codex/sqlite-storage` 基于 `f2758f0` 的工作区。在 `backend/` 禁用 dotenv 自动加载，隔离工作区和应用配置。只使用已获准的 PostgreSQL 15.17 专用测试库。未修改数据库账号、对象所有权或已有修订。

- 独立迁移运行 `uv run --locked python -m app.migrate`。未配置连接时非零退出，提示需要 `POSTGRESQL_DATABASE_URL`，工作区未生成 SQLite 文件。仅设置这一项后，用另一连接持有 `AgentDB1` 事务锁，从 `pg_locks` 观察到迁移进程等待同一锁。释放后命令退出码为 0。迁移前后均通过 `verify` 核对 SDK 和模板修订、表、序列及所需权限。
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`。调整远程库用例等待方式前，离线 257 项，251 项通过，6 项因需要 PostgreSQL 跳过。将 `STORE_TEST_POSTGRESQL_URL` 指向上述专用库，最终全量回归 257 项全部通过，无跳过。核对单引擎迁移与校验、失败阻止启动、会话与事件、SQLite 与 PostgreSQL 切换、外部数据源查询、独立业务 schema 迁移和读写。业务表缺少 INSERT 或序列不可用的场景采用离线模拟，未在专用库撤权。
- 补充业务权限反例前，专用库全量 256 项通过。补测后，`test_snapshot_and_replay_can_read_while_writer_holds_session_lock` 在两次全量及一次单测中触发原先的 3 秒总耗时上限。用 `python -B -` 分段计时，在同一行写锁未释放时，新建读连接的三次读取合计 4.83 秒，复用连接为 2.33 秒，解锁后为 2.61 秒，三组快照、游标和事件均符合预期。该用例要验证写锁是否阻塞读操作，现仅在该测试的读连接设置 `lock_timeout = '3s'`，不再限制建连及三次远程读取的总耗时。执行 `uv run --locked python -m unittest framework.test_store_postgres.PostgreSQLTests.test_snapshot_and_replay_can_read_while_writer_holds_session_lock`（`PYTHONPATH=tests`）通过。另以 `python -B -` 核对读连接复用及超时配置，普通快照可读，故意在同一行执行 `SELECT … FOR UPDATE` 时约 3.39 秒返回 `55P03`。未改应用或数据库全局配置。
- 其后一次全量回归中，持锁读取已通过，但切换到专用库写入 B 时，`wait_run` 在 15 秒内未等到终态，测试退出后运行被标为中断。已核对运行标识及所属会话，通过应用删除接口清理该测试会话并确认记录已移除。仅切换用例按重启脚本的 45 秒等待单次运行，其他调用仍默认等待 15 秒。
- 运行 `uv run --locked python tests/check_restart.py`。分别不设和设置 `STORE_TEST_POSTGRESQL_URL`，SQLite、PostgreSQL 各通过 `accepted`、`partial`、`preview`、`sdk-saved`、`committed` 五个强退时点。脚本核对实际数据库类型、两次重启后的历史、工具未重放和续问上下文。
- 仓库根目录运行 `git diff --check`（限本任务文件），并检查本轮改动文档的本地文件链接。应用、示例配置、当前部署指南和本特性规格均已移除旧配置项。

## Standards

未发现硬性规范违规。自审建议合并两组启动失败用例中重复的脱敏与文件保护断言、更新开发指南中 `connection.py` 的职责、删除部署指南中选择多组命令的提示。三处均已处理。

## Spec

未发现单账号运行逻辑错误或范围外行为。自审指出缺少业务表与序列权限不足的反例，以及上述两处指南还有旧描述。已补充两种权限不足的断言并修订指南。

规范检查 3 项建议，主要是测试断言重复。规格检查 2 项建议，主要是业务权限失败路径覆盖不足。均已处理。
