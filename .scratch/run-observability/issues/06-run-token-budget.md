# 06: 用量预算与交付控制

Status: done

Blocked by: 02 模型用量与资源追溯、03 工具调用审计

## 交付目标

应用负责人可设置单次运行的 Token 上限，业务可单独设限或收紧上限。预算达到时，已完成的合格回答仍可交付。还需继续推理或新增业务操作时安全停止，用户看到简明提示，后续追问和重试仍可使用。

## 分工与接口

06 实施者在推理、压缩和纠错前按 02 的已知用量检查额度。流末帧后判断本批模型操作，派发前再用 03 的共用检查。保留可信终稿校验、必要保存、归档和授权。仅因预算阻断时向 01 的终态事务传入 `budget_exceeded`，由存储按实际结局决定是否写入。

`settings` 只实现一份上限解析规则。`scripts.listener` 在常规启动参数解析时校验预算，重启时须先校验再停旧进程。`--check-bind` 和 `--check-health` 不解析预算。Linux 生产预检和应用启动共用 `_runtime_settings`。同步部署配置、业务钩子和重试说明。用本地工具独立验证，04、05 可并行，07 复验集成路径。

**规格依据**　[故事 6、7、9–15、18、29、31](../spec.md#user-stories) · [决策 1](../spec.md#1-模板自动采集普通用户沿用原有入口) · [决策 2](../spec.md#2-以实际模型请求为单位计量) · [决策 3](../spec.md#3-单次运行的用量预算) · [决策 4](../spec.md#4-独立工具审计与故障处理) · [决策 7](../spec.md#7-保存恢复和删除) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.1 业务与部署接口](../design.md#21-业务与部署接口) · [3.3 状态与一致性](../design.md#33-状态与一致性) · [4 事务、清理与迁移](../design.md#4-事务清理与迁移) · [5.1 一次运行的生命周期](../design.md#51-一次运行的生命周期) · [5.2 模型适配器只在真实请求上计量](../design.md#52-模型适配器只在真实请求上计量) · [5.3 预算阻断与正常交付](../design.md#53-预算阻断与正常交付) · [6.2 授权、派发和回执](../design.md#62-授权派发和回执) · [8 内部约束与实施顺序](../design.md#8-内部约束与实施顺序)

## 验收

本单汇总 B02、B03、B04、I01、I02。向 07 交接预算与终稿证据，供全部工具接入后核对 B05 和 I03。

- [x] **B02、B03、I01 · 上限来源**　覆盖默认关闭、仅应用、仅业务和两者并存，取已设上限中的较小值。非法部署值启动时报错，非法业务值在执行前失败。用户和模型不能提额。无上限时仍统计。启用上限后，仅累计已知的输入和输出，缺报本身不阻断、不扣估算值。
- [x] **B03、I01 · 配置与重启**　检查服务根示例、环境选择、进程覆盖与测试清理。按[服务入口](../../../docs/current/agent-service.md#服务入口与配置)在健康测试实例上分别执行 `.\service.ps1 restart` 和 `bash service.sh restart`。将 `AGENT_RUN_TOKEN_LIMIT` 设为零、非整数或越界值时，命令失败且不回显原值。用各自的 `status` 核对旧 PID、启动记录及健康状态不变。合法值保持监听输出三行，重启生效，无需重打包。在 Linux 用 `bash service.sh check production` 核对预检与生产启动对非法值同判，预检不迁移、不发业务请求。
- [x] **B03、I02 · 运行间隔离**　让明细写入失败、持续阻塞或乱序返回，已知消耗仍参与判断。并发运行互不占用额度，重试使用新运行和新预算，原记录不变。验证配置清理与旧应用兼容性。
- [x] **B04、I03 · 可交付**　上限 10,000，已有 9,800，末次分别增加 200 和 500。完整正文和合法结构化终稿均按实际用量结算，校验与必要保存成功后才完成。归档失败不得误报成功或改写为预算原因。令必要交付回调通过可信业务入口调用本地工具，获准时实际执行一次并留审计。撤权时执行次数为零。
- [x] **B05、I03 · 不可继续**　在仅得到摘要、仅有结构化说明、终稿仍需纠错和同批多个业务工具场景耗尽预算。冒用终稿名的业务工具同样受限。后续模型请求与新业务操作均为零，每次待执行尝试都记为未发出。覆盖能力发现后预算耗尽以及多批摘要中途达标，不能因摘要降级再发主推理。
- [x] **A03、B05、I02 · 失败与追问**　核对 `t_run.internal_reason` 仅在实际预算阻断时为 `budget_exceeded`。同样达标后归档失败、停止抢先提交、超时或撤权均不写该原因。预算失败的详情、历史、实时与补读只有通用错误提示，无错误码与用量。保留已有正文及工具记录，不交付失败对象，追问接最近一次成功运行。

## 验证记录

2026-12-22，配置提交 `83d5611`，实现 `e8cb7c1`。合入集成分支 `b55ed84` 后在 `86ce3a1` 复验。Windows、Python 3.13.9、锁定依赖、隔离 SQLite 及可控模型。从工作树 `backend/` 用主仓 `.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short` 运行关联测试。以下文件相对 `tests/framework/`。

- **上限来源**　`test_run_budget.py` 的配置组合与非法钩子用例覆盖默认、应用、业务、双向收紧及非法类型和范围。用户额外字段返回 422，模型同名参数不能提额。缺报、仅总数、部分字段和独立末帧与 02 的零值及重复快照证据合并核对。未配置时保留统计。
- **配置与重启**　`83d5611` 在 Windows 选择 `fast/test_environment.py`、`test_preflight.py` 和 `test_service.py` 的 `-k "preflight_and_startup_reject or preflight_does_not_listen or restart_preserves_service or listener_uses or listener_preflight or run_token_limit or example_is"`，9 项通过。另带非法进程值核对测试配置清理。覆盖示例、私有文件选择、进程覆盖、端口探测、监听输出和健康实例重启。
  - 双端专项用 `git archive` 从 `83d5611` 分别取独立服务根，Windows Python 3.13.9 与 WSL CentOS 10 Python 3.13.11 使用锁定依赖。分别执行 `.\service.ps1`、`bash service.sh` 的 `start`、`status`、`restart`、`stop`。零、非整数及 9223372036854775808 均在停服前拒绝，诊断未回显原值。每次 `status` 与 PID 记录字节不变，`/verify/agent/health` 保持健康。
  - 合法重启后 Windows PID 从 31476 变为 43804，Linux 从 712 变为 888。两端监听输出均为三行。经 POST 调用回环模型，SQLite 汇总上限从 8 更新为 200，输入 6、输出 2。后台日志每次运行各有一条 JSON 结束事件。
  - Linux 生产副本接入拒绝全部请求的正式访问策略及不可用的测试库地址。合法值 `bash service.sh check production` 通过，三种非法值在 `check`、`run`、`start`、`restart production` 均启动前拒绝。未迁移、未发业务请求。
- **运行间隔离**　模型明细写入抛错、持续阻塞和随后提交旧快照时，并发运行分别因 10 达标而停止、在 9 后取得完整回答。重试绑定新上限 5，原用量与历史不变。旧调用路径没有观测对象，初次复验发现无配置时也尝试绑定上限，改为仅业务显式声明上限才绑定后通过。
- **可交付**　上限 10,000，输入和输出已用 9,800，完整正文和合法终稿末次分别用 200、500。四组均按实际用量结算，经 `after_result` 调用授权本地工具恰一次，审计发起方为业务。撤权时未派发。归档、必要终稿保存失败均未交付对象。
- **不可继续**　能力发现、摘要、无效终稿、只有说明正文及 SDK 迭代结束后缺对象均阻断继续推理。多批摘要只发首批。无效摘要退回时曾被超窗错误掩盖，改为在摘要返回及降级处先检查预算，三种摘要场景复验通过。混合批次中两次同名 `GenerateStructuredOutput` 业务调用均未执行，两个调用号分别记为 `not_sent`，同批发现未补造审计。
- **失败与追问**　逐项核对运行私有原因，归档失败、超时、撤权、停止与存储层停止赢得提交竞争均未写入预算原因。详情、历史、实时流和补读均仅显示通用提示，保留正文与已完成工具。失败对象为空，普通追问沿用最近成功起点。

**集成复验**　`86ce3a1` 运行 `test_run_budget.py` 全部 30 项及下列 15 项，45 项通过。仅见已有的 Nacos SDK Pydantic 弃用警告。

- 配置、接入和存储选择 `fast/test_imports.py::ImportPolicy::test_repository`、`fast/test_environment.py::test_run_token_limit_is_optional_positive_decimal_int64`、`test_preflight.py::test_preflight_and_startup_reject_the_same_run_limit`、`test_api_prefix.py::test_explicit_prefix_serves_run_lifecycle_and_live_events`、`test_agent_service.py::AgentServiceTests::test_queue_persists_stream_and_restorable_state_without_builtin_tools`、`test_store_observation.py::ObservationStoreTests::test_only_committed_budget_failure_has_a_private_reason_even_without_summary`。
- 执行与交付选择 `test_structured_results.py::IncompleteRunTests::test_final_result_save_failure_skips_the_callback_and_delivery`、`test_context_window.py::test_oversized_history_is_summarized_in_order_within_budget`、`test_complete_budget.py::test_bad_summary_can_still_offload_a_new_observation`、`test_skill_scripts.py::test_blocked_read_step_does_not_delay_delivery_or_bypass_script_audit`、`test_tool_access.py::ToolAccessTests::test_hidden_prequery_and_model_share_name_only` 和 `test_model_observation.py::test_required_tools_and_prompt_updates_follow_the_actual_requests`。

**合入 04 和观测写库优化**　`241a3fb` 运行 `test_run_budget.py -k "concurrent_runs or late_usage or failure_keeps_text or completed_answer"`，8 项通过。乱序用例运行次数和用量正确，但另有可选明细缺口。去掉该场景对全部可选写入成功的假设，仍要求旧快照在新快照后写入成功、最终汇总未回退，抛错与挂起时必须标明缺口。以 `-k concurrent_runs` 复验，3 项通过。

**交接 07**　以上预算阻断按本地工具验收。所有工具合入后，复验模型提出脚本或 MCP 的达标批次各自未派发，核对独立审计、公开边界以及两种数据库强退恢复。上述跨路径与双库专项不计入本单通过数。
