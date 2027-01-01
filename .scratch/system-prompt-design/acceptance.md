# 系统提示词四层基础正文：实施验收记录

日期：2026-12-30

## 验收项

- [x] 05 平台执行契约 → 10 助手通用基线（PROFILE → SOUL → AGENTS）→ 30 业务提示词（BUSINESS → WORKFLOW → OUTPUT）→ 90 任务上下文，按优先级 5 / 10 / 30 / 90 组装，段间用 `\n\n` 连接，空的可选段省略。证据：`tests/framework/test_prompt_bundle_runtime.py::test_default_prompt_observation_records_bundle_segments_and_budget`、`tests/framework/test_context_prompts.py::test_four_layer_order_data_isolation_and_knowledge_prompt_sources`。
- [x] 清单必须显式列出资源；只有清单内的文件被读取，不扫描目录。校验拒绝越界路径、符号链接逃逸、未知贡献器、错误优先级、重复键、摘要不符、必需项缺失或为空、业务组缺一份、禁用必需项。证据：`tests/framework/fast/test_prompts.py::test_prompt_bundle_rejects_invalid_candidates`、`::test_prompt_bundle_blocks_symlink_escape`、`::test_prompt_bundle_validates_and_renders_four_layers`。
- [x] 业务三文件作为一组接受校验，任一缺失/为空即整组失败；已有效版本不被失败候选覆盖。证据：`test_prompt_bundle_rejects_invalid_candidates[missing-business]`、`test_prompt_bundle_source_refresh_keeps_last_valid_candidate`、`test_invalid_candidate_change_keeps_last_valid_snapshot`。
- [x] 逐运行绑定不可变快照：同一运行内改文件不改变后续推理，新运行读取新快照。证据：`test_run_snapshot_stays_pinned_while_next_run_reads_refreshed_bundle`。
- [x] 账本观测：`prompt_sources` 的 `contract` / `agent` / `business` / `task_context`，以及 `prompt_bundle` / `prompt_segments` / `prompt_tokens` / `prompt_budget`，并保留动态段键与 `prompt_revision`。证据：`test_default_prompt_observation_records_bundle_segments_and_budget`、`tests/framework/test_model_observation.py::test_required_tools_and_prompt_updates_follow_the_actual_requests`。
- [x] 任务上下文只渲染平台可信变量 `current_date` 与 `timezone`；缺失/未登记变量失败，可关闭。证据：`tests/framework/fast/test_prompts.py::test_prompt_bundle_validates_and_renders_four_layers`、`::test_trusted_task_context_variables_cross_midnight_in_configured_timezone`、`::test_prompt_bundle_budget_limit_and_task_context_switch`。
- [x] 预算：`o200k_base` 估算；`budget.limit_tokens` 超限抛 `PromptBudgetExceeded` 拒绝候选；预警只标记 `warn_exceeded`。证据：`test_prompt_bundle_budget_limit_and_task_context_switch`、`test_default_prompt_observation_records_bundle_segments_and_budget`。
- [x] 旧六段静态正文移除（`system/common.md`、`system/agent.md`、`build_base_sections`、`BusinessPrompts.instructions`）；动态段顺序、业务数据临时消息、`Run.update_prompt` 语义不变。证据：`tests/framework/test_context_prompts.py` 全部、`tests/framework/test_extensions.py`、`tests/framework/test_business_context.py` 等受影响用例。
- [x] 旧 `AgentData.system_prompt`（未声明 `BusinessPrompts`）兼容路径仍渲染四层结构（30 业务段来自该文本，`legacy` 快照）。证据：`tests/framework/fast/test_prompts.py::test_compile_prompts_validates_manifest_business_and_framework_assets`、`tests/framework/test_runs.py::RunTests::test_business_prompt_and_explicit_local_tool`。

## 验证命令与结果

- `cd backend && .venv/bin/python -m pytest tests/framework/test_context_prompts.py tests/framework/test_prompt_bundle_runtime.py tests/framework/fast/test_prompts.py tests/framework/test_model_observation.py tests/framework/test_public_outline.py tests/framework/test_extensions.py tests/framework/test_context_window.py tests/framework/test_complete_budget.py tests/framework/test_context_provenance.py tests/framework/test_context_readback.py -q` → 162 passed，1 failed（基线同样失败的 `test_delivered_answer_after_reading_can_move_without_the_skill_copy`）。
- `cd backend && .venv/bin/python -m pytest tests -q` → 1802 passed，68 failed，46 skipped，7 errors，523 subtests passed。失败与改前 HEAD 基线相同：全部位于 `test_skill_scripts` / `test_local_skills` / `test_service` / `test_integrated_observation_budget` / `test_capability_discovery` / `test_tool_policies` / `test_mcp_service_loopback` / `test_sqlite_storage` / `test_shutdown` / `test_operation_retries` / `test_long_session` / `test_complete_budget`，改前基线 `pytest tests/framework -q` 为 77 failed / 1630 passed / 46 skipped / 7 errors / 523 subtests passed。对比中发现的 12 个窗口标定回归已修复并用窗口小额固件在对应模块重新标定，无新增失败。
- 窗口测试的标定辅助：`tests/support/prompts.py` 的 `install_small_prompt_bundle` / `calibrate_small_prompt`（只为窗口算术测试还原旧 167-token 基础正文和旧窗口），仅用于 6 个窗口算术测试模块；真实提示词内容、顺序与来源断言仍用正式四层正文。

## 知识边界

- 本清单的 2400 / 3200 为演示阈值；正式阈值按目标模型窗口与典型任务实测另定。
- 未新增在线编辑器、审批 UI、管理 API 或 Nacos 客户端；编辑/审核/发布仍为治理约定。
- 执行端的权限、确认、审批、审计与回执校验未改变；提示词不授予权限。
