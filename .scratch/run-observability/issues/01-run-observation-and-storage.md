# 01: 运行观测与持久化

Status: done

Blocked by: None (can start immediately)

## 交付目标

业务应用不改接入方式，运维人员就能从控制台按运行标识找到应用、Agent、会话、耗时和异常阶段。服务重启后仍能核对已保存的运行记录。用户删除会话后，对话及运行观测一起清理，独立审计继续保留。

## 分工与接口

01 实施者在运行入口装配观测与 JSON 日志，向 02、03 提供按归属写入的快照、步骤和审计契约。可选写入按设计 §4.1 限时回收，明细缺失不改变内存计量。必要审计须单独提交并确认。向 06 提供 `RunStore.finish` 的可选私有原因参数。

在同一迁移中新增 `t_run.internal_reason` 及汇总、步骤、审计三表。私有原因只随实际终态提交，内部汇总按运行关联读取。同步权限、恢复、升级与回退说明。按服务根清单和版本装配一次脱敏输出器，沿用部署环境接管日志。负责 `tools/policy.py`、`catalog.py` 及 `test_catalog.py` 的名称脱敏，04 复验两种接入来源。真实 PostgreSQL 验收由 07 留证。

**规格依据**　[故事 1、2、3、4、5、6、14、22、25、29、30、31、32](../spec.md#user-stories) · [决策 1](../spec.md#1-模板自动采集普通用户沿用原有入口) · [决策 3](../spec.md#3-单次运行的用量预算) · [决策 4](../spec.md#4-独立工具审计与故障处理) · [决策 5](../spec.md#5-追溯实际使用的资源) · [决策 7](../spec.md#7-保存恢复和删除) · [验收清单](../spec.md#验收清单)

**设计依据**　[1.3 改动位置与依赖方向](../design.md#13-改动位置与依赖方向) · [2.2 框架内部接口](../design.md#22-框架内部接口) · [3 记录的身份、字段与状态](../design.md#3-记录的身份字段与状态) · [4 事务、清理与迁移](../design.md#4-事务清理与迁移) · [5.1 一次运行的生命周期](../design.md#51-一次运行的生命周期) · [5.3 预算阻断与正常交付](../design.md#53-预算阻断与正常交付) · [8 内部约束与实施顺序](../design.md#8-内部约束与实施顺序)

## 验收

本单提供运行级证据。02 汇总 A04，04 汇总 I05，06 汇总 I01、I02，07 负责跨路径和双库验收。

- [x] **A01、A02 · 默认采集**　用原有 HTTP API 并发发起两次运行，无业务采集代码也能逐行解析控制台 JSON。核对应用与模板版本、Agent、会话、运行和开始至终态提交的总耗时，失败和停止能定位到阶段。从单独挂载的后端启动，不依赖宿主前端或父目录。重复装配不重复输出，不额外写日志文件。
- [x] **A03、A04、I05 · 可见范围与故障隔离**　替换要求输出 `tool=extra` 的断言。未注册名称含私有标记或换行、无效 Skill、服务名及传输异常只留安全分类，获准工具仍能调用。核对 JSON 逐行可读，无原始用户编号、凭据、正文和异常原文。关闭日志或让可选步骤持续阻塞，回答仍可交付，后续快照标记明细缺口。
- [x] **I01、I02 · 一次运行一次收尾**　覆盖未开始即关闭、停止、撤权、提交竞争及提交确认后收尾中关闭。确认终态后不再提交，只有一条结束事件，任务和连接被回收。重试使用新运行号。检查依赖方向、业务接口、成功快照与公开投影。
- [x] **I06 · 迁移与隔离**　从唯一头 `0006_context_fragments` 接续 `0007_run_observation`，验证两条旧历史收敛、七张应用表、序列权限及旧运行 `internal_reason` 为空。SQLite 格式 5 文件原样保留，格式 6 同库重启。跨用户或已删除会话的观测写入被拒绝。
- [x] **E01、I06 · 记录生命周期**　在 SQLite 上验证快照重复及乱序、不同步骤并存、分批清理、迟到写入和审计独立保留。模拟终态已提交但汇总缺失或未收尾。仅预算阻断保留内部原因 `budget_exceeded`，其他失败及停止不写入该原因。恢复不重发结束事件，详情、历史及 SSE 无私有字段。

## 验证记录

2026-12-22，Windows、Python 3.13.9、项目锁定依赖。以下 pytest 均从各自工作树的 `backend/` 使用主仓 `.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q` 运行，测试目录相对 `tests/framework/`。

- A01、A02、I01、I02 在 `17f0967` 验证。运行 `fast/test_runtime.py`、`fast/test_imports.py`、`fast/test_observation_log.py`、`test_timeouts.py`、`test_runs.py` 及归档超时、保存后异常两个关联用例，65 项通过。独立服务根仅放应用、清单和测试支持，隔离导入后用 POST 和可控模型完成运行，清单与两条首尾日志一致。合并存储后在 `c387ed9` 复验并发、控制台损坏、创建读取和受理确认丢失，4 项通过。
- A03、A04、I05 在 `c679906` 验证。运行 `test_catalog.py`、`test_nacos.py`、`test_mcp_transport.py`、Skill 索引、依赖矩阵及静态、恢复、不重放的 MCP 关联用例，71 项通过。两种来源都过滤私有名称与异常。运行中日志由专用输出器逐行解析，目录日志按日志消息解析。在 `1345042` 运行 `fast/test_observation.py` 和依赖矩阵，9 项通过。持续慢写被取消，收尾保留绝对累计值和缺口。运行中的模型与 Skill 联用分别由 02、05 复验。
- E01、I06 在 `1a91015` 验证。运行 `test_store_observation.py`、`test_store.py`、`test_store_purge.py`、`test_store_migrations.py`、`test_sqlite_storage.py`、`test_run_context_migration.py`、`fast/test_imports.py`，75 项通过。覆盖 2,501 条记录分批清理、重启、删后迟到写入、审计独立保留、私有原因与旧文件保护。修订 PostgreSQL 约束后在 `c886689` 复验 SQLite 格式与观测存储，14 项通过。
- I06 在 `c886689` 使用获准的 PostgreSQL 17.12 测试库。先复现 SQLSTATE 42601，再为约束中的列名加引号。用 `upgrade`、`verify` 从 0006 升级，原有 16 条运行的标识和状态不变，私有原因均为空。仅向专项进程设置 `STORE_TEST_POSTGRESQL_URL` 和 `PYTHONPATH=tests`，用 unittest 运行 `framework.test_observation_postgres` 与 `framework.test_store_postgres`，7 项通过。事务内临时 schema 从空库、两条 0005 和 0006 收敛至 0007，确认表列、访问权限、序列、索引、并发归属和删除保护。跨路径强退专项由 07 单列。
- I06 在 `8c1fb73` 用相同测试库复验。原实现的逐条往返使可选步骤超过 1 秒，已改为单条语句锁定并更新。用可控端点执行隐藏预查与模型请求，工具及模型成功，输入 11、输出 7 与汇总一致，删除返回 204。`test_concurrent_snapshots_and_delete_are_scoped_to_owner` 验证归属、并发、删除和非法明细导致整次写入回滚。SQLite 的 `test_store_observation.py` 和 `test_model_observation.py` 共 26 项通过。
