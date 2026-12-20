# 04: 卸载与受控回读

Status: done

Blocked by: 03 关键事实与追问重试

## 交付目标

用户能在长调查中继续提问，通过引用只取回一条已卸载的记录。模型获得完整的请求片段与历史来源，不能从旧引用绕过当前权限，也不会为回读再执行原工具。

## 分工与接口

本单实施者连接 01 的容量整理和 03 的已授权分组，负责卸载适配、片段表与迁移、成功事务、按范围读取和删除清理。先接通旧快照兼容与成功提交，再让真实请求生成可回读引用。已移出内容按实际可见范围保存。

本单交付按受信实例和调用身份隔离内部工具的机制。05 沿用它处理 Skill 阅读，06 复用调用身份校验。向 08 提供授权、失败尝试、停止竞争和分支恢复样本。

**规格依据**　[用户故事 4、6、7、13–19](../spec.md#user-stories) · [决策 1](../spec.md#1-沿用任务-04-的运行与数据边界) · [决策 2](../spec.md#2-模型窗口与压缩) · [决策 3](../spec.md#3-自动延续任务按需精确保留事实) · [决策 4](../spec.md#4-卸载与受控回读) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.3 当前授权复核](../design.md#23-当前授权复核) · [4.2 分段存储及读写协议](../design.md#42-分段存储及读写协议) · [4.3 迁移与回退](../design.md#43-迁移与回退) · [6.4 受控回读](../design.md#64-受控回读) · [6.5 成功与失败](../design.md#65-成功与失败) · [7.1 受信工具和可见性](../design.md#71-受信工具和可见性)

## 验收

本单负责 A05、B05、B06、B07、I04 的最终验收记录。I03 的内部回读隔离先在本单验证，06 再联验阅读和脚本。B07 的 PostgreSQL 重启复验归 08。

- [x] **A05 影响容量的边界。** 累积多份合规结果，先精简、压缩和卸载，再补回必要事实与引用并复核整份输入。能放下时继续，即使仍达到阈值也不死循环。确实放不下才明确失败，不发已知超限请求，不悄悄删问题或必保值，不推进起点。
- [x] **B05 范围读取。** 分别在本次和后续运行按引用取一条记录或一页文本，核对来源、取得时间、范围及部分标记。片段重新计入容量，未请求项不随同返回，过大单项不拆成残缺 JSON。原工具调用次数不变。
- [x] **B06 访问边界。** 逐次复核应用、可见会话、原起点清单或本次候选、对象与当前来源权限。覆盖同轮撤权、缺少复核能力、伪造引用、路径、缺段、跨会话、对象错配、旧问题分叉、逻辑删除和失效引用。不可用与空结果可区分，不泄露原文。
- [x] **B07 原子提交。** 成功才一起发布起点、快照和新片段。形成新事实或片段后模拟必要归档失败、停止和进程中断。确认未交付终稿不可查、旧起点可追问、失败尝试的引用不可用，恢复过程不重放外部调用。
- [x] **I04 存储一致性。** 验证应用迁移、权限、旧快照、SQLite 旧文件保护和新格式恢复。覆盖重复提交、停止竞争、回滚、删除中断及续清。片段按范围查找，不把正文复制进每份后续快照，不改 SDK 或业务表。
- [x] **内部读取隔离。** 检查公开工具列表、实时事件、事件补读和历史没有内部调用或额外明细。原始值、未发送尾部、仅公开的字段和回读副本均不能再生成可用引用。

## 验证记录

经 HTTP 与 SSE 捕获端点请求、回读范围、调用次数和终态。另以存储专项核对迁移和事务失败。写明 SQLite 低版本文件保留及备份要求，PostgreSQL 迁移仅用获准的专用库，记录未执行项。

在 `23a1dac` 的 `backend/` 运行以下命令，使用 Windows、CPython 3.13.9 和锁定依赖。离线测试用真实 AgentScope 循环、可控模型端点和临时 SQLite 文件。迁移和权限用 SQLite 升级、PostgreSQL DDL 编译及授权替身验证。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTEST_ADDOPTS='-p no:cacheprovider'
uv run --locked pytest -q tests/framework/test_context_retention.py tests/framework/test_context_window.py tests/framework/fast/test_imports.py tests/framework/test_structured_results.py tests/framework/test_business_context.py tests/framework/test_context_readback.py tests/framework/test_agent_service.py tests/framework/test_tool_results.py tests/framework/test_runs.py tests/framework/test_store.py tests/framework/test_store_purge.py tests/framework/test_committed_stream.py tests/framework/fast/test_runtime.py tests/framework/test_run_context_migration.py tests/framework/test_sqlite_storage.py tests/framework/test_store_migrations.py tests/framework/test_storage_startup.py tests/framework/test_integrated_results.py -n 3 --dist worksteal --tb=short --show-capture=no
```

退出码 0，273 项测试和 116 个子用例通过，耗时 85.30 秒。`test_storage_startup.py:177` 的 PostgreSQL 子用例要求真实专用库，跳过 1 项。3 条警告均来自 Nacos 依赖的 Pydantic 弃用提示。

| 验收 | 通过证据 |
| --- | --- |
| A05 | `test_context_readback.py` 的 `test_combined_results_keep_question_and_exact_values_and_fail_only_if_required_input_exceeds_window` 同批返回两份合规结果，捕获摘要与业务请求，验证原问题和每份精确字段各一次。必保值合计超限时未再发送业务请求，成功起点未推进。`test_trigger_does_not_replace_a_small_result_with_a_larger_directory` 验证达到阈值仍可直接继续。 |
| B05 | `test_read_one_whole_record_now_and_on_followup_without_public_calls` 仅取第二条，核对来源、历史时间、实际范围和部分标记，跨轮原查询只执行一次。`test_legacy_text_crosses_segments_and_unseen_tail_is_not_saved` 跨 4,096 个码点读取。`test_window_shrinks_pages_and_never_splits_a_large_json_row` 验证缩页和过大单项反馈。 |
| B06 | 同模块的授权、发送前撤权、空集合及缺段、摘要文本和重试分支用例覆盖缺少复核、同轮失效、伪造引用、路径、对象错配、跨会话、旧问题分叉、非整数及越界范围。合法空数组与不可用可区分。`test_store.py` 的 `test_fragment_ranges_are_limited_to_the_active_success_branch` 核对应用、会话、起点、停止和逻辑删除。 |
| B07 | `test_restart_does_not_publish_interrupted_failed_or_stopped_fragments` 用 SQLite 子进程在必要归档回调内强制退出，再模拟归档失败和停止。核对三次未交付终稿均不可查、旧起点可追问、引用均失效、重启不重放。存储用例验证重复段写入失败整体回滚、重复终态不重复插入、停止先提交时不发布。 |
| I04 | `test_run_context_migration.py`、`test_store_migrations.py`、`test_sqlite_storage.py`、`test_storage_startup.py`、`test_agent_service.py` 验证应用修订 `0005_context_fragments`、运行权限、格式和旧裸状态。只新增应用私有表，指定段范围读取，快照不复制已卸载正文。`test_store_purge.py` 模拟中断，重启后分批清除 1,500 个片段及运行与事件，保留其他会话。 |
| I03 本单部分 | 同轮与跨轮 HTTP、实时 SSE、补读、会话详情及公开能力列表均无内部调用或模型专有明细。回读副本不进入成功快照。核对同名冲突、篡改参数、被中间件移除的工具、强制结构化输出阶段越权调用。筛选前值、公开专有字段和未发送尾部不进入回读。 |

SQLite 新建文件格式号为 3。旧文件保持原样，须停服、备份整个 `.storage` 目录并移开后重新初始化。PostgreSQL 实库迁移及重启复验归 08，本单未连接真实服务。未运行独立重启脚本、真实模型、容器、前端及全量离线测试。本单限后端关联验证，Skill 阅读与脚本的隔离联验归 05、06。
