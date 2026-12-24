# 03: 写入查重、回执核实与审计恢复

Status: done

Blocked by: 02 运行内确认与执行控制

## 交付目标

报修已经成功但回答失败时，用户重试能得知原工单的办理结果。若回执丢失，先核实原操作，事实不明时提示人工核实。服务重启不续跑旧请求，删除会话后仍能审计实际写入。

## 分工与接口

沿用 02 的持久化结构与派发记录，完成双库迁移、运行角色权限、恢复和回退验证。按业务键识别一笔可独立核实的写入，关联原始提问与每次尝试。向 04 提供稳定的操作标识、当前授权下的回执查询与结算接口。源端负责实际去重、业务事务和补偿。

**规格依据**　[故事 18～19、31～34、37～39](../spec.md#user-stories) · [决策 5、6、8](../spec.md#implementation-decisions) · [验收清单](../spec.md#验收清单)

**设计依据**　[§4.1 业务识别与回执](../design.md#41-对外接口) · [§8 状态与事务](../design.md#8-状态表和事务) · [§9 迁移和回退](../design.md#9-迁移部署和回退) · [§11 重试与恢复](../design.md#11-操作识别重试与恢复) · [§14 验收证据](../design.md#14-验收入口与证据) · [§16 内部检查](../design.md#16-内部约束与故障注入)

## 验收

本单汇总 D01、D02、D03、D04、E01、E02、I01、I05。分别对照用户历史、受限审计、下游实收、实际写入次数及回执。

- [x] **D01 操作识别**　同一提问处理两条同码报警，重试与重新生成时调换顺序，再另行提交相同文字。核对原始运行、当前运行、调用、确认和操作五类标识。不同报警独立查重，同一笔写入跨重试沿用操作标识，另提问题不按文本关联。
- [x] **D02 已完成与未执行**　让写入成功后回答或展示失败，重试时仅取当前获准回执，源端仍只写一次。明确未派发、用户拒绝或请求过期后，新运行重新按策略办理。内容变化重新识别与确认，不覆盖旧记录或复用旧同意。
- [x] **D03 结果未知**　丢失响应后先查原操作。分别模拟完成、明确拒绝、查无记录、查询故障和无查询能力。查询成功不等于写入完成。未知时停止后续写入并提示人工核实，换工具、换键或重试均不能绕过。核实允许重提同一笔时沿用原操作号，重新授权并按需确认。
- [x] **D04、I05 审计**　逐次核对可信主体、发起方、授权依据、确认人、时间、决定、派发和源端事实。直接执行不生成虚构决定。必要审计或预留失败零派发，结算失败保留线索且不重放。原始凭证和未筛选参数不留存。
- [x] **I01 迁移**　验证模块依赖、双库版本、约束、索引和运行角色权限。旧 SQLite 文件原样保留，不自动迁移或覆盖。PostgreSQL 从旧版本升级后历史完整，重复升级安全，有任务 09 数据时拒绝有损降级。
- [x] **E01、I05 SQLite 恢复**　按 §11.3 在等待中、决定已提交、派发预留前后和结算前后分别中断，连续重启两次。未决请求失效，已提交记录保留，预留后无法证明交接时按未知处理。验证并发决定、重试、删除和迟到回执，用户历史删除后审计仍在。
- [x] **E02、I05 PostgreSQL 恢复**　在获准专用测试库重复上述恢复、删除与重试场景。并发提交相同或相反决定，核对唯一有效决定、事件和实际写入次数。记录实际数据库环境与迁移版本。

## 验证记录

Windows、Python 3.13。复用 02 的迁移与权限结果，以下路径相对 `backend/`。分批用 `./service.ps1 test -q` 按节点选例，专项显式使用独立进程。

| 项目 | 验证和实际结果 |
| --- | --- |
| D01～D03 | `tests/framework/test_operation_retries.py` 17 项和本地工具、直连、脚本相关回归合计 29 项及 4 子项通过。真实 AgentScope 与 HTTP API，模拟外部客户端和 SDK，真实脚本子进程。两条报警换序、重试、重新生成保持各自操作号，另提问题独立。未发出需重新决定，已完成只交付当前授权回执。无记录、查询故障、仍未知和无查询能力时均阻止换键重发。 |
| D02～D04、I05 | `test_write_reconciliation.py`、`test_operation_store.py`、`test_confirmation_flow.py` 共 34 项通过。完成和拒绝分开，拒绝后仅明确允许的新尝试能重新确认。查询超时后重试核实，原同意保持，执行从未知转完成，旧事件保持原样。业务事务在未核实前受阻。 |
| D04、I05 | `test_confirmation_audit.py` 与 `test_store_observation.py` 合跑 11 项通过。新增结算回滚后前者 3 项复验通过。预留失败无写入且未消费，结算回滚后审计仍留预留，重试没有再次写入。删除会话后查询返回 404，调用与确认审计仍在，不含私有字段。 |
| I01 | 见 [02](02-run-confirmation-and-dispatch.md#验证记录) 的双库升级、权限与导入验证。`test_sqlite_storage.py`、`test_store_migrations.py`、`test_run_context_migration.py` 新增三表后旧时间默认值计数由 14 改为 20，复验通过。SQLite 旧文件保留，PostgreSQL 已分别验证空库回退与拒绝有损降级。 |
| E01、E02 | SQLite 3.51.0 格式 8 和授权 PostgreSQL 17.12、`0009_tool_confirmation`，分别运行 `tests/framework/test_operation_recovery.py` 及 `python tests/check_operation_restart.py`。PostgreSQL 在专项进程中设置 `STORE_TEST_POSTGRESQL_URL` 和 `PYTHONPATH=tests`，存储测试使用 `python -m unittest -v framework.test_operation_recovery`。两库各 5 项通过，包括决定竞争、原终态、删除和迟到回执。 |

两库各 8 个 Store 进程强退窗口通过，独立计数文件模拟下游，两次重启后事件、游标和审计一致。prepared、waiting、approved、arming 均为 0 次写入、unsent。armed 为 0 次、unknown。received 与 settling 为 1 次、unknown。settled 为 1 次、completed。补充改用直写也不能取得第二次预留的断言后，两库分别复验 armed、settling、settled 通过。强退专项不启动 SDK 和 HTTP，接口另见上表。

开发自审补验。`9ef2c86` 在声明时拒绝同步 `receipt.lookup`，统一回执状态校验。用新增反例验证修复前失败，修复后策略选例、`test_write_reconciliation.py`、`test_operation_retries.py` 合计 31 项及 11 子项通过。PostgreSQL 17.12 补跑 `OperationRecoveryTests` 的终态重启、删除与迟到回执竞争、并发相反决定三个用例，加两项同夹具临时检查，共 5 项通过。临时检查分别在 arm 后不结算直接 finish，确认重启前已为 approved、unknown，以及在确认到期后单独取消调用，再提交同意，结果保持 expired。测试按随机应用号清理数据。

`7ca2a37` 补验 `test_confirmation_audit.py`、`test_write_reconciliation.py` 中的 `uncommitted_settlement` 与 `test_retry_after_lookup_timeout`，合计 3 项通过。确认写入结算回滚时，终态历史明确显示待核实，重试不能重复执行。

B05、E02 在 PostgreSQL 17.12 上用 `OperationRecoveryTests.test_late_settlement_updates_unknown_history_once` 通过。已停止运行的原写入迟到结算后，从 unknown 更新为 completed，停止状态保持。UTC 受理时间和公开摘要可回读，重复结算未覆盖原值。
