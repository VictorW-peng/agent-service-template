# 01: 工具操作策略与结果规则统一声明

Status: done

Blocked by: None (can start immediately)

## 交付目标

业务团队在工具定义或可信接入配置中声明默认策略和结果规则。两个 Agent 复用同一报警查询工具时，一个沿用默认摘要，另一个可以展示获准明细。只供业务代码调用的工具同样受策略约束。

## 分工与接口

先统一收集、校验和绑定工具元数据，再迁移现有示例、测试工具和接入说明。操作策略、模型可选范围、授权与结果可见性分别判断。向 02 提供本次调用的生效策略、绑定版本、摘要与复核方法，向 04 保留可信服务契约。未接入执行检查的路径不得将需确认的工具降为直接执行。

**规格依据**　[故事 1、21～30](../spec.md#user-stories) · [决策 1、2](../spec.md#implementation-decisions) · [验收清单](../spec.md#验收清单)

**设计依据**　[§3 模块边界](../design.md#3-改动位置与依赖方向) · [§4 声明与应用装配](../design.md#4-业务声明和应用装配) · [§9 应用升级](../design.md#9-迁移部署和回退) · [§16 内部检查](../design.md#16-内部约束与故障注入)

### 实施分工与交接

- 01 由策略实施人负责业务声明、应用装配、运行绑定和验收，绑定实施人维护 MCP 与 Skill 清单解析，测试实施人迁移旧测试，集成人同步模板说明和示例。三方共用 `app.extensions` 的公开声明，部署只引用已注册的别名。模板的 `query` 仅注册只读规则，未引用的工具仍停用。
- 02 从 `attempt.policies.for_local(fn)` 取得本地或直连操作，从 `attempt.policies.validate_remote(binding, name, binding.policies[name])` 取得已绑定的 MCP 操作。操作有 `kind`、`confirmation`、`describe`、`recheck`，写入另有 `identify`、`receipt`。本地按原函数身份，已有版本保留在 `BusinessApp.local_tool_versions`。脚本用 `attempt.bound_scripts[name, script]` 的 `package`、`operation`、`result`，保留快照身份和 `package.release`。
- 02 接入协调器前，`agentscope/policies.py` 的 `ready` 只放行无需业务复核的直接只读操作。协调器覆盖相应渠道后再调整可用性和临时拦截用例。01 已公开 `OperationKey`、`Preview`，执行期的上下文、复核决定与证据类型由后续工单接入。04 使用 `Binding.policies`、`policy_version(name)`、`issuer`、`ttl_seconds` 和应用签发器，继续验证回执工具契约和实际签发，01 不派发 MCP 写入。

## 验收

本单汇总 A01、A03、A04、A05、I02。向 02 交接 A02 的策略组合及 A06 的结果可见性基线，由 02 补验实际确认后的行为。

- [x] **A01、I02 工具来源**　通过模型与业务入口调用获准查询，覆盖本地函数批量只读、HTTP／SDK 直连、静态与 Nacos 绑定、Skill 包默认和脚本特例。核对仅业务直连、远端提示及脚本启用均不能绕过策略。更换绑定或脚本版本后旧选择无法执行新内容。
- [x] **A02 策略组合**　装配读写与直接执行、要求确认的四种组合。写入默认确认，低风险直写须明确声明。应用可追加确认，不能取消强制确认或将写入改为只读。
- [x] **A03 配置故障**　格式错误、冲突、未注册规则引用使启动失败。缺少操作声明、MCP 写入契约或必要签发配置时仅禁用对应工具并记录原因。动态新增或换版也检查，模型与业务入口均不能调用禁用项，其他工具仍可用。
- [x] **A04、I02 应用隔离**　分别从函数、MCP 适配模块和 Skill 结果适配模块加载默认规则。配置只引用已注册规则。交错调用两个 Agent，验证应用定制只影响本应用，隐私字段不进入公开内容、日志或审计。
- [x] **A05、A06 结果兼容**　保留 `BusinessApp.tool_results`、直连 `public_result` 和原有流式行为。核对两侧筛选、复用或隐藏、限长、转换失败隔离、展示状态与历史回放。仅业务调用无需模型规则，获准原值可用，默认隐藏，仅显式摘要公开。

## 验证记录

2026-12-23，Windows 本地 Python 3.13，在 `backend/` 执行 `.\service.ps1 test -q`，路径以 `tests/framework/` 为起点。各批次有重叠，不累加。使用离线模型、模拟 MCP 与实际本地脚本，无真实业务写入。

| 验收项 | 方法与结果 |
| --- | --- |
| A01、A02、A03、A04、I02 | `test_tool_policies.py`、`fast/test_imports.py`、`test_runs.py::RunTests::test_invalid_local_tool_schema_fails_before_serving_requests`、`test_tool_results.py::RuleValidationTests`、`test_skill_scripts.py` 的整包默认投影与未获准调用两例，23 项及 70 个子项通过。四种组合装配正确，缺少摘要、非法直写和错误别名被拒绝。未声明与需确认的直连未执行。两个应用交错返回摘要、明细、摘要，模型与 SSE 无私有字段。脚本选择后从 r1 换到 r2，旧运行只执行 r1。加强 MCP 入口用例后单例复验通过，四个远端工具只有获准查询可见且实际发送一次，未声明、无契约和缺签发的三项业务调用均被拒绝。 |
| A01、A03、I02 | `test_policy_bindings.py`、`test_nacos.py`、`test_catalog.py` 和静态配置、Skill 清单及路径关联用例，104 项及 34 个子项通过。MCP 同版本改策略再恢复，旧选择仍不可用，相邻工具正常。清单校验返回值调整后复验 7 项通过。 |
| A01、A05、A06 基线 | `test_runs.py` 的显式本地工具用例通过。`test_direct.py`、`test_tool_access.py`、`test_agent_service.py` 分时限和非时限两批共 51 项通过。`test_mcp_acceptance.py`、`test_mcp_transport.py`、`test_integrated_results.py`、`test_tool_results.py`、`test_catalog.py`、`test_history_access.py` 共 151 项通过。原有映射、直连筛选、流式路径、业务原值和摘要、限长与转换失败隔离、历史和审计检查通过。 |
| A01、A04、I02 | `test_skill_scripts.py`、`test_local_skills.py`、`test_long_session.py`、`test_integrated_observation_budget.py` 首轮 54 项通过，混合批次 `test_mixed_batch_waits_for_usage_tail_before_any_dispatch[199-web-2]` 首次出现观测不完整，单例复跑通过。包级默认与单脚本覆盖按运行生效，无效脚本不继承较宽的默认规则。 |

本单的 A02、A06 只覆盖装配和结果基线，实际确认与授权顺序、确认后的结果可见性由 02 复验。标准签发器与源端回执交由 04。
