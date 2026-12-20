# 02: 会话归属与运行隔离

Status: done

Blocked by: 01 身份接入与两项准入

## 交付目标

只有所属应用内的本人能查看和操作会话。两位员工即使都有权查询同一设备，也不能凭对方的链接、运行 ID 或恢复游标读取或改变对方的调查。本人可以跨入口继续对话，重试仍针对原问题并使用当前身份。

## 分工与接口

02 实施者先集中按应用和用户限定的读写入口，在创建事务固定会话归属，保留应用审计含义。由本单统一交付两种存储的结构变更，包含 05 保存成功状态所需的授权清单字段。升级不推断旧用户、不改写已发布修订。执行前核对 MVP 任务 06 是否已合入，按设计选择迁移父修订和 SQLite 格式号。

向 03、04 交付同一运行访问协议。受理时固定身份、对象与运行编号，提供实际目标判定、在用来源登记、复核及失效状态检查。HTTP 请求结束后仍能安全使用，禁止把请求或原始凭据交给后台。03 负责定时复核、失效通知和终态，04 负责在真实取数前后使用该协议。05 负责授权清单随成功状态提交与恢复。

**规格依据**　[故事 2、7–13、15、25、26、34](../spec.md#user-stories) · [决策 2](../spec.md#2-按应用和用户限定会话运行及事件) · [决策 3](../spec.md#3-实际取数和工具调用前复核) · [决策 7](../spec.md#7-开发模式升级与测试隔离) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.2 公开契约](../design.md#22-公开契约) · [3.1 路由准入](../design.md#31-路由准入) · [4 会话归属与迁移](../design.md#4-会话归属成功快照和迁移) · [5 受理与重试](../design.md#5-提交派发追问与重试) · [7.3 两种 SSE](../design.md#73-两种-sse-与网页处理)

## 验收

本单汇总规格 B01、B02、B03、D04、F02 及设计 I02、I03 的验证记录。跨工单检查按下列范围留证。

- [x] **B01 · 读取隔离**　同一后端的两位用户各自生成可辨认的标题、正文、终稿及工具记录。列表与搜索只见本人记录。交换会话和运行 ID 后，详情统一返回 404，不泄露活动状态、忙碌运行号或游标。
- [x] **B02 · 订阅与补读**　覆盖默认 SSE、实时正文预览、断线重连和分页补读。在发送成功响应或捕获待确认预览前核对归属。使用他人的有效游标收不到目标帧，本人仍能恢复，原有游标与去重语义保持不变。
- [x] **B03 · 操作隔离**　在目标运行执行中及结束后跨用户续问、重试、停止和删除。通过本人查询及调用计数确认未增加尝试或改变目标。本人操作保持原有冲突规则。
- [x] **I02 · 并发与清理**　交错受理、停止、删除和清理，确认锁内仍检查同一会话及运行。拒绝跨会话的运行和起点关联。维护入口仅中断本应用未终结运行和清理已删除会话。
- [x] **A01、B04、I04 · 执行隔离**　交错执行两人的提问和追问，核对运行钩子、队列、回复、事件、模型起点及工作空间实际目录。删除一个会话不影响另一个。再以同一用户标识访问不同应用，验证缓存和目录均隔离。
- [x] **D04 · 原问题重试**　切换页面后重试原问题，先查归属，再恢复原问题、对象、输出类型名和执行前起点。按当前身份复核，撤权时无新尝试，重新获权后须主动重试。替换参数、对象不兼容、类型下线仍按原规则拒绝。普通无对象提问保持可用。
- [x] **F02 · 旧记录**　两位用户依次首次登录。旧共享记录原样保留且无人可认领、列出、直达、补读或继续。固定开发身份与正式用户即使同名也隔离。
- [x] **I03 · 迁移**　核对唯一迁移头、归属约束和索引，拒绝归属字段仅一项为空。SQLite 结构与格式号匹配，旧文件保持原样。按实际合入顺序检查与 MVP 任务 06 的版本衔接，双库重启证据由 05 汇总。

## 验证记录

2026-12-20，Windows，使用主工作树的 `backend/.venv`，设置 `UV_PROJECT_ENVIRONMENT` 后在 02 工作树的 `backend/` 执行。MVP 任务 06 的片段表尚未合入，基线为 `0004_run_results` 和 SQLite 格式 2，升级为唯一头 `0005_session_access` 和格式 4。未改写旧修订。后续组合结构须验证格式 5。

| 检查 | 方法和结果 |
| --- | --- |
| B01、B03 | `test_session_access.py` 让两名用户在同一实例对同一设备生成各自的标题、正文、工具记录和终稿。两人各只收到本人一行，核对 `Navigation.tsx` 搜索仅过滤该列表。交叉查询会话和运行均得到相同的 404。运行中本人删除返回原冲突，另一人续问、重试、停止和删除均返回 404，终态后重复检查。操作前后原快照一致，模型调用保持一次。 |
| B02 | 同一用例以目标的有效位置尝试默认流和实时重连，另一人只收到 404。本人按单页一条事件补读，Last-Event-ID 优先，结果与完整流去掉首帧一致。`test_live_stream.py`、`test_committed_stream.py` 另验待确认预览、断线与去重。 |
| I02 | `test_store.py` 验证两种身份类别、同应用大小写不同的用户、跨应用、错误会话关联与成功起点。核对先锁会话再按会话行号锁运行。`test_sqlite_concurrency.py` 与 `test_store_purge.py` 覆盖并发写、停止、墓碑分批清理及强制中断后的续清。无墓碑不能清理 SDK。 |
| A01、B04、I04 | API 受理后同一用户经网页登录接续。两人各两轮用屏障交错执行，钩子、回复、工具与事件标记、模型收到的上轮历史及实际工作目录逐人对应。删除一方后另一方目录和查询保留。相同用户跨应用、跨身份类别另验。`test_agent_service.py` 验证队列认领先于回执、错误绑定、缓存重建与旧目录清理。授权清单随成功提交由工单 05 验收。 |
| D04 | 其他用户重试及续问未触发对象回调。原用户切换入口后撤销对象许可，重试得到 403，没有新运行或模型调用。恢复权限后主动重试才生成第二次执行，原问题、对象、类型和执行前起点一致。业务对象、结构化结果及存储测试覆盖类型下线、替换、对象不兼容、无对象和原起点。 |
| F02、I03 | `test_run_context_migration.py` 用隔离的旧表样本升级，验证旧记录无归属、旧终稿及授权列为空，两人首次登录均不能列出、直达、订阅、续问或重试。独立测试确认同名开发与正式身份隔离。检查 PostgreSQL 离线 DDL、唯一头、索引与约束，SQLite 实测半空拒绝及旧文件逐字节不变。 |

验证命令及版本如下。

```powershell
uv run --locked --no-sync python -m pytest -q -p no:cacheprovider --tb=short tests/framework/fast/test_imports.py tests/framework/fast/test_runtime.py tests/framework/test_session_access.py tests/framework/test_business_context.py tests/framework/test_store_migrations.py tests/framework/test_run_context_migration.py tests/framework/test_store.py tests/framework/test_store_purge.py tests/framework/test_access.py tests/framework/test_agent_service.py tests/framework/test_runs.py tests/framework/test_sqlite_storage.py tests/framework/test_live_stream.py tests/framework/test_store_postgres.py -n 3 --dist worksteal
uv run --locked --no-sync python -m pytest -q -p no:cacheprovider --tb=short tests/framework/test_run_context_migration.py tests/framework/test_session_access.py
uv run --locked --no-sync python -m pytest -q -p no:cacheprovider --tb=short tests/framework/fast/test_runtime.py tests/framework/test_store.py tests/framework/test_committed_stream.py tests/framework/test_live_stream.py tests/framework/test_shutdown.py
uv run --locked --no-sync python -m pytest -q -p no:cacheprovider --tb=short tests/framework/test_tool_results.py tests/framework/test_mcp_acceptance.py tests/framework/test_timeouts.py tests/framework/test_store_postgres.py
uv run --locked --no-sync python -m pytest -q tests/framework/fast/test_run_access.py
```

- `b97a73e` 合入 01 后第一条通过 136 项、127 个子测试。未配置获准的 `STORE_TEST_POSTGRESQL_URL`，5 项真实库测试跳过，双库重启另由工单 05 汇总。
- `141b5cf` 补充共享设备和升级后首次登录 HTTP 验证，第二条通过 8 项、3 个子测试，`git diff --check` 通过。
- `6e7bd04` 第三条通过 60 项、43 个子测试。同版追加 `test_runs.py`、`test_sqlite_concurrency.py`、`test_structured_results.py`、`test_store_purge.py`、`test_run_context_migration.py`、`test_sqlite_storage.py`、`test_business_database.py` 及第四条中前三个模块并用 `-x`，通过 129 项、跳过 1 项专用库测试后，工具结果夹具仍使用应用维护入口而失败。改为显式开发归属后，`8a51178` 对应的第四条通过 88 项、71 个子测试，跳过 5 项专用库测试。
- `ca833f9` 运行访问协议测试 3 项通过。网页搜索交互、运行时定期复核、工具委托和实际重启仍按本特性各专项工单验证。
