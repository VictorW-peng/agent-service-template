# 评审记录

## 评审摘要

- 当前轮次　3 / 3，未使用追加轮次
- 本次操作　2026-12-19 增量复审，核对 Windows MCP 空闲连接修复及回归结果
- 评审结论　**正式评审通过**，适用于 [PR #14](https://github.com/VictorW-peng/agent-service-template/pull/14) 的 `92d6796`
- 未解决阻塞项　0 项，待复验 0 项。R01、R02、R03 均已通过
- 非阻塞建议　R04 已采纳，接入指南已补充长结果截断说明
- 必要验收　11 / 11 通过。复用前两轮验收记录，补验 Windows 空闲连接回收和平台配置
- 合入核对　`main` 的 `b502d16` 与送审版本文件树一致。合入后 43 项回归全部通过，见[合入与关闭](spec.md#合入与关闭)

## 问题记录

下表保留首轮版本 `c4d0711` 的触发条件、影响与代码行号，状态按最新复验结果更新。

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | [工单 01 验收 04](issues/01-static-mcp.md#验收)、[设计流程 2](design.md#2-静态发现和发送前复核)。静态工具选中后，端点将其输入定义的 `properties` 从对象改成数组。[契约比较](../../backend/app/framework/tools/mcp_transport.py#L194)在[遍历属性](../../backend/app/framework/tools/mcp_transport.py#L25)时抛出 `AttributeError`，进入[整个服务下线分支](../../backend/app/framework/tools/runtime.py#L132)。 | 该工具确实没有执行，但同一服务中定义正常的工具也被移除，后续调用要等服务重新发现。 | 同一静态服务提供 `status`、`alarms`。完成发现后，仅在发送前把前者改成 `{"type":"object","properties":[]}`。模型与业务入口均应拦截前者，后者在同一运行内仍能执行一次。恢复原定义可重新核验，新定义须重启才可接受。 |
| R02 | P1 | 已通过 | [工单 02 验收 09](issues/02-http-sdk.md#验收)、[设计流程 3、5](design.md#关键流程)。单次时限已到，异步 SDK 在取消清理时改抛普通异常。[直连执行](../../backend/app/framework/agentscope/direct.py#L99)只在正常返回后检查 `limit.expired()`，异常分支把状态覆盖为 `failed`。 | 业务和模型都收到普通失败，日志也写成已确认失败。没有回执的操作可能仍在下游执行，调用方据此重试有重复执行风险。 | 设置 0.05 秒时限，SDK 等待后捕获 `CancelledError` 并改抛 `RuntimeError`。业务应收到 `timeout`，模型应提示超时且结果未知，结束记录应为 `unknown`，无重放或迟到输出。对照时限前的明确错误仍为 `failed`，外部停止仍按停止处理。 |
| R03 | P1 | 已通过 | [工单 01](issues/01-static-mcp.md#验收)和[工单 02](issues/02-http-sdk.md#验收)验收 11、[设计流程 5](design.md#5-错误调用记录和结果)。[模型事件](../../backend/app/framework/agentscope/events.py#L120)在工具开始生成时就[登记调用](../../backend/app/framework/tools/runtime.py#L44)。运行在调度前停止时，没有执行回调或结果结束事件，[运行退出](../../backend/app/framework/agentscope/service.py#L169)也未收尾这些记录。 | 实测一次运行有 3 条开始、1 条结束。尚未执行的 MCP 和直连调用永久缺少终态，无法用调用标识核对是否发出。 | 同一模型回复依次请求两个静态 MCP 工具和一个直连函数。第一个已发出并等待回执时停止运行。按 `invocation_id` 核对每条开始恰有一条结束。第一项为 `unknown`，其余两项下游零执行且记录反映未发出，补读不补发。另覆盖工具参数尚在流式生成时停止。 |

### 非阻塞建议

**R04 · P2 · 已采纳**　[直连函数](../../backend/app/framework/agentscope/direct.py#L137)用同一份公开副本生成文本和结构化结果。将 AgentScope 的 `tool_result_limit` 调低到 48 后，较长公开字典的尾部在下一次模型请求中被 SDK 截断，运行详情和回放仍保留完整公开字典。两边均经过同一次筛选，未见私有字段泄露。已在[接入指南](../../docs/business-agent.md#接入工具)提醒业务团队将关键字段放在精简的公开结果中，沿用 SDK 的上下文限制。

## 第 1 轮修复交接 · 2026-12-18

**修复版本**　R01–R04 共用 `codex/direct-tools` 上 `c4d0711` 之后的本地工作区修订，尚未提交。可用 `git diff c4d0711 -- backend docs/business-agent.md` 查看本轮全部实现、测试与指南变更。保留首轮评审结论，以下为实施方验证。

| 编号 | 处理与验证结果 |
|---|---|
| R01 · 待复验 | 契约规范化只遍历类型匹配的映射和数组。异常结构保留原值供比较，按单工具契约变化处理。`test_malformed_contract_isolated_at_dispatch` 覆盖模型与业务路径，畸形 `status` 零执行，同一运行的 `alarms` 各执行一次。`test_static_drift`、`test_static_contract` 验证原定义恢复与重启后接受新定义。 |
| R02 · 待复验 | 直连异常路径优先识别外部停止和已到期的单次时限。`test_cleanup_error_preserves_timeout_for_both_callers` 中 SDK 在 0.05 秒后捕获取消并抛错，模型收到超时和结果未知提示，业务收到 `timeout`，两次均记 `unknown`。即时异常仍记 `failed`，回放无重放。`test_cleanup_error_on_external_stop_remains_stopped` 验证外部停止仍为 `stopped`。 |
| R03 · 待复验 | 运行退出时收尾仍在登记中的模型调用，沿用终态去重。`test_stop_closes_pending_model_audits` 验证 3 个不同标识各有一条开始和结束，首个 MCP 已发送记 `unknown`，其余 MCP 与直连未发出记 `not_sent`，补读后仍仅一次下游调用。`test_stop_during_tool_arguments_closes_audit` 验证流式参数中止时零执行且有唯一结束记录。 |
| R04 · 已采纳 | [接入指南](../../docs/business-agent.md#接入工具) 提醒精简公开结果并前置关键字段，说明 `tool_result_limit` 对模型上下文的影响。未改 SDK 限制或存储行为。 |

**验证命令**　在 `backend/` 关闭 dotenv 和外部服务配置，使用锁定环境。

- `uv run --locked python -m unittest discover -s tests` 共 279 项，273 项通过，6 项因未配置专用 PostgreSQL 测试库跳过，0 失败、0 报错。此前的 SQLite 慢读问题本轮未复现。
- 合并重复的测试配置并加强调用标识断言后，运行 `uv run --locked python -m unittest discover -s tests -k malformed_contract -k stop_closes_pending -k stop_during_tool -k cleanup_error -k static_drift -k static_preflight`，7 项全部通过。
- 在仓库根目录运行 `git diff --check c4d0711 -- backend docs/business-agent.md`，通过。未连接外部服务，未执行前端与部署验收。

## 评审历史

### 第 1 轮 · 首次评审

**比较基准与交付版本**　2026-12-18，目标 `main` 与共同祖先均为 `a16acd5`。检查 `git diff main...HEAD` 的 25 个文件，包含静态接入 `e02229f`、直连 `345815b`、集成和修复至 `c4d0711`。核对 `git status --short --untracked-files=all`、`git diff HEAD` 及相关未跟踪文件。工作区补充依据包括本特性的规格、设计、两张工单、术语表相关条目、ADR 0002 修订及 ADR 0010、0011。无未提交实现。排除模型参数与提示词特性及其独立工作树。

**检查范围与证据**　对照[规格及实施证据](spec.md#离线验证记录)、[设计行为覆盖](design.md#行为覆盖)、ADR 0002、0003、0004、0005、0010、0011 和两张工单。沿启动、目录发现、发送前复核、业务及模型调用，追踪到工具消息、审计、运行详情和事件补读。复用了现有传输、客户端、运行和存储机制，未改默认业务包、前端、数据库表或依赖清单。

| 规格验收 | 本轮结论 | 核对依据 |
|---|---|---|
| 01 无 Nacos 接入、02 配置与凭据、03 两层授权 | 通过 | `test_static_access`、`test_static_config`、传输测试及实施方同版本示例记录。核对固定地址、配置错误零连接、名单与实际执行次数。 |
| 04 契约与恢复 | 失败 · R01 | 既有漂移与恢复用例通过。补测有效定义变更时仅停用 `status`，无效结构则连带停用 `alarms`。两条入口均复现。 |
| 05 来源并存、06 Nacos 兼容 | 通过 | `test_static_conflict`、目录、Nacos 及 MCP 验收测试。核对断连、冲突、旧任务、热更新、精确版本与撤权。 |
| 07 两种发起方、08 HTTP 与 SDK 示例 | 通过 | `test_direct` 及实施方同版本示例记录。核对注册、原始参数、首参绑定、目标与凭据隔离、同步与异步调用和客户端释放。 |
| 09 调用失败与超时 | 失败 · R02 | MCP 超时和普通直连超时回归通过。对照正常超时、取消后改抛异常、即时下游失败，实际审计依次为 `unknown`、`failed`、`failed`。第二项无明确回执。 |
| 10 结果可见性 | 通过 | 业务摘要和模型筛选用例通过。核对后续消息、实时事件、详情、历史与补读，无私有标记。长结果受到 SDK 上下文限制，见 R04。 |
| 11 调用记录 | 失败 · R03 | 正常调用和执行中停止的记录通过。混合调用停止时仅第一个工具实际发出，另两个已登记标识均没有结束记录。单独在模型流结束前停止也复现。 |

**本轮验证**　在 `backend/` 复用 Python 3.13.9、AgentScope 2.0.12、httpx 0.29.0 和 MCP 2.3.0。关闭 dotenv 和外部服务配置，执行 `uv run --locked python -m unittest discover -s tests`，274 项中 268 项通过，6 项因未启用专用 PostgreSQL 测试库跳过。实施记录中主分支也出现过的 SQLite 慢读测试错误本次未复现。按已确认的后端离线范围，无需真实模型、Nacos、厂商服务、前端或部署验收。`git diff --check main...HEAD` 通过。

补充检查在 `backend/` 设置 `PYTHONPATH=tests`，以 `.venv\Scripts\python.exe -B -` 从标准输入运行，复用 `AcceptanceTests`、`with_model`、可控 SDK 和隔离 SQLite，经现有运行、停止、查询和回放入口核对。上述复现条件与对照结果供实施方补入自动化回归。

**结论与依据**　实施记录的 11 个勾选项中，04、09、11 被补充验证反例推翻。R01、R02、R03 未解决，本轮评审未通过。保留原规格与工单记录，修复后按本轮版本做增量复审。

### 第 2 轮 · 增量复审 · 2026-12-18

**比较基准与交付版本**　目标 `main` 与共同祖先仍为 `a16acd5`。`git diff c4d0711 HEAD` 为空。依据 `git status --short --untracked-files=all`、`git diff HEAD` 及实施方交接，复审 `git diff c4d0711 -- backend docs/business-agent.md` 中的 6 个实现文件、2 个测试文件和接入指南。相关差异在验证前后一致。规格、设计、工单及 ADR 的验收约定沿用首轮，其他特性的改动不在范围内。

| 编号 | 复验结果 | 验证依据 |
|---|---|---|
| R01 · 验收 04 | 已通过 | [发送前异常定义回归](../../backend/tests/framework/test_mcp_acceptance.py#L121)覆盖模型和业务入口。异常的 `status` 零执行，同一运行中的 `alarms` 各执行一次。原定义恢复与重启换定义用例通过。另对 6 种错误字段结构验证契约比较，均判为不匹配，原定义保持不变。 |
| R02 · 验收 09 | 已通过 | [超时和停止回归](../../backend/tests/framework/test_direct.py#L333)验证 SDK 在取消清理时改抛异常，业务收到 `timeout`，模型收到超时及结果未知提示，审计均为 `unknown`。即时错误仍为 `failed`，外部停止仍为 `stopped`。无异常原文、迟到结果或自动重放。 |
| R03 · 验收 11 | 已通过 | [混合调用与流式参数中止回归](../../backend/tests/framework/test_mcp_acceptance.py#L140)中，3 个不同调用标识各有一条开始和结束记录。首个 MCP 已发送记 `unknown`，未调度的 MCP 和直连均记 `not_sent`。补读后仍只有一次实际调用。另验证发送前停止、直连参数流中止和直连执行中停止，终态与执行次数一致。 |

**验证方法与结果**　在 `backend/` 复用 Python 3.13.9 锁定环境，禁用 dotenv 和外部服务配置，运行 `uv run --locked python -m unittest discover -s tests -k test_direct -k test_mcp_acceptance -k test_mcp_transport -k test_catalog -k test_tool_boundary -k test_timeouts`，100 项全部通过，无跳过。另设 `PYTHONPATH=tests`，用 `.venv\Scripts\python.exe -B -` 从标准输入执行上述补充检查。仓库根目录的 `git diff --check c4d0711 -- backend docs/business-agent.md` 通过。

实施方全量离线回归共 279 项，273 项通过，6 项因未启用专用 PostgreSQL 测试库跳过。本轮复用该记录和首轮未受影响的验收证据。跳过项不涉及本任务约定的后端离线验收。

**结论与依据**　R01–R03 的原复现条件及相关回归均通过，未发现新增阻塞项。R04 已在[接入指南](../../docs/business-agent.md#接入工具)说明 SDK 上下文截断的影响。正式评审通过。

### 第 3 轮 · 增量复审 · 2026-12-19

**交付范围**　目标 `main` 为 `a16acd5`。上轮工作区修复已随 `69a003b` 提交。比较 `69a003b..92d6796`，新增改动仅涉及 MCP 传输及其测试。GitHub 预合并文件树与 `92d6796` 一致。

**检查结果**　Windows 上的 MCP 客户端不保留空闲 HTTP 连接，仍按端点、传输协议和凭据隔离客户端。Streamable HTTP 与 SSE 都走该配置。授权、发送前核验、取消、超时和不重放规则保持不变，HTTP 直连使用独立客户端。Linux 分支保留原有的 2 条空闲连接上限和 60 秒过期时间。

**回归证据**　对 PR 独立副本运行 `uv lock --check --offline` 和 `uv run --no-sync python -B -m unittest discover -s tests -v`。复用已安装的锁定环境，禁用 dotenv 及外部服务。共 280 项，274 项通过，6 项因未配置 PostgreSQL 测试库跳过，跳过项与本次改动无关。另在 Windows 上用后端及离线脚本分别空闲 142 秒再访问 `/api/app`，均返回 200，事件循环异常为 0。四种工具全部成功，SSE 验证通过。Linux 配置和连接复用经模拟验证，未实际部署。

**结论**　正式评审通过，未发现新增阻塞项。
