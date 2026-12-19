# 评审记录

## 评审摘要

- 当前轮次　3 / 3，无追加轮次。
- 本次操作　第 3 轮增量复审，核对[工单 01](issues/01-model-parameters-and-debug.md) 的 R01、R03 及受影响的回归路径。
- 评审结论　**正式评审通过**，适用于 `codex/model-parameters-and-prompt` 的 `e80cc3c`。
- 未解决阻塞项　0 项，待复验 0 项。R01、R03 本轮通过，R02 沿用第 2 轮通过结论。
- 非阻塞建议　0 项。
- 必要验收　[九项离线验收](spec.md#离线验收)全部通过，失败 0 项，取消 0 项，无必要证据缺口。
- 下一步　结束正式评审。合入 `main` 并验证后，按项目流程执行 `/doc-sync model-parameters-and-prompt`。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | [本地请求调试](spec.md#本地请求调试)要求排除凭据。[调试输出](../../backend/app/framework/agentscope/model.py#L26)仅按原始字符串替换，[凭据来源](../../backend/app/framework/tools/runtime.py#L55)只覆盖本次运行持有的工具和当前绑定。MCP 工具结果含 JSON 转义的凭据，或绑定移除后历史中仍含原凭据时可复现。 | 开启本地调试后，控制台可打印可还原的凭据，后续追问还会直接打印旧凭据明文。 | 用模拟 MCP 让结构化结果回显含引号和反斜杠的测试凭据，再用普通测试凭据单独验证移除绑定后同会话追问。逐次解析控制台记录，确认原文和可还原的转义值均被遮盖，实际请求保持不变。 第 2 轮原场景通过，JSON 代理对仍可还原已知凭据，见下方 R01。 第 3 轮代理对与中文对照组均已遮盖，端点正文未变。 |
| R02 | P1 | 已通过 | [系统提示词](design.md#2-组合一条系统提示词)要求保留用户和工具消息角色。[消息组装](../../backend/app/framework/agentscope/prompt.py#L16)直接把首项改写为系统消息。原生 `on_model_call` 裁剪掉原系统消息或另加一条系统消息时可复现。 | 用户问题被提升为系统指令，原通用约束和角色消失。另加系统消息时，端点实际收到两条系统消息。 | 用 `RunHooks` 分别传递去掉首项、含两条系统消息的列表。异常结构可在发送前拒绝。若发送，须确保只有一条系统消息，且用户输入和工具结果保留原角色。保留已有合法中间件追加指令的用例。 第 2 轮异常输入均未发请求，合法中间件和消息角色回归通过。 |
| R03 | P1 | 已通过 | [启动校验](design.md#启动时解析一次)约定嵌套对象须声明字段。[扩展声明与校验](../../backend/app/framework/agentscope/generation.py#L22)接受裸 `dict` 和 `list[dict]`，这些类型没有可供 `extra="forbid"` 检查的字段清单。 | 声明宽泛类型后，部署配置中未声明的子字段通过启动校验并原样发给模型端点。 | 将 `thinking` 分别声明为上述两种类型，传入包含未声明键的对象及对象数组。确认启动时报出对应配置项，未请求模型。保留有明确字段的 Pydantic 对象、对象数组和合法标量数组的正例。 第 2 轮原场景通过，惰性迭代类型仍会放行未校验的元素，见下方 R03。 第 3 轮惰性字段在启动时被拒绝，合法对象数组仍可发送。 |

## 评审历史

### 第 1 轮 · 首次评审 · 2026-12-18

- 比较基准与交付版本　目标分支 `main` 与共同祖先均为 `a16acd5`。检查 `git diff main...HEAD` 全部 30 个文件。实施版本 `0c04b48` 至交付版本 `85d38bd` 仅补充规格和两张工单的验收记录。评审前交付工作树干净，`git diff HEAD` 为空，`git diff main...HEAD --check` 通过。
- 检查范围　对照规格、设计、ADR 0004、0005、0012、0013 和两张工单，从启动配置、本地命令和运行 API 追到实际 HTTP 请求、工具执行、摘要、追问、重试与控制台输出。沿用 AgentScope 2.0.12，未发现新增公开接口、表或部署依赖。
- 后端回归　交付记录中 `0c04b48` 全量 265 项通过、6 项跳过。本轮在 `85d38bd` 的 `backend/` 复用同一锁定环境，运行 `uv run --locked python -m unittest discover -s tests`。271 项中 264 项通过，1 项报错，未设置 `STORE_TEST_POSTGRESQL_URL` 跳过 6 项 PostgreSQL 专用测试。
- 流式回归　`test_stalled_network_resets_only_the_slow_live_reader` 报 `UnconfirmedOutput`。将 `tests` 加入 `PYTHONPATH`，用 `uv run --locked python -m unittest -v` 连续运行该用例 3 次均通过，`uv run --locked python -m unittest discover -s tests -p test_live_stream.py` 全部 7 项通过。该测试使用独立内存库及模拟执行器，测试、写入与存储路径相对 `main` 未变。尚未确认偶发原因，暂无证据归因于本特性。修复后全量回归时留意此项。
- 补充验证　复用该环境的 Python、`with_model`、`AcceptanceTests.agent` 和临时 SQLite，经运行 API 离线检查。仅使用模拟凭据和模拟端点。R01 的前两次请求输出已遮盖普通凭据，移除绑定后第三次输出出现明文。含特殊字符的凭据在第一次工具返回后即可从输出还原。R02 移除原系统消息后，模拟端点收到 `role=system, name=user` 的原问题。R03 两次运行均完成，模拟端点分别收到 `thinking={"unexpected":3}` 和 `thinking=[{"more":2}]`。
- 结论与依据　默认助手、切换端点、参数作用范围、工具可见性、数据与追问、重试通过。调试开关（R01）、分层与更新（R02）、配置错误（R03）的补充实测失败，已有验收记录未覆盖这些场景。按已确认范围无需真实模型、前端或 Compose 联调。

### 第 1 轮 · 实施方修复交接 · 待复验

修复版本为 `4fbb88b` 和 `126ce41`。三个问题在修复前均用运行 API 和模拟端点复现。以下结果为实施方验证，首次正式评审结论保留。

| 编号 | 修复版本 | 修复内容和回归结果 |
|---|---|---|
| R01 | `4fbb88b`、`126ce41` | 调试进程保留本次服务已知的凭据，在输出副本检查原文、JSON 转义和多层引用。无法安全局部替换时遮盖该字段。用 `test_debug_redacts_escaped_and_past_credentials_after_policy_removal` 和 `test_debug_redacts_alternative_json_escapes` 验证引号、反斜杠、Unicode 转义、移除绑定及清除环境变量后的追问。模拟端点仍接收原始结果，控制台记录已脱敏。进程重启后不能识别已移出配置的旧凭据，已在开发指南注明。 |
| R02 | `4fbb88b` | `test_malformed_system_messages_fail_before_sending` 验证中间件删除首条系统消息或追加第二条时运行失败，模型请求数均为 0。合法中间件追加指令、用户消息和工具结果角色用例通过。 |
| R03 | `4fbb88b`、`126ce41` | `test_object_parameters_require_declared_fields` 验证裸字典、字典数组、未指定元素的列表、开放映射字段和跨层取值的别名均在启动时拒绝并指出配置项。具名对象、对象数组及标量数组正例通过。 |

在集成工作树 `backend/` 复用锁定环境，未接入真实服务。

- `uv run --locked python -m unittest discover -s tests -k debug_redacts -k test_generation -k malformed_system`，最终代码 13 项全部通过。
- `uv run --locked python -m unittest discover -s tests`，初版修复 274 项中 267 项通过，6 项跳过，慢速流读取测试再次报 `UnconfirmedOutput`。最终版本 `126ce41` 共 275 项，269 项通过，6 项因未设置 `STORE_TEST_POSTGRESQL_URL` 跳过。慢速流读取测试通过，偶发原因未确认。该用例使用独立内存 SQLite 和模拟执行器，相关测试、存储与流式写入路径未改动。
- `git diff 85d38bd...HEAD --check` 通过。

### 第 2 轮 · 增量复审 · 2026-12-18

- 比较基准与版本　目标 `main` 和共同祖先仍为 `a16acd5`。按 `git diff 85d38bd HEAD` 检查 `4fbb88b`、`126ce41` 的 9 个文件。规格、设计、ADR、工单未变。`git diff HEAD` 为空，工作树仅有未跟踪的本评审记录。`git diff --check 85d38bd HEAD` 通过。
- **R01 重新打开。** 普通转义、移除绑定后的追问和常规 Unicode 转义均已通过。[调试脱敏](../../backend/app/framework/agentscope/model.py#L42)逐个解码 `\uXXXX`，未把一对 UTF-16 代理项合成原字符。用 `AcceptanceTests.agent` 启用调试，设置含 🔑 的模拟 `NACOS_PASSWORD`，让模拟 MCP 返回用 `json.dumps(..., ensure_ascii=True)` 序列化的回显。第二次模型请求的控制台记录仍含 `\ud83d\udd11`，依次解析记录和工具消息正文就能还原完整模拟密码。中文对照组已遮盖。复验须确认这两类已知凭据均无法从输出还原，模拟端点收到的正文保持不变。
- **R02 已通过。** [消息组装](../../backend/app/framework/agentscope/prompt.py#L17)检查首项角色和系统消息唯一性。删除首条系统消息、追加第二条系统消息时，运行均失败且端点收到 0 次请求。合法追加、工具返回后更新、追问与重试的消息角色检查通过。
- **R03 重新打开。** 裸字典、开放映射、跨层别名和普通对象数组的原用例已通过。[扩展校验](../../backend/app/framework/agentscope/generation.py#L79)接受 `Iterable[Thinking]`，Pydantic 返回延迟校验的 `ValidatorIterator`。校验结果未迭代，[请求参数](../../backend/app/framework/agentscope/generation.py#L108)直接复制原值。用 `with_model` 声明仅含 `enabled: bool` 的 `Thinking`，传入 `[{"enabled":true,"other":2}]`，运行完成，端点收到未声明的 `other`。改为 `list[Thinking]` 时启动即拒绝。另验 `Iterable[int]` 中的字符串及嵌套同类字段也被放行。可在声明时递归拒绝惰性迭代类型。复验应在启动时报出配置项，模型请求为 0，并保留合法对象数组正例。
- 验收与回归　在交付工作树 `backend/` 复用锁定环境和模拟端点，执行 `uv run --locked python -m unittest discover -s tests -k debug_redacts -k test_generation -k test_extensions -k test_business_context`，28 项通过。上述两项失败来自另行执行的离线补充检查。沿用首次通过的 6 项和本轮通过的分层与更新，合计 7 项。
- 流式回归　实施方在 `126ce41` 全量 269 项通过、6 项因未配置 PostgreSQL 跳过。本轮在上述命令追加 `-k test_live_stream`，35 项中 34 项通过，慢速读取用例报 `StorageError`。运行 `uv run --locked python -m unittest discover -s tests -p test_live_stream.py` 时 7 项中同一项报错，底层为 SQLite 的 `cannot start a transaction within a transaction`。改用 `-k test_stalled_network_resets_only_the_slow_live_reader` 单跑通过。该用例不经过模型，相关测试、存储与流式写入相对 `main` 未变。保留偶发记录，未列为本轮新增阻塞项。
- 结论　**评审未通过**。仅 R01、R03 待修复，未开启下一轮。

### 第 2 轮 · 实施方修复交接 · 待复验

修复版本 `e80cc3c`，基于 `126ce41`。仅修复 R01、R03，未修改已通过的 R02。复现与验证均在集成工作树的 `backend/` 使用锁定环境、模拟凭据和模拟端点完成。

| 编号 | 修复和验证结果 |
|---|---|
| R01 | `test_debug_redacts_unicode_credentials_in_ascii_json` 用中文、🔑、中文与 🔑 混合的三组模拟密码检查 MCP 回显。修复前两组含代理对的用例可还原密码。修复后将相邻转义交给 JSON 解码器一起处理，三组控制台记录的工具正文均为 `***`，端点收到的正文与原始序列化结果一致。 |
| R03 | `test_lazy_parameters_are_rejected_at_startup` 覆盖对象迭代、标量迭代、嵌套模型和模型数组中的惰性字段。修复前四组均可启动。修复后递归检查 Pydantic 声明，四组启动错误均指出 `generation_extensions.thinking`，模型请求数为 0。具名对象数组和标量数组正例通过。开发指南已说明使用 `list[T]`。 |

- 修复前执行 `uv run --locked python -m unittest discover -s tests -k unicode_credentials -k lazy_parameters`，2 个测试中 6 个子场景失败。
- 修复后执行 `uv run --locked python -m unittest discover -s tests -k debug_redacts -k test_generation -k test_extensions -k test_business_context`，30 项全部通过。
- `uv run --locked python -m unittest discover -s tests`，277 项中 271 项通过，因未配置 `STORE_TEST_POSTGRESQL_URL` 跳过 6 项 PostgreSQL 专用测试。慢速流读取测试本次通过，未修改相关路径。
- `git diff --check 126ce41...e80cc3c` 通过。开发自审未发现规范违规或规格缺漏。测试请求捕获逻辑有少量重复，本轮保留各用例独立的模拟与断言。

### 第 3 轮 · 增量复审 · 2026-12-19

- 比较基准与版本　目标 `main` 和共同祖先均为 `a16acd5`。按 `git diff 126ce41 HEAD` 检查 `e80cc3c` 的 5 个文件，涉及调试脱敏、扩展参数校验、对应测试和开发指南。规格、设计、ADR 和工单未变。`git diff HEAD` 为空，工作树仅有未跟踪的本记录。`git diff --check 126ce41 HEAD` 通过。
- **R01 已通过。** [调试输出](../../backend/app/framework/agentscope/model.py#L28)将相邻 JSON 转义一并解码，使 UTF-16 代理对还原为同一字符后再匹配。用 `AcceptanceTests.agent` 独立重放第 2 轮的中文和 🔑 模拟凭据。解析控制台记录后，工具正文均为 `***`，模拟端点收到的正文与原始序列化结果完全一致。混合字符、普通转义和移除绑定后的追问用例也通过。脱敏范围沿用设计中调试进程已知的凭据。
- **R03 已通过。** [启动校验](../../backend/app/framework/agentscope/generation.py#L22)递归拒绝延迟校验的迭代类型。用 `with_model` 独立复测 `Iterable[Thinking]`、`Iterable[int]` 和含惰性字段的嵌套模型，启动均报 `generation_extensions.thinking`，模型请求数为 0。对象数组中的未声明字段和错误类型的数组元素也被拒绝。合法 `list[Thinking]` 发出一次请求，保留原始布尔值。模型数组内的惰性字段和合法标量数组回归通过。
- 复审方验证　在交付工作树 `backend/` 复用锁定环境、临时 SQLite 和模拟端点，执行 `uv run --locked python -m unittest discover -s tests -k debug_redacts -k test_generation -k test_extensions -k test_business_context`，30 项全部通过。上述独立重放另行执行。
- 全量回归证据　沿用实施方在 `e80cc3c` 执行 `uv run --locked python -m unittest discover -s tests` 的记录，277 项中 271 项通过，6 项因未配置 `STORE_TEST_POSTGRESQL_URL` 跳过。此前偶发报错的慢速流读取测试本次全量通过，原因尚未确认，相关路径未变。PostgreSQL 专项、真实模型、前端及 Compose 联调均不属于本任务必要验收。
- 结论　调试开关与配置错误两项复验通过，沿用前两轮其余 7 项验收证据。R02 无相关变更，保持已通过。共 9 / 9 项通过，无未解决阻塞项，**正式评审通过**。
