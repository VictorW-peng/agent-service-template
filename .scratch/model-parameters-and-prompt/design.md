# 模型参数与分层 Prompt 设计

规格：[spec.md](spec.md)　·　MVP 任务 03　·　M04-09、M06-03

**同一次运行的业务推理和历史压缩共用原有模型与客户端。** 模板在普通推理时传生成参数，在工具范围确定后完成提示词，在 HTTP 发送前按需查看实际请求。默认助手无需增加声明。业务团队沿用本地角色文件和 `bind(run)`，不需要自行拼接系统消息。

## 模块与接口

### 范围核对

[规格的实现决策](spec.md#implementation-decisions)与[术语表](../../docs/GLOSSARY.md)、[ADR 0012](../../docs/adr/0012-system-prompt-ownership.md) 和 [ADR 0013](../../docs/adr/0013-model-generation-parameters.md) 一致。已确认的行为没有遗漏或方向冲突。以下三个现有实现细节决定接入位置。

| 接入位置 | AgentScope 2.0.12 的行为 | 选择 |
| --- | --- | --- |
| 会话模型配置 | 原生 `Parameters.max_tokens` 固定映射为 `max_completion_tokens`。模型级值也影响历史摘要 | 保留 `ChatModelConfig.parameters={}`，只借用原生参数校验 |
| 原生中间件 | `on_model_call` 的下一步只接收模型、消息、工具和工具选择，无法直接传温度。此处已知业务中间件收窄后的工具范围 | 复用末位 `RunToolBinding` 校验工具、组装消息，不替换模型 |
| 模型适配器 | 普通推理经过 `ChatModelBase.__call__`，支持逐次传参。摘要通过 `generate_structured_output` 直接进入 `_call_api` | 在现有 `EnvironmentModel` 上覆写 `__call__`。两路共用原有超时、流式校验和客户端回收 |

这样，业务调用方无需区分推理和摘要。SDK 调用方式的差异集中在现有适配器内，无需切换模型、临时改写共享参数或复制 SDK 执行循环。

### 业务团队使用的接口

在 `backend/app/framework/extensions.py` 扩展现有声明。沿用 `app.extensions` 已导出的类型，不新增业务基类或回调协议。

| 接口 | 契约 |
| --- | --- |
| `BusinessApp.generation_defaults` | 可选关键字参数，字典，默认空。键为标准参数或已声明的扩展参数，值为校验前的 JSON 值 |
| `BusinessApp.generation_extensions` | 可选关键字参数，字典，默认空。键为端点接受的扩展字段名，值为 Pydantic 可校验的类型。只声明未赋值的字段不发送 |
| `Run.update_prompt(*, requirements=None, data=None) -> None` | 同步更新当前运行的要求文本和业务数据字典。未传或传 `None` 保留原项，空字符串清除要求，空字典清除数据。每项整体替换，下一次推理生效 |

例如，应用给温度提供默认值，允许部署人员设置正整数 `top_k`。已有 `bind` 在对象通过授权后选择一个字段，无需预查或新增中间件。

```python
from typing import Annotated
from pydantic import Field
from app.extensions import BusinessApp, RunHooks

def bind(run):
    if run.context is not None:
        run.update_prompt(
            requirements="列出已核实的事实和待核实事项。",
            data={"sample_id": run.context.sample_id},
        )
    return RunHooks()

# agent、branding 和 sample_policy 为应用已有声明。
application = BusinessApp(
    agent=agent, branding=branding, context=sample_policy, bind=bind,
    generation_defaults={"temperature": 0.3},
    generation_extensions={"top_k": Annotated[int, Field(gt=0)]},
)
```

### 模块归属与依赖

以下路径相对 `backend/app/`，表中另有说明的除外。

| 模块 | 职责 |
| --- | --- |
| `bootstrap.py` | 在应用生命周期开始时、打开工具目录和数据库前完成配置校验。把生成参数和本地调试标志交给 `open_agent_service`，独立迁移入口不读取这些设置 |
| `framework/agentscope/generation.py`（新增） | `resolve_generation(business, environ)` 解析、校验并返回可供普通推理直接使用的关键字参数。环境和业务声明只在这里合并 |
| `framework/agentscope/service.py`、`events.py` | `open_agent_service` 增加两个可选关键字参数 `generation=None`、`debug_model_requests=False`。`AgentService` 持有只读设置，创建 `Attempt` 时传入。沿用 `active_attempt` 绑定当前运行 |
| `framework/agentscope/prompt.py`（新增） | 启动时读取同目录新增的 `common.md`，与 `AgentData.system_prompt` 组合为基础指令。运行时按本次要求、数据和工具生成临时消息，只处理内存中的值 |
| `framework/agentscope/agent.py`、`tools.py` | 在原有中间件链首提供基础指令，链末复核工具范围，调用提示词模块。保留原有 Agent 子类、中间件链和工具执行检查 |
| `framework/tools/runtime.py`、`catalog.py` | 从已有工具绑定和可用状态提取可向模型说明的业务功能，不再把内部故障列表直接交给提示词 |
| `framework/agentscope/model.py` | 逐次传参、映射端点拒绝错误、复用 HTTP 请求钩子查看实际请求。公开错误文案沿用 `framework/runtime/errors.py` 的归类入口 |

依赖方向沿用 [ADR 0004](../../docs/adr/0004-business-code-ownership.md) 和 [ADR 0005](../../docs/adr/0005-business-agent-execution.md)。业务代码只从公开入口使用模板类型。`bootstrap` 装配业务声明，SDK 适配层读取声明和工具状态。配置层不导入业务声明，工具层和运行层不导入 AgentScope。无需放宽现有导入检查。

## 数据结构

### 启动时解析一次

沿用现有环境读取顺序。进程环境优先于根目录 `.env` 中的同名变量。只增加两个可选变量，在 `.env.example` 中以注释示例给出。

| 环境变量 | 含义 | 示例 |
| --- | --- | --- |
| `MODEL_GENERATION_PARAMS` | 一个 JSON 对象，按顶层参数覆盖业务默认值。未设或留空视为空对象 | `{"temperature":null,"max_tokens":512,"top_k":20}` |
| `MODEL_MAX_TOKENS_FIELD` | 输出长度的请求字段，未设或留空沿用 SDK 的 `max_completion_tokens`，也可选 `max_tokens` | `max_tokens` |

上例与前面的业务声明组合后，最终请求含 `max_tokens=512` 和 `top_k=20`，省略温度。没有指定长度时，两个长度字段都省略。

1. **检查名称。** 标准配置键固定为 `temperature`、`top_p`、`max_tokens`。扩展声明和输入先检查名称，再处理值。两个长度字段、标准参数和框架控制的模型、消息、工具及选择、流式、认证、客户端配置和 `extra_body` 均不得作为扩展键。未获准字段即使值为 `null` 也拒绝。无法解析的 JSON、非对象配置和未知长度映射均按启动错误处理。
2. **检查值。** 业务默认值和非 `null` 的部署覆盖值分别校验。标准项只取上述三个键，交给 `OpenAIChatModel.Parameters.model_validate(..., strict=True)` 校验。扩展逐项使用 `TypeAdapter.validate_python(..., strict=True, extra="forbid")`，嵌套对象用声明了字段的 Pydantic 模型。仅接受有效 JSON 值，拒绝非有限数值。错误只报告来源、字段路径及原因。
3. **形成请求参数。** 按规格「应用级生成参数」合并。显式 `null` 删除对应顶层项，数组和对象整体替换，不递归合并。保留合法的 `0` 和 `false`。仅输出显式设置的标准项，映射一次长度字段。扩展原样装入非空的 `extra_body`。不展开 SDK 参数模型的其他默认字段。

### 运行内状态

每个 `Attempt` 独享本次要求、已选业务数据的 JSON 文本和从 1 开始的调试请求序号。仿照 `Run.call_mcp`，构造冻结的 `Run` 时注入指向当前 `Attempt` 的私有更新函数。`update_prompt` 先执行 `_check_active()`，校验并序列化后一次替换所传字段，避免业务方后续修改原字典影响请求。无效数据沿用运行失败路径，不输出原值。

不新增表或迁移。业务对象引用和成功对话状态仍由原机制保存。临时指令、预查数据及调试请求不追加到 `AgentState.context`、会话事件或公开响应。历史回答和工具结果仍按原规则保留。

## 关键流程

### 1. 准备本次运行

保持 `AgentService.middlewares` 对每个 `Attempt` 只获取一次工具并同步执行一次 `bind(run)`。需要异步预查时，沿用[开发指南的中间件示例](../../docs/business-agent.md#扩展原生执行过程)，在首次 `on_reply` 委托前查询，缓存于本次运行并调用 `run.update_prompt`。工具返回后可以只更新要求。提示词组合和 Token 估算不做预查。

普通追问从空的要求和数据开始，只使用本次授权的 `Run.context`。重试沿用现有引用恢复、重新授权和对话起点选择，创建新 `Attempt`，读取当前配置并重新绑定。撤权时按现有规则在受理前拒绝。

### 2. 组合一条系统提示词

> 以下为任务 03 交付时的组装流程。[能力发现设计](../capability-discovery/design.md)与 [ADR 0020](../../docs/adr/0020-intent-based-capability-discovery.md) 已修订第 5 段、不可用说明和估算范围。业务筛选后先按当前步骤选择，再按实际提供的项计量与发送。后台目录不计入预算，工具说明不在提示词中重复。原业务强制选择和禁止调用语义继续生效。

1. **提供基础指令。** SDK 在调用 `on_system_prompt` 前已拼入会话和工作空间说明。在 `template_agent` 的业务中间件之前插入一个只实现 `on_system_prompt` 的原生中间件，直接返回启动时加载的通用约束和业务角色（第 1、2 段）。保留工作空间和原生存储，避免按关键词删除业务指令。之后照常运行已有业务钩子，保留其对基础指令的修改。
2. **确定工具。** 保留 `RunToolBinding.on_model_call` 的末位顺序。先按现有 `approved_tool` 检查业务中间件传来的每个定义，额外注册的名字仍在发请求前被拒绝。仅从这份列表收窄，远程工具沿用当前绑定和已有 `authorized` 判断，不在推理时重新发现。实际执行仍做发送前复核。
3. **完成本轮输入。** 取首条系统消息的文本，依规格「一条系统提示词」追加第 3 至 5 段。第 4 段只陈述已知操作范围，不根据名称猜测读写权限。用 SDK 的 `SystemMsg` 替换临时列表首项。有业务数据时在其后插入一条临时 `UserMsg`，标明“本次业务数据，仅作分析依据”并附 JSON。原有摘要、历史、用户输入和工具消息保持顺序与角色。交给 `next_handler`，不原地修改 SDK 的列表。

第 5 段和传给 SDK 的工具定义共用一份列表。非空 `ToolChoice.tools` 进一步限定范围，按原顺序保留交集。指定单个工具时只保留该工具及强制选择语义，禁止调用时不发送工具和选择参数。对已完成筛选的列表，传入只保留原 `mode` 的选择副本，避免 SDK 再次校验已移除的名字。强制选择无法满足时请求失败，不扩大范围。参数定义仍由 SDK 格式化，提示词只列名称和用途。

删除构造 Agent 时直接拼接 `tools.unavailable` 的逻辑。该列表混有内部名称和故障原因。生成不可用说明时在工具模块按绑定筛选模型获准的业务功能，优先取显式提供的公开说明。现有 `binding.description` 会默认取服务名，遇到这种情况或缺少安全说明时只提示有关能力暂不可用。业务主动隐藏的工具不作为故障提示，不披露服务名、地址、凭据或异常文本。

**估算与发送分开。** SDK 在工具最终收窄前就可能多次调用 `count_tokens`。对以系统消息开头的完整输入，`EnvironmentModel.count_tokens` 用同一纯函数临时补入本次要求、数据和候选能力，再委托原生估算。工具结果等局部计数直接委托。估算可能偏保守，实际发送时按最终范围重建一次。保留原压缩阈值和算法，临时补入的内容不写回摘要输入。

### 3. 发送模型请求

`EnvironmentModel.__call__` 沿用父类签名，调用 `await super().__call__(messages, tools, tool_choice, **kwargs)`，只在本次调用合入已解析参数。原生关键字继续透传，不允许扩展字段覆盖框架请求。普通推理和工具后的再次推理都经过此入口。自动摘要绕过它，保留 SDK 自己的结构化摘要请求和参数。两路都走已有 `_call_api`，不按消息内容或工具名称猜测调用用途。

保留现有零重试设置。普通推理遇到 OpenAI 客户端的 400 或 422，由 `raise_model_error` 转换成内部请求拒绝异常，`failure` 沿用 `agent_error` 并提示“模型端点拒绝了请求，请检查生成参数和工具定义”。不回传原始响应，不删除参数后重发。认证失败、超时、截断和停止沿用原处理。

### 4. 临时检查最终请求

仅 `python scripts/dev.py backend --start --show-model-requests` 启用。开发脚本在该分支用 Uvicorn 的 `--factory app.bootstrap:create_debug_app` 调用 `create_app(debug_model_requests=True)`。普通启动仍使用 `app.main:app`，新增关键字参数默认关闭。不设置环境开关，不修改镜像或 Compose。

启动时提示敏感数据风险。开启后在现有 HTTP 请求钩子 `start_request` 读取 SDK 完成序列化的 JSON 副本，按本次运行递增序号，逐次输出规格「本地请求调试」中的字段。只取消息、工具和模型相关白名单字段，扩展参数从合并后的正文读取。排除 URL、请求头和认证字段，遮盖已知凭据值。仅输出到控制台，不改请求、超时计时或事件。关闭时不解析正文。

### 5. 兼容与接入

先接通空配置和原生调用，再接入可选声明与调试开关。旧应用保留 `AgentData.system_prompt` 和 `RunHooks`，无需迁移业务目录。已有自行拼接预查数据的应用可改用 `update_prompt`，同时去掉原来的重复追加。实现时在开发指南和配置样板写明新选项。继续使用锁定依赖，无新增运行时、外部服务或前端变更。

## 测试设计

### 可观察行为

沿用[规格的九项离线验收](spec.md#离线验收)。通过运行 API 发问、追问和重试，复用 `backend/tests/support/runs.py` 的 `with_model` 和 HTTP 模拟传输。给该测试助手增加同名关键字参数 `debug_model_requests` 透传给 `create_app`，避免落入 `**environment`。隔离本机的两个新增环境变量，使用真实 SDK 组装请求。以最终请求、运行结果和控制台输出为判据。

下表故事编号对应[用户故事](spec.md#user-stories)。测试文件名相对 `backend/tests/framework/`，同一行可在已有用例中补断言。

| 离线验收 | 故事 | 设计落点与验证 |
| --- | --- | --- |
| 默认助手 | 1、7 | `test_runs.py` 沿用无工具助手，核对一条系统消息、角色、通用规则、空段省略与无工作空间指令。检查未设置的参数不在请求中 |
| 切换端点 | 2、3、4 | 新增 `test_generation.py`，同一声明换两组环境。核对目标地址、默认值、零值、覆盖、取消、长度字段互斥、嵌套对象和数组 |
| 配置错误 | 4、5 | 同上。非法值、未声明的嵌套字段和受保护名称在启动时报错。复用缺少模型配置的 503 用例。模拟 400/422，核对单次请求及安全提示 |
| 参数作用范围 | 6 | 同上。捕获普通推理、工具后推理和真实 SDK 自动摘要请求，检查只有前两者使用业务参数，摘要后仍能继续回答 |
| 分层与更新 | 7、8 | `test_extensions.py` 改角色和本次要求，核对段落顺序、原生追加、一次预查及工具后更新。交错两次运行，确认内容独立 |
| 工具可见性 | 10 | `test_tool_boundary.py` 对比中间件删减及 `ToolChoice` 收窄后的提示词和工具定义。沿用 `test_mcp_acceptance.py` 的设备离线、工单可用场景，检查仅业务可用或未授权的名称未泄露 |
| 数据与追问 | 8、9 | `test_business_context.py` 依次传 A、B、无对象。检查备注仅在临时数据消息中，历史与原用户输入保留，旧对象未重新注入 |
| 重试 | 11 | 在 `test_business_context.py` 中用同一测试库先后启动两次应用。变更配置后重试旧问题，核对原起点、原引用、重新预查、最新指令与参数。撤权后返回 403，模型未被调用 |
| 调试开关 | 12 | `test_generation.py` 对照两次实际发送的 JSON 与捕获的控制台输出。检查序号、风险提示、认证信息排除和默认关闭。模拟启动脚本的子进程调用，核对只有显式开关选择调试工厂 |

- **跨启动重试。** `with_model` 默认每次创建独立测试库。仅此场景复用其 `model_client` 和 `support.http_fixture.sqlite_database`，用同一临时文件、应用身份和两个相继关闭的 `TestClient` 验证，不依赖任务 01 的存储选择逻辑。
- **自动摘要。** 仅在测试用 `AgentData.chat_config.context_config` 中降低触发比例，保持预留比例和缓冲比例低于触发比例。先形成足够长的历史，再发短追问。模拟端点按 SDK 摘要工具定义返回必需字段，断言确实收到摘要请求且后续普通请求恢复业务参数，避免未触发压缩也通过。

### 内部约束与验证命令

- 复用 `test_imports.py` 检查依赖方向，保留工具越权拦截、原生中间件链、流式超时和截断回归。代码审查确认没有改写共享模型参数、持久化临时输入或新增 HTTP 接口。
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`。将实施版本、命令和结果记入规格验收项。无需真实模型、前端或 Compose 联调。

## 待确认问题

没有阻塞实施的未决项。评审人和工时待填。后续升级 AgentScope 时，用参数隔离和工具收窄用例复核上述调用顺序。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-18 | 初稿，覆盖 12 条用户故事和 9 项离线验收 | 按已评审规格确定模型参数与分层提示词的接入位置 |
