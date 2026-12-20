# 05: 历史追问与双库恢复

Status: done

Blocked by: 03 运行撤权与网页换人、04 业务取数与工具委托

## 交付目标

用户仅失去某台设备的查询权限后，仍可回看和解释以前交付的回答，也能继续调查其他获准设备。受保护的模型可见结果及其摘要再次使用前须核验当前权限。服务升级、强制退出和重启后，同一归属、成功起点和结果可见范围继续生效。

## 分工与接口

05 实施者负责历史恢复和组合版本的联验。采用 02 确认的成功起点和存储结构，使用 04 登记的来源和范围，在 03 的有效性检查下随成功状态原子提交授权清单。沿用 MVP 任务 04 的结构化终稿和工具结果筛选。用户查询已交付记录与模型恢复对话上下文分别处理。

对 MVP 任务 06 的卸载、摘要与受控回读按设计 6.3 交接。任务 05 独立验证现有追问、压缩、重试和恢复。若任务 06 已接入，在组合版本复验 D03、D04、E03，核对当前用户、会话、分支、来源、对象和引用范围。尚未接入时单列待集成项，由后合入方补验，不将未接入的能力计作通过，也不要求先实现任务 06。

**规格依据**　[故事 1、2、8、12、13、15、16、19–31、34、35](../spec.md#user-stories) · [决策 4](../spec.md#4-区分历史交付与再次使用数据) · [决策 5](../spec.md#5-长运行流式订阅与检查异常) · [决策 6](../spec.md#6-记录脱敏与可见范围) · [决策 7](../spec.md#7-开发模式升级与测试隔离) · [验收清单](../spec.md#验收清单)

**设计依据**　[4.4 升级与回退](../design.md#44-两种存储的升级并行开发与回退) · [6 交付与恢复](../design.md#6-已交付历史与模型上下文) · [7.2 终态竞争](../design.md#72-终止持久化与竞争) · [8.3 委托与可见性](../design.md#83-委托和结果可见性) · [9 验收矩阵](../design.md#92-故事决定与验收对应)

## 验收

本单汇总规格 A01、B04、D01、D02、D03、E03、E04、F03、F04、F05 及设计 I04、I07 的验证记录。跨工单检查按下列范围留证。

- [x] **D01 · 历史交付**　同一会话调查两个设备后撤销其中一个的权限。本人仍能从会话和运行详情看到当时的正文、结构化终稿及公开工具结果。改变输出类型或筛选规则后旧记录保持原样，补读仅返回已公开事件，终稿不随 SSE 重发。
- [x] **D02、D04 · 解释与重新取数**　解释旧结论无须重新查询。追问当前事实时不能用旧值冒充新读数。原设备无权取数，另一设备仍可合法查询。切换对象后主动重试，复验原问题、原对象、原类型和原执行前起点。
- [x] **D03 · 私有状态复核**　先证明有权时可复用模型可见结果，再撤销部分来源权限。检查普通推理、压缩与重启后的真实模型请求，确认失权的原值及摘要、仅供展示的工具明细、未授权引用和失败分支均未进入模型。
- [x] **I04 · 成功状态与恢复**　清单和快照只能随成功终态一并发布。部分来源明确失权或清单缺失、损坏时，丢弃混合私有状态，仅从合法成功分支的原问题、已交付正文和终稿重建。无法确认起点归属或核验发生异常时停止执行。
- [x] **A01 · 跨入口委托**　同一后端先从网页提交、再由同一用户的业务 API 接续，并反向验证。核对会话归属、运行钩子和下游委托指向同一员工。
- [x] **B04 · 双用户并发**　交错两位用户的提问、工具请求和追问，对照下游身份、模型请求、两条流和工作空间。复验同一用户在不同应用间隔离。
- [x] **E03 · 在途调用**　下游已接受请求后暂停，待后端检测到撤权再返回标记结果。后续推理、预览、已保存事件、历史和终稿均无迟到值。外部请求只有一次，恢复权限不会重做。
- [x] **E04、E05 · 组合故障**　分别在受理前、运行中、历史复核和远程调用期间注入超时或异常。包括 Nacos 保留应用绑定时的用户核验故障。确认无新受理或相关运行和订阅及时结束，不借用上次许可。主动追问从上次成功运行开始。
- [x] **F03 · SQLite**　在同一工作区保存两人的会话，覆盖在途调用、正文预览、已暂存终稿和成功提交后的强制退出。重启复验本人查询、跨用户补读拒绝及追问。未完成运行中断，不自动重放。旧格式文件保持原样。
- [x] **F04 · PostgreSQL**　在已获准的专用测试库验证旧共享记录升级隔离与新记录归属，独立复验 F03 的访问、成功和中断窗口。核对实际迁移头、存储切换无自动搬迁及升级回退说明。无获准专用库时本项保留未勾选。
- [x] **F05 · 全程脱敏**　给凭据、受限原值、仅模型可见结果、仅展示明细和异常分别加测试标记。成功、拒绝、故障时核查日志、错误、两种 SSE、补读、详情与历史，确认各侧可见范围正确。核对交付包仍不带测试身份与模拟规则。
- [x] **I07 · 结果合并**　检查已保存的公开事件、成功状态和授权清单均无原始凭据或已筛掉的原值。隐藏、转换失败和失效运行的缺失结果不得用另一侧内容或 SDK 迟到块补齐。

## 验证记录

2026-12-20，Windows，使用主工作树 `backend/.venv` 和锁定依赖。实施分支 `codex/ia05` 的 `3c7fdc7` 已合入 `codex/identity-and-access` 的 `c5bad88`。在本工作树 `backend/` 设置 `UV_PROJECT_ENVIRONMENT` 指向上述绝对路径、`PYTHONDONTWRITEBYTECODE=1`，未设置专用 PostgreSQL 测试库变量。HTTP 通过测试应用的真实 ASGI 接口，AgentScope 真实排队、调度、生成请求和持久化。登录、模型、Nacos、业务 HTTP 和权限依赖均为可控测试端点。

```powershell
uv run --locked --no-sync python -m pytest -p no:cacheprovider -q --disable-warnings -n 3 --dist worksteal tests/framework/fast/test_run_access.py tests/framework/fast/test_runtime.py tests/framework/fast/test_imports.py tests/framework/test_history_access.py tests/framework/test_tool_access.py tests/framework/test_session_access.py tests/framework/test_store.py tests/framework/test_live_stream.py tests/framework/test_committed_stream.py tests/framework/test_tool_results.py tests/framework/test_integrated_results.py tests/framework/test_structured_results.py tests/framework/test_sqlite_storage.py tests/framework/test_mcp_acceptance.py tests/framework/test_revocation.py tests/framework/test_timeouts.py --tb=short
```

组合版本通过 254 项和 170 个子用例，未跳过，3 条警告。TDD 依次复现成功分支信息缺失、清单未落库、未复核历史、压缩撤权后额外发起推理、工具下线后仍复用及核验中移除绑定的场景。修复后按以下入口核对。

| 验收项 | 方法与结果 |
| --- | --- |
| D01、D02、D04 | `test_history_access.py` 的双设备测试在 A08 与 B09 间切换，再撤销 A08、重启、更换筛选并下线输出类型。详情和会话保留原正文、终稿和工具结果，补读与旧事件相同且不含终稿。解释不触发查询。重新查询 A08 被拒，实际执行 0 次，模型不能看到旧聚合值，提示词要求重新取数。B09 继续执行 1 次。恢复原类型后拒绝未授权重试，重新授权后验证原问题、原类型、原起点和工具目标。结合 `test_session_access.py` 核对原对象与身份。 |
| D03、I04 | `test_history_access.py`、`test_store.py` 和 `fast/test_run_access.py` 先确认可复用工具值及摘要，部分撤权并重启后核对实际压缩和普通推理请求均无旧原值或摘要，结构化结果只出现一次。缺失清单、未知版本、越界运行号、非法来源与多余字段均只用成功链重建。重试排除其他分支。跨会话起点直接报存储错误。成功快照、清单与成功起点同事务发布，失效或故障均未发布。 |
| A01、B04 | `test_session_access.py` 在同一服务让两人交错使用网页登录 Cookie 和代表用户的 API 凭据，两个方向各验证一次。原问题和追问中各自的钩子、工具身份、委托、模型请求、事件与工作空间一致，跨应用访问被拒。浏览器实际交互沿用 [03](03-revocation-and-viewer-changes.md) 的 Chromium 联调记录，本次组合组只跑后端。 |
| E03、E04、E05 | `test_history_access.py` 待下游接受 HTTP 请求后再打开两种 SSE，触发撤权并在收到取消信号后返回迟到值。外部调用共 1 次，后续推理 0 次，两条流均收到权限关闭帧，补读、快照和恢复后的主动追问均无迟到值。压缩失权后也没有第三次模型请求。Nacos 断连保留绑定时复核超时以 `access_unavailable` 结束，复核中撤回应用绑定则以 `access_revoked` 结束。结合 [01](01-identity-and-admission.md)、[03](03-revocation-and-viewer-changes.md)、[04](04-data-access-and-tool-delegation.md) 覆盖受理前、执行中与远程调用故障。 |
| F05、I07 | 核对数据库公开事件、成功快照与清单，未出现凭据或受限原值。展示明细未进模型状态，模型专用标记未进公开事件。两种 SSE、补读、日志、错误、详情和历史均未出现未授权标记。结合 `test_tool_results.py`、`test_structured_results.py`、`test_integrated_results.py` 和流测试验证隐藏、转换失败和迟到块不会补齐。沿用 [01](01-identity-and-admission.md) 的交付检查，复查 `.dockerignore` 和 `Dockerfile` 只复制应用运行文件，不包含测试适配器。 |

**F03 SQLite**　在 `6cefdb6` 执行 `uv run --locked --no-sync python tests/check_restart.py`，accepted、partial、preview、sdk-saved、committed、delivered、candidate、filtered 八个强制退出窗口全部通过。每个窗口重启两次，复验双用户访问和跨用户补读拒绝、成功与中断、无自动重放及主动追问。补充在用来源复核并整合 04 后，`3c7fdc7` 再运行同一命令加 `--window delivered`，确认撤权后保留终稿而不复用模型专用值。`test_sqlite_storage.py` 旧文件保护通过。

**F04 PostgreSQL 补验通过**　2026-12-20，集成版本 `3e1dc9c`，Windows 上使用后端锁定环境，PostgreSQL 15.17。按用户授权，从根目录 `.env` 将 `POSTGRESQL_DATABASE_URL` 映射到专项进程的 `STORE_TEST_POSTGRESQL_URL`，设置 `PYTHONPATH=tests`。目标库的原模板 schema 已在任务 06 的 `0005_context_fragments`，不能直接运行本分支的迁移。在临时副本中仅替换模板与 SDK 的数据库 schema 名及对应测试映射，在同一数据库创建两个独立 schema。未改原库的版本表或迁移历史。

- 使用 Alembic `command.upgrade` 到 `0004_run_results`，插入旧会话，再经模板 `upgrade` 和 `verify` 确认唯一头 `0005_session_access`。旧记录仍在，两列归属均为空。两名正式用户分别验证列表不可见，详情、流起点和续问均返回 Missing。
- 在临时副本的 `backend/` 执行 `python -m unittest -v framework.test_store_postgres framework.test_business_database framework.test_storage_startup`。首轮 SQLite 测试辅助代码未同步隔离名称，修正副本映射后 19 项全部通过，覆盖归属约束、索引、并发、事务恢复、业务迁移和切换存储无自动搬迁。
- 执行 `python tests/check_restart.py`，日志逐次确认使用 PostgreSQL。accepted、partial、preview、sdk-saved、committed、delivered、candidate、filtered 全部通过，各重启两次。验证同 F03，覆盖双方记录、跨用户拒绝、成功起点、未完成运行中断及不重放。测试结束仅剩一条无归属样本，已清理两个临时 schema 和本地副本。原 schema 仍为 `0005_context_fragments`，会话数前后均为 18。升级和回退步骤见[首次部署准备](../../../docs/first-deployment.md#登录与历史升级)。

**交接**　正式镜像 Compose、真实企业服务和外部模型未运行。完整离线与 Docker 小型镜像专项见[集成验证记录](../spec.md#集成验证记录)。MVP 任务 06 的卸载、片段索引及按引用回读尚未接入。此次只覆盖当前已实现的模型历史、压缩、重试与恢复，任务 06 后合入方仍需按设计 §6.3 复验 D03、D04、E03。
