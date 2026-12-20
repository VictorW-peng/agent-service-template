# 03: 关键事实与追问重试

Status: done

Blocked by: 01 模型窗口与自动摘要

## 交付目标

工程师在两次压缩后仍能核对原始数值、单位和证据编号。切换调查对象时只补充当前适用的事实，切回并获准后可以继续。重试早先问题不会看到后来取得的证据。

## 分工与接口

本单实施者在 01 的历史整理入口上接入精确保留声明、来源分组和追问恢复。先复用任务 04 的冻结与规范化逻辑，分别标记模型反馈是否可用、值是否完整。业务通过工具结果规则和输出类型声明要保留的字段，无声明的助手继续自动摘要。

本单负责成功快照的版本外层、历史分组、精确字段、空引用清单及本次权限复核入口。将起点对象与本次授权对象分开交付给 04。04 扩展片段提交、引用与回读，06 复用同一提取规则处理脚本。

**规格依据**　[用户故事 8–16、19](../spec.md#user-stories) · [决策 1](../spec.md#1-沿用任务-04-的运行与数据边界) · [决策 3](../spec.md#3-自动延续任务按需精确保留事实) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.2 声明与提取](../design.md#22-声明与提取) · [2.3 当前授权复核](../design.md#23-当前授权复核) · [4.1 沿成功起点恢复](../design.md#41-沿成功起点恢复) · [6.1 装配与恢复](../design.md#61-装配与恢复) · [6.5 成功与失败](../design.md#65-成功与失败)

## 验收

本单负责 B02、B03、B04 的最终验收记录。向 06 提供 I01 的声明与兼容性检查结果，向 04 提供 B07 的失败尝试用例。

- [x] **声明与原值。** 验证作用域、字段与证据路径、数组逐条选取、空数组、空值和非法声明。适用且完整的来源缺少必保字段时明确失败。未提供业务对象时不采集对象级字段，普通用户要求不需要业务声明。
- [x] **B02 保留边界。** 让两次摘要遗漏量测值，核对负号、单位、同条记录的编号和终稿默认值。工具仅从完成筛选及双重限长的完整模型值提取。截短文本、超限提示、纠错草稿、预查、公开专有和筛选前值不能补成事实，分析推断仍保留原有性质。
- [x] **B03 对象与会话。** 同一会话从 A08 切到 B09、不传对象、再切回 A08，另开会话作对照。核对会话标准、对象级证据和派生摘要，区分类型不同的相似标识。保留获准的普通历史。查询实时读数须重新查询业务源。
- [x] **B04 追问。** 覆盖纯对象、空对象、正文与对象并存。只恢复一份实际交付对象，保留正文和业务工具配对。旧成功快照仍可追问，不能从未知归属的历史推断新权限。
- [x] **B04 重试。** 在取得新证据后重试中间一轮，验证原问题、原对象、原起点、当前授权和当前同名类型定义。排除原轮终稿、后来事实和其他尝试。类型下线返回 409，不创建运行，旧记录保持原样。
- [x] **成功边界。** 在保存候选后使必要回调失败，或在执行中停止。核对已有成功起点和公开历史，确认后续运行拿不到未交付的事实。

## 验证记录

通过创建、追问、重试、运行详情与会话查询对照模型请求。用四类工具、纯对象终稿和会变化的授权源，检查每个来源的选择次数、实际值与来源标记。保留任务四文本、结构化和工具筛选回归。

在 `8629363` 的 `backend/` 运行下列命令。Windows、CPython 3.13.9、锁定依赖，使用临时 SQLite、真实 AgentScope 循环和可控模型及下游替身。设置 `PYTHONDONTWRITEBYTECODE=1`。

```powershell
uv run --locked pytest -q -p no:cacheprovider --tb=short tests/framework/fast tests/framework/test_extensions.py tests/framework/test_agent_service.py tests/framework/test_business_context.py tests/framework/test_context_window.py tests/framework/test_context_retention.py tests/framework/test_integrated_results.py tests/framework/test_structured_results.py tests/framework/test_tool_results.py -n 3 --dist worksteal --show-capture=no
```

退出码 0，181 项测试及 86 个子用例通过，无跳过。3 条警告均为 Nacos 依赖中的 Pydantic 弃用提示。

| 验收 | 通过证据 |
| --- | --- |
| 声明及 I01 本单部分 | `fast/test_keep.py`、`test_extensions.py` 覆盖非法作用域、路径、重复声明、终稿嵌套路径、数组、空值及冻结副本。`test_complete_missing_evidence_fails_only_for_an_applicable_object` 核对无对象时不采集、缺失必保值时失败且不推进起点。`fast/test_imports.py` 扫描框架依赖。 |
| B02 | `test_two_summaries_preserve_observations_and_delivered_inference` 让两次摘要遗漏读数，后续请求仍各出现一次工具量测及含默认单位的交付分析，未带入原值、公开专有值、预查或纠错草稿。双重限长覆盖截短文本及超限 JSON。`test_integrated_results.py` 验证本地、Direct、Nacos MCP、静态 MCP 共用声明，核对各自来源、模型值和一次筛选。 |
| B03 | `test_context_retention.py` 覆盖切换、无对象、切回、新会话、混合字段单独撤权、受限摘要、重新量测和同轮撤权。`test_agent_service.py` 区分布尔、数字与字符串标识。`test_business_context.py` 保留可跨对象查询的普通历史。 |
| B04 追问 | `test_empty_output_is_restored_once`、纯对象量测和 `test_structured_results.py` 的 `FollowUpTests` 核对空对象、默认值、正文与工具配对。`test_legacy_output_follows_base_object_but_cannot_grant_other_history` 从旧版 SDK 起点追问并拒绝损坏或未知封装。 |
| B04 重试 | `test_retry_and_failed_archive_only_inherit_their_successful_base` 在新证据后两次重试中间轮，确认原问题、起点、对象、当前授权及尝试隔离。`RetryTests` 验证同名类型替换、下线 409、运行数量和旧记录。 |
| 成功边界及 B07 本单部分 | 上述归档失败用例核对候选未公开、起点不变、下一轮拿不到失败事实。`test_structured_results.py` 验证回调期间停止和候选清除。 |

未执行真实模型、PostgreSQL、Docker、独立重启脚本、前端或全量离线测试。本单为后端关联验证。片段回读和中断恢复由 04、08 补充，脚本回执与兼容性由 06 补充。
