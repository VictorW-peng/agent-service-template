# 评审记录

## 评审摘要

- **正式评审通过。** 常规评审 3 / 3 轮，按用户要求直接修复并[限定复验 1 次](#r03r04-修复与限定复验)，仅涉及 R03、R04。结论适用于 `feature/structured-output-and-tool-results` 上的 `82ee9cd` 加本次工作区改动。
- **未解决阻塞项 0 项，待复验 0 项。** R01–R06、R09 已通过。两项 P2 建议 R07、R08 已采纳。
- **必要验收**　27 / 27 项通过。A01、A05、I01 本次通过，其余 24 项保留上轮结论。失败、缺少证据和明确取消均为 0 项。
- **规格已关闭。** 2026-12-19 按用户要求在合入前确认关闭。[真实模型补充验证](spec.md#验证记录)已完成。保留下文各轮原始结论，合入验证另记在 PR。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | C01、C03、I03，[设计第 6.1 节](design.md#61-绑定与执行适配) 与 [ADR 0016](../../docs/adr/0016-tool-result-visibility.md)。[事件处理](../../backend/app/framework/agentscope/events.py#L155)按原调用名称选择公开规则，[工具分派](../../backend/app/framework/agentscope/tools.py#L224)按原生 `on_acting` 传来的名称执行。中间件保留调用 ID，将普通本地工具改为只配置模型侧的另一已注册工具时，两处使用了不同的工具身份。 | 实测模型专用标记出现在 `tool.output`、运行详情和会话历史，且记在旧工具名下。直接调用新工具时为 `hidden`，公开结果为空。 | 用两个已注册函数做直调和改名对照，保留同一调用 ID。身份不符时应在执行前拒绝，或确保同一次调用从授权、执行到回放使用同一已确认的目标。核对下游调用次数、模型输入、实时事件、补读和两处查询，模型专用标记不得进入公开工具结果。 **第 2 轮**　单次改名已拦截。同批调用互用 ID 时仍能公开模型专用结果。 **第 3 轮**　两种改写方式均被拒绝，合法工具只执行一次，私有标记未公开。 |
| R02 | P1 | 已通过 | A04、A06、I01，[设计第 5.1 节](design.md#51-类型回调和可信工具)。[绑定时](../../backend/app/framework/agentscope/structured.py#L88)检查内置实例，但[执行时](../../backend/app/framework/agentscope/tools.py#L279)直接调用当前的 `run.tool.call`。在 `on_model_call` 中取得已绑定的实例并替换其 `call`，保持名称和结构定义不变。 | 模拟替换方法写入 `{"unexpected":false}` 并返回成功。即使声明要求 `device_id`，运行仍为 `completed`，查询和 `after_result` 都拿到这个未经原生校验的对象。 | 增加绑定后替换执行方法的用例，保留既有同名假工具和替换 Schema 测试。确认只允许原生实现产生成功回执，替换方法不能执行，不能交付或归档，追问起点不变。合法的原生纠错仍须通过。 **第 2 轮**　替换在模型请求前被拒，伪方法和回调均未执行。 |
| R03 | P1 | 已通过 | 工单 01 的 A01、规格 A05、I01，[设计第 5.2 节](design.md#52-严格校验及-sdk-版本适配)。[嵌套声明检查](../../backend/app/framework/outputs.py#L108)没有展开 Python 命名类型别名。以 `type Rows = list[Row]` 引用未启用严格校验和禁止额外字段的模型，根模型严格，应用仍能启动。 | 首次传入 `{"rows":[{"count":"12","untrusted":7}]}` 后，无纠错便成功交付 `{"rows":[{"count":12}]}`。经别名引用含 `Field(strict=False)` 的模型也能复现。 | 分别用直接引用、类型别名、容器及递归别名声明同一个模型。不合规的嵌套声明要在启动时定位到字段，保留合法声明。错误实参不得经转换或丢字段后直接成功。 **第 2 轮**　普通别名已拦截，跨模块前向引用和别名内字段约束仍漏检。 **第 3 轮**　别名反例已修复。独立配置的嵌套 `TypedDict` 仍会转型或丢字段，见[第三轮反例](#两项仍受阻的嵌套声明)。 **限定复验**　宽松配置启动即拒绝，继承和显式严格配置均通过。 |
| R04 | P1 | 已通过 | A05、I01，[默认值检查](../../backend/app/framework/outputs.py#L74)跳过依赖已验证数据的 `default_factory`。未启用 Pydantic 默认值校验时，运行期也未检查这个工厂返回的值。 | 声明 `available` 为非负整数，默认取 `total - 1`。输入 `total=0` 并省略该字段后，运行成功，查询和归档均收到 `available=-1`。另一用例将字符串交付给整数字段，后续追问也读到了错误值。 | 使用依赖前序字段的工厂，覆盖合法值、错误类型和越界值。通过原生校验保证动态默认值符合声明，或在注册时拒绝无法保证该约束的声明。无效对象不得进入保存后回调或成功快照。 **第 2 轮**　依赖前序字段的工厂已受控，无参工厂运行时返回的越界值仍可交付。 **第 3 轮**　两类工厂均已受控，嵌套 `TypedDict` 的静态默认值仍可越界交付，见[第三轮反例](#两项仍受阻的嵌套声明)。 **限定复验**　越界静态默认值启动即拒绝，合法默认值按声明交付。 |
| R05 | P1 | 已通过 | A02，[设计第 5.1 节 第 4 条](design.md#51-类型回调和可信工具)。应用未注册输出类型，原有业务工具名为 `GenerateStructuredOutput`。[可用性检查](../../backend/app/framework/agentscope/tools.py#L176)无条件将该名称按内置工具处理。 | 同一测试在 `main` 执行业务工具 1 次并成功。在本版中模型仍能看到该工具，实际执行 0 次，返回 `ToolNotFoundError`。现有测试只检查应用能构建及目录内容。 | 分别用本地函数及 MCP 验证空注册应用的发现、实际调用和历史。启用输出类型后再验证保留名称、同名冲突、普通文本与结构化运行的隔离。 **第 2 轮**　空注册应用中的同名本地和 MCP 工具恢复正常。 |
| R06 | P1 | 已通过 | A06、I01，[设计第 5.1 节 第 4 条](design.md#51-类型回调和可信工具)。[发送前检查](../../backend/app/framework/agentscope/tools.py#L123)逐条比对内置工具定义，未检查同名定义出现次数。原生 `on_model_call` 拼装工具列表时重复附加同一份合法定义即可触发。 | 模拟模型实际收到两份同名的 `GenerateStructuredOutput` 定义，重复项未被拦截。未推定真实模型端点的处理方式。 | 捕获模型请求，确认重复项在发送前被拒绝或消除，只有一个可信定义。保留中间件收窄范围、原生强制选择及替换定义被拒的用例。 **第 2 轮**　重复定义被拦截，模型请求数为零。 |
| R09 | P1 | 已通过 | 工单 01 A01、设计第 5.2 节。[遍历泛型参数](../../backend/app/framework/outputs.py#L145)将 `Literal` 的字符串取值传给[前向引用解析](../../backend/app/framework/outputs.py#L161)，将普通业务值当作 Python 表达式。 | `8fc2a79` 能接受的 `Literal["in progress", "done"]` 在 `82ee9cd` 令 `create_app` 抛出 `SyntaxError`。若同一模块有本地工具 `lookup`，枚举值 `"lookup()"` 使仅创建应用也会调用该函数。 | 只把真正的类型引用交给类型解析器。覆盖带空格的枚举、空字符串和与函数调用形式相同的字符串，验证应用可启动、函数调用数为零，并保留真实前向引用和递归别名测试。 **第 3 轮**　合法枚举均可启动，`lookup()` 未被调用。 |

### 非阻塞建议

- **R07 · P2 · 已采纳 · 说明输入字段与交付字段的对应关系。** [原生适配](../../backend/app/framework/agentscope/tools.py#L279)沿用 SDK 的序列化结果。实测字段 `value` 声明 `alias="valuePid"` 时，模型传入 `valuePid`，回调和查询收到 `value`。`Field(exclude=True)` 还会移除必填字段。建议在[业务指南](../../docs/business-agent.md#结构化终稿)说明哪些声明可保证输入和交付字段一致，提醒业务方核对序列化契约。设计第 5.2 节 已将自定义序列化的正确性归给业务方。
- **R08 · P2 · 已采纳 · 同步使用说明。** [回调迁移说明](../../docs/business-agent.md#L551)将提交确认丢失后的重试写成会重新进入回调，容易与用户主动重试混淆。按设计第 5.3 节，重试同一次幂等提交不重放业务回调。另请将 [README 的恢复检查](../../README.md#L225)从 5 个窗口更新为 8 个，并清理[设计末尾](design.md#L301)与首页相矛盾的待评审说明。

## 第 3 轮复验交接

实施方于 2026-12-19 修复第 2 轮发现，版本为 `feature/structured-output-and-tool-results` 上 `82ee9cd` 加本次工作区改动，含新增的 [跨模块别名测试声明](../../backend/tests/support/output_aliases.py)。以下均为待复验项，保留第 2 轮正式评审结论。

- **R01 · 待复验**　[执行前绑定](../../backend/app/framework/agentscope/tools.py#L99)在业务中间件前保存回复 ID、调用 ID 和工具名，仅传递调用副本。分派时按原调用核对，拒绝冒用同批另一条调用。[回归用例](../../backend/tests/framework/test_tool_results.py#L1333)覆盖替换对象和原地修改。修复前两种方式均让私有工具执行两次。修复后原调用被拒，合法调用只执行一次。模型按原 ID 收到拒绝或私有结果，实时 SSE、补读、详情和历史均无私有标记。
- **R03 · 待复验**　沿 [Pydantic 校验结构](../../backend/app/framework/outputs.py#L57)检查已解析的嵌套模型和递归引用，同时核对字段显式约束。[跨模块及容器用例](../../backend/tests/framework/test_output_types.py#L441)要求拒绝宽松模型和别名中的 `Field(strict=False)`，错误定位到对应字段。自审中复现并修复了判别联合被误拒及跨模块字典别名漏检，保留合法 `Mapping`、判别联合和递归声明。
- **R04 · 待复验**　[启动校验](../../backend/tests/framework/test_output_types.py#L523)要求每个默认工厂启用 `validate_default=True`，字段设置优先。覆盖无参、依赖前序数据和自审发现的嵌套 `TypedDict` 工厂。[连续两次运行](../../backend/tests/framework/test_structured_results.py#L1463)先交付并归档 1，再对同一工厂生成的 -1 触发原生纠错。耗尽轮次后无对象、无新增归档，追问起点仍指向首次成功运行。迁移说明见[业务指南](../../docs/business-agent.md#结构化终稿)。
- **R09 · 待复验**　移除对字符串的表达式求值，跳过 `Literal` 的业务值。[注册用例](../../backend/tests/framework/test_output_types.py#L506)覆盖带空格和空字符串的枚举及 `"lookup()"`，应用可启动，已注册函数执行次数为零。

### 本次修复验证

Windows，Python 3.13.9，AgentScope 2.0.12，Pydantic 2.14.4。在 `backend/` 设置 `PYTHONPATH=tests`、`PYTHONDONTWRITEBYTECODE=1`、`PYTHONUTF8=1`，使用模拟模型和隔离 SQLite，未设置 `STORE_TEST_POSTGRESQL_URL`。

- [x] 自审补改前启动的全量回归 `uv run --locked python -m unittest discover -s tests` 共 436 项，430 项通过，6 项因未配置 PostgreSQL 测试库跳过，耗时 398.315 秒。
- [x] 最终工作区定向回归 `uv run --locked python -m unittest framework.test_output_types framework.test_structured_results framework.test_tool_results framework.test_mcp_acceptance framework.test_tool_boundary framework.test_integrated_results -q` 共 156 项全部通过，耗时 169.731 秒。覆盖自审后补充的判别联合、跨模块字典别名和嵌套工厂场景。补改后未重跑其余模块。
- [x] 仓库根目录执行 `git diff --check 82ee9cd` 通过。未进行真实模型联调，本轮未改前端、存储及迁移。

## 评审历史

### 第 1 轮 · 首次正式评审 · 2026-12-19

**比较基准与交付版本**

- 目标分支 `main` 和共同祖先均为 `163d601`。使用 `git diff main...HEAD` 检查 58 个文件，覆盖四张工单、实施方修复 `f20aba2`、合并 `7f55dec` 及后续收尾到 `8fc2a79`。评审开始时 `git status --short --untracked-files=all` 和 `git diff HEAD` 均为空，`git diff --check main...HEAD` 通过。
- 既有记录覆盖 `c80ca52` 后的实施方自审修复。该记录未按目标分支进行合入前正式评审。本轮依据用户确认的交接方式计为第 1 轮。分支尚未合入，规格和工单已提前标为 `done`，该标记不能代替正式评审结论。
- 复核了[规格](spec.md)、[设计](design.md)、[工单 01](issues/01-output-types-and-history.md)、[工单 02](issues/02-structured-run-results.md)、[工单 03](issues/03-tool-result-visibility.md)、[工单 04](issues/04-integrated-results-and-recovery.md)，以及 ADR 0004、0005、0009、0011、[0015](../../docs/adr/0015-structured-run-results.md)、[0016](../../docs/adr/0016-tool-result-visibility.md)。沿 HTTP 受理、原生流式执行、工具分派、候选保存、业务回调、终态提交、SSE 回放和追问恢复核对。默认业务目录、示例及前端无改动，未发现将示例写入耦合到通用模板的情况。

**本轮验证**

- Windows，Python 3.13.9，AgentScope 2.0.12，Pydantic 2.14.4。使用项目锁定环境，`backend/` 下将 `PYTHONPATH` 指向 `tests/`，执行 `uv run --locked python -m unittest framework.test_output_types framework.test_structured_results framework.test_tool_results framework.test_integrated_results framework.test_run_context_migration framework.test_imports`，108 项通过，耗时 77.574 秒。
- 在同一虚拟环境用 `.venv\Scripts\python.exe -B -X utf8 -` 执行内存用例。用 `support.runs.with_model` 注入隔离业务应用和模拟模型响应，经过真实 AgentScope 服务、临时 SQLite、HTTP、SSE 补读和测试回调。R01–R06 的复现步骤与观察结果见问题表。R05 用 `git archive main -- app` 在内存加载基线应用，运行相同的同名本地函数用例对照。未向默认助手注册示例。
- 复用实施方在 `f20aba2` 及合并后的全量与双库验证记录。`git diff f20aba2 HEAD -- backend` 仅显示迁移文件删除末尾空行。全量共 417 项，常规运行跳过 6 项 PostgreSQL 条件测试，实施方另有 PostgreSQL 专项及两种存储各 8 个重启窗口的记录。本轮未重跑全量和真实数据库，真实模型联调按约定为补充项。

**验收核对**

| 判定 | 编号 | 依据 |
|---|---|---|
| 保留通过，17 项 | A03、A07–A10，B01–B04，C02、C04–C08，I02、I05 | [规格逐项证据](spec.md#验证记录)、[设计内部检查](design.md#72-内部约束与回归)和本轮专项回归。B04 验证的是迁移完成后的保存与恢复。 |
| 受阻，9 项 | A01、A02、A04、A05、A06、C01、C03、I01、I03 | 含工单细化的验收情形。已有正例通过，本轮新增的反例见 R01–R06，修复后须同时回归。 |
| 证据待补，1 项 | I04 | [工单 01 的升级项](issues/01-output-types-and-history.md#L25)仍未勾选。[现有证据](issues/01-output-types-and-history.md#L55)含 PostgreSQL 离线 DDL、SQLite 模拟带旧记录升级。工单 04 补了真实 PostgreSQL 迁移后版本与重启结果，未显示从含旧记录的 `0003_run_context` 升至 `0004_run_results` 前后的数据对照。 |

I04 可先补交已执行的版本、命令及结果。若无该证据，在获准的专用 PostgreSQL 测试库用有旧数据的基线验证升级，核对文本、工具详情、重试链和事件游标在升级及重启后仍可读，并核实 SDK 修订未变。当前 `STORE_TEST_POSTGRESQL_URL` 未设置，本轮未连接或变更外部数据库。

**结论**　评审未通过。R01–R06 尚未解决。I04 单独跟踪验收证据，R07、R08 不阻塞交付。

### 第 2 轮增量复审

2026-12-19，**评审未通过**。原比较基准 `main` 与共同祖先均为 `163d601`。上轮 `8fc2a79`，本轮 `82ee9cd`。实施方交接正文写于提交前，实际复审使用已提交版本。`git diff 8fc2a79 HEAD` 显示 12 个文件变化，包括 3 个实现文件、4 个测试文件和验收与文档变更。复审前 `git status --short --untracked-files=all` 与 `git diff HEAD` 均为空，`git diff --check 8fc2a79 HEAD` 通过。

#### 仍需修复的情形

- **R01 重新打开。** [单次改名和正常隐藏](../../backend/tests/framework/test_tool_results.py#L1251)均通过。补充用例让一次模型回复同时调用普通工具 `lookup_old` 和仅配置模型侧的 `lookup_new`。`on_acting` 将前者的名称和 ID 一起换成后者的名称和 ID。[分派入口](../../backend/app/framework/agentscope/tools.py#L224)用修改后的 ID 查找另一条活动调用，再比较名称，无法识别调用已串用。连续 3 次都观察到 `lookup_new` 执行两次，`lookup_old` 的 `tool.output`、运行详情和会话历史出现 `model-marker`。应在进入业务中间件前保留此次调用的原始身份，执行时核对归属。复验要确认被替换的调用未执行，另一条正常调用只执行一次，公开侧无模型专用标记。
- **R03 重新打开。** [同模块别名及递归用例](../../backend/tests/framework/test_output_types.py#L429)通过，原有直接别名反例已拒绝。另有两种声明仍漏检。其一，在独立模块声明 `type SharedRows = list["SourceRow"]`，`SourceRow` 为宽松模型，调用方仅导入 `SharedRows`。[解析器](../../backend/app/framework/outputs.py#L161)在引用方模块查找，未解析时跳过检查。实测 Pydantic 能生成嵌套 Schema，应用仍能启动，输入 `{"count":"12","untrusted":7}` 的行被一次性转换为 `{"count":12}` 并交付。其二，`type LooseCount = Annotated[int, Field(strict=False)]` 中的 [Field 元数据](../../backend/app/framework/outputs.py#L184)未被识别，数字字符串也直接交付为整数。复验须使这两类不合规声明在启动时报出字段，另保留严格的跨模块引用和合法递归声明。
- **R04 重新打开。** 依赖前序字段的工厂已按 `validate_default` 校验，[合法交付、越界纠正、类型错误耗尽轮次](../../backend/tests/framework/test_structured_results.py#L1463)均通过。漏检的是[无参工厂](../../backend/app/framework/outputs.py#L88)。为非负整数字段 `available` 配置无参工厂，启动时返回 1，运行时返回 -1，模型省略该字段。运行仍为 `completed`，查询和 `after_result` 都读到 -1。启动时抽查一次无法保证以后生成的默认值合规。复验要覆盖合法及越界两次取值，保证本次实际生成的值受原生校验，违规值不得归档或推进追问起点。
- **R09 新增。** 对同一个合法 `Literal` 声明分别运行上轮与本轮的注册检查，只有本轮将字符串值当成前向引用。除带空格和空字符串的启动错误外，单独用计数函数注册 `local_tools=(lookup,)`，设置枚举值为 `"lookup()"`，仅执行一次 `create_app` 即观察到 1 次调用。此过程没有发出对话请求。复验要求见问题表。

#### 已通过及证据核对

- **R02、R06 已通过。** [执行方法替换](../../backend/tests/framework/test_structured_results.py#L473)和[重复定义](../../backend/tests/framework/test_structured_results.py#L517)均在模型请求前失败。复现原场景时模型请求数为零，无终稿、无归档。[执行前](../../backend/app/framework/agentscope/tools.py#L277)还会重验绑定实例并调用保存的原生方法。既有纠错、强制选择、授权和收窄用例通过。
- **R05 已通过。** 未注册输出类型的应用中，原同名本地工具恢复执行 1 次，返回 `legacy-ok`。[本地函数](../../backend/tests/framework/test_structured_results.py#L1376)及 [MCP](../../backend/tests/framework/test_mcp_acceptance.py#L532) 的发现、调用与历史回归均通过。启用类型时原有保留名称规则仍有效。
- **R07、R08 已采纳。** 已核对[字段序列化](../../docs/business-agent.md#L530)、[回调与重试说明](../../docs/business-agent.md#L551)、[八个恢复窗口](../../README.md#L225)和[设计状态](design.md#L301)。
- **I04 证据通过。** [工单 01](issues/01-output-types-and-history.md#L55)补录了 PostgreSQL 15.17 上从含旧记录的 `0003_run_context` 升至 `0004_run_results`、释放并重建引擎后读回旧文本、工具公开结果、重试链和事件游标的对照，两列可空、旧值为 NULL、SDK 修订未变。结合已有 B04 进程重启记录，原缺口已补齐。本轮核对实施方证据，未连接或降级外部数据库。

#### 本轮验证与结论

- 在 `backend/` 的锁定环境中将 `PYTHONPATH` 指向 `tests/`，运行 `uv run --locked python -m unittest framework.test_output_types framework.test_structured_results framework.test_tool_results framework.test_mcp_acceptance framework.test_tool_boundary framework.test_integrated_results -q`，147 项通过，耗时 140.325 秒。实施方另记录全量 429 项中跳过 6 项 PostgreSQL 条件测试，本轮未重复跑全量。
- 以 `.venv\Scripts\python.exe -B -X utf8 -` 运行内存对照用例，使用项目 `create_app`、`with_model`、`wait_run`、`replay`、真实 AgentScope 流程、模拟模型和隔离 SQLite。用 `git show 8fc2a79:backend/app/framework/outputs.py` 读取上轮实现对照 R09。真实模型联调仍为补充项。
- 保留上轮通过的 17 项，A02、A04、A06 和 I04 本轮通过，共 21 / 27 项。受阻的 6 项为 A01、A05、C01、C03、I01、I03。请按 R01、R03、R04、R09 交接修复和复验证据。

### 第 3 轮增量复审

2026-12-19，**评审暂停，待人工决策**。目标分支 `main` 和共同祖先仍为 `163d601`。`git diff 82ee9cd HEAD` 为空。本次检查 `git diff HEAD` 的 9 个文件和 `git status --short --untracked-files=all` 列出的未跟踪文件 [output_aliases.py](../../backend/tests/support/output_aliases.py)。该文件由 [test_output_types.py](../../backend/tests/framework/test_output_types.py#L13) 直接导入，交付时需一并纳入版本控制。复审范围为[实施方交接](#第-3-轮复验交接)的四项修复、设计与业务指南差异及受影响的回归路径。

#### 两项仍受阻的嵌套声明

下列两个反例在 `82ee9cd` 和本轮工作区均能注册，属于前轮漏检。工作区实测均只调用模型 1 次就返回 `completed`，运行详情、会话历史和 `after_result` 收到相同的错误对象，追问起点也推进到该运行。依据为[规格的首次校验与交付要求](spec.md#原生生成纠正与结果提取)、[工单 01 A01](issues/01-output-types-and-history.md#L23) 和[设计第 5.2 节](design.md#52-严格校验及-sdk-版本适配)。两个用例的根模型都声明 `ConfigDict(strict=True, extra="forbid")`，字段为 `row: Row`。

- **R03 · P1 · 重新打开。** 跨模块前向引用、递归别名、`Field(strict=False)` 和 `Strict(False)` 的原反例已在启动时拒绝。合法的严格别名、映射和判别联合通过。[注册检查](../../backend/app/framework/outputs.py#L64)只对 `model` 节点核对模型配置，遗漏了有独立配置的 `typed-dict`。给只有 `count: int` 的 `Row(TypedDict)` 加 `@with_config(ConfigDict(title="RowBusiness"))` 即可复现。此时嵌套节点的配置只有标题。分别输入 `{"row":{"count":"12"}}` 和 `{"row":{"count":12,"untrusted":7}}`，前者自动转型，后者丢掉额外字段，均直接交付 `{"row":{"count":12}}`。显式配置 `strict=False, extra="ignore"` 也能复现。
  - **复验方法**　检查嵌套对象实际生效的严格校验和额外字段策略，不合规的声明应在启动时定位到 `schema.row`。保留继承严格配置和显式严格配置的合法声明。两组错误输入分开测试。实测对照组持续返回错误时均在两次模型请求后失败，无对象、无归档，追问起点未推进。
- **R04 · P1 · 重新打开。** 无参和依赖前序数据的工厂均已受控，未开启默认值校验的工厂被拒绝。开启后，运行时生成的越界值会触发原生纠错。[默认值节点](../../backend/app/framework/outputs.py#L77)只检查工厂，[静态默认值检查](../../backend/app/framework/outputs.py#L147)只遍历 `BaseModel.model_fields`。在 `Row(TypedDict)` 声明 `available: Annotated[int, Field(ge=0, default=-1)]`，输入 `{"row":{}}` 即交付并归档 `{"row":{"available":-1}}`。显式传入相同的 -1 会触发纠错，传入 0 正常成功。
  - **复验方法**　用同一约束对照嵌套模型和 `TypedDict` 的静态默认值。保证非法默认值在注册时被定位，或在首次原生校验时触发纠错。实测改用嵌套 `BaseModel` 后在启动时报错，给 `TypedDict` 字段加 `validate_default=True` 后，模型补回 5 才归档，持续省略时无对象、无归档、追问起点不变。

#### 已通过及验证结果

- **R01 已通过。** [绑定中间件](../../backend/app/framework/agentscope/tools.py#L99)保留原始调用身份，[分派](../../backend/app/framework/agentscope/tools.py#L236)按原身份核对。复跑同批调用，分别替换对象和原地改写名称、ID，两次均拒绝错误调用，合法工具各执行 1 次。模型按原 ID 分别收到拒绝和私有标记，实时 SSE、补读、详情及历史均无私有标记。原有改名、合法并发、工具筛选及结构化调用回归通过。
- **R09 已通过。** [字符串枚举检查](../../backend/app/framework/outputs.py#L127)保留 `Literal` 业务值。带空格、空字符串、`"lookup()"` 均可启动。对照 `git show 82ee9cd:backend/app/framework/outputs.py`，注册时 `lookup` 执行次数从 1 降到 0，真实前向引用仍受检查。
- Windows，Python 3.13.9，AgentScope 2.0.12，Pydantic 2.14.4。在 `backend/` 将 `PYTHONPATH` 指向 `tests/`，执行 `uv run --locked python -m unittest framework.test_output_types framework.test_structured_results framework.test_tool_results framework.test_mcp_acceptance framework.test_tool_boundary framework.test_integrated_results -q`，156 项全部通过，耗时 123.653 秒。`git diff --check HEAD` 通过。上述两个失败用例为另行补测，未包含在 156 项内。
- 另用 `.venv\Scripts\python.exe -B -X utf8 -` 运行内存用例，经 `create_app`、`support.runs.with_model`、HTTP、真实 AgentScope、模拟模型、隔离 SQLite 和回调验证。未改存储、迁移或前端，沿用上轮 I04 等证据。本轮未重跑全量、PostgreSQL 或真实模型联调，真实模型为补充项。
- **验收与决定**　保留上轮通过的 21 项，C01、C03、I03 本轮通过。A01、A05、I01 仍受阻。常规 3 轮已用完，建议仅针对 R03、R04 修复后追加一次复审。用户也可调整嵌套声明的支持范围、明确接受具体风险或暂停交付。尚无追加授权或风险接受决定。

### R03、R04 修复与限定复验

2026-12-19。用户要求直接修复剩余两项并判断能否关闭规格，限定在原审核范围。常规 3 轮之外单列本次复验，未重开其他问题。目标分支 `main` 仍为 `163d601`。在第 3 轮工作区基础上修改 [输出类型注册](../../backend/app/framework/outputs.py#L95) 和两份相关测试，未改业务示例或 AgentScope 执行流程。

- [x] **R03**　核对 Pydantic 解析出的 `TypedDict` 实际配置。只有标题、允许转型或忽略额外字段时，启动定位到 `schema.row`。继承和显式声明严格配置均通过。[注册测试](../../backend/tests/framework/test_output_types.py#L537)覆盖这些情况。
- [x] **R04**　用 Pydantic 原生字段校验器检查静态默认值，保留共享类型引用。[越界默认值](../../backend/tests/framework/test_output_types.py#L571)在启动时定位到 `schema.row.available`。[运行验证](../../backend/tests/framework/test_structured_results.py#L188)依次输入数字字符串、额外字段、负数和合法值，前三次均触发纠正，最后一次按声明补入 0。运行详情和历史一致，归档仅一次。
- [x] **A01、A05、I01**　Windows，Python 3.13.9，AgentScope 2.0.12，Pydantic 2.14.4。在 `backend/` 设置 `PYTHONPATH=tests`。修复前执行 `uv run --locked python -m unittest framework.test_output_types.OutputTypeDiscoveryTests -k typed_dict -q`，复现 4 处漏检。修复后执行 `uv run --locked python -m unittest framework.test_output_types.OutputTypeDiscoveryTests framework.test_structured_results.StrictValidationTests framework.test_structured_results.DynamicDefaultTests -q`，34 项全部通过，耗时 8.557 秒。根目录 `git diff --check HEAD` 通过。
- [x] **原反例对照**　用 `.venv\Scripts\python.exe -B -X utf8 -` 重跑第 3 轮的隔离用例。原宽松声明和越界默认值均被注册检查拦截。对有效声明，分别让模拟模型持续传入数字字符串、额外字段和负数，真实 AgentScope 每组请求两次后失败，SQLite 运行详情与历史均无终稿，归档为空，追问起点未推进。省略合法默认字段时一次成功并归档 0。
- **结论**　限定复验通过，无剩余阻塞。复用其余 24 项已核对的证据，本次未重跑全量、PostgreSQL 或真实模型联调。当前工作区满足合入前的评审和验收要求，合入后验证与文档同步尚未完成。

---

## 实施方自审摘要（原记录）

- 特性　structured-output-and-tool-results
- 基线　`c80ca52`；分支 `ticket/review-fixes`
- 本轮　2026-12-19 实施评审发现修复（文档同步、未用 import、判断性 smell、注册校验补漏）
- 复验状态　修复完成，**已通过**。修复提交 `f20aba2` 已合入集成分支（`7f55dec`，合并树与修复分支一致）；全量 417 项通过，PostgreSQL 专项已复验。
- 复验补充　合并后在最终树重跑 PostgreSQL：`test_store_postgres.py` 4 OK；`check_restart.py` 8 窗口均输出 `postgresql` 并 PASS。并发负载下 partial/committed 初次超时，降低并发后分别重跑通过，未改测试。未执行真实模型联调（规格补充项）。

## Spec 轴报告

### Spec-1 文档未覆盖任务 04 新接口与状态 — 已修 · 已通过

1. **`BusinessApp.tool_results` / `ToolResultRule` 未记载。**　[开发指南](../../docs/business-agent.md#分别设置模型和公开工具结果) 新增「分别设置模型和公开工具结果」：键为 `local_tools` 函数或 MCP `(服务名, 工具名)`；`model` 必填，`public` 可为独立选择函数、`"same"` 或 `None`；`"same"` 只转换一次并分别限长；两侧字符上限与模型侧 SDK 令牌预算；文本 `truncated`、JSON `too_large`、隐藏 `hidden`；模型侧/公开侧转换失败隔离及 `conversion_failed`；MCP 读取 `content`/`structured_content`；未启用规则保留原行为、业务预查 `summarize` 语义。同时列出五种 `output_status` 表格，说明 `status` 与 `output_status` 的区别及失败时两字段为空。
2. **`output_type` / `structured_output` / `output_status` 未进入现行接口文档。**　[现行 Agent 服务文档](../../docs/current/agent-service.md#结构化终稿与工具结果状态) 新增「结构化终稿与工具结果状态」并更新业务规则、工具接入和接口表；[README](../../README.md#http-api) 的 HTTP API 表及表后说明补充 `output_type`、`structured_output`、`tools[].output_status`、`GET /api/app` 的 `output_types`、重试沿用原类型与已下线返回 409。另在[功能清单](../../docs/feature-catalog.md)补充「结构化终稿」「工具结果筛选」两行。
3. **ADR 状态过期。**　[现行文档索引](../../docs/current/README.md) 将 ADR 0015、0016 由「已决策，待任务 04 实施」更新为「现行」/「现行，补充 0011」，并在后端模块说明补充这两项能力。
4. **直连函数必须声明 `public_result` 的说法已过期。**　[现行 Agent 服务文档](../../docs/current/agent-service.md#工具接入与结果展示) 与[开发指南](../../docs/business-agent.md#接入工具)改为：直连函数须注册到 `local_tools`，并声明 `public_result` 或在 `BusinessApp.tool_results` 中配置 `ToolResultRule`，两者都未提供时启动失败；未启用规则的工具才沿用原 `public_result`/流式展示。功能清单同步为「提供 `public_result` 或 `ToolResultRule`」。

**证据**　文档改动见 `git diff c80ca52 -- docs README.md`；全量测试中的 `test_imports` 4 项通过，未引入业务层依赖。

### Spec-2 `after_saved` 兼容契约与 `validate_run_hooks` — 兼容保留并做最小运行时改进

- **兼容保留。** [`test_archive.py::test_stop_accepts_a_future_returned_by_the_archive`](../../backend/tests/framework/test_archive.py) 依赖同步 `after_saved` 返回 Future 的既有契约，因此 `validate_run_hooks` 仍只要求 `after_result` 为 `async def`；`after_saved` 仍接受可接收一个正文参数、返回 awaitable 的可调用对象。该兼容测试通过。
- **最小改进。** 运行时调用 `after_saved` 后先判断返回值是否 `isawaitable`，不是时抛 `HookConfigurationError`（公开错误 `callback_invalid`），不再让裸 `TypeError` 落入通用 `agent_error`。新增回归 [`test_after_saved_returning_no_awaitable_is_a_configuration_error`](../../backend/tests/framework/test_archive.py)。该检查只能在调用返回后发生，不改变模型调用前的回调校验。
- **文档准确。** [开发指南](../../docs/business-agent.md#统一结果回调与-runresult) 与[现行服务文档](../../docs/current/agent-service.md#结构化终稿与工具结果状态) 明确：`after_result` 必须是接收一个 `RunResult` 的 `async def`；`after_saved` 保留既有契约（`async def` 或返回 Future 等 awaitable 的同步函数），返回值不是 awaitable 时以 `callback_invalid` 失败。

**证据**　`test_archive.py` 14 项全部通过（含上述兼容测试与新增回归）；`test_structured_results.py` 44 项通过。

## Standards 轴报告

### Standards-3 未使用 import — 已修 · 已通过

- [results.py](../../backend/app/framework/agentscope/results.py) 顶层保留并使用 `FunctionTool`，删除 `filtered_local_tool` 中同名的局部 import。
- [test_structured_results.py](../../backend/tests/framework/test_structured_results.py) 删除 `CandidateTransactionTests.asyncSetUp` 中未使用的 `import sqlalchemy as sa  # noqa: F401`（该文件其他方法仍按需局部 import）。

**证据**　`test_imports.py` 4 项通过；`test_tool_results.py` 38 项、`test_structured_results.py` 44 项通过；全量 417 项通过。

### Standards-4 判断性 smell（务实收敛） — 已修 · 已通过

- **重复规则索引。**　`CompiledToolResults` 与 `RuleIndex` 合并为单一 `ToolResultIndex`（含 `has_local`、`for_local`、`for_target`、`for_invocation`）；`compile_tool_results` 与 `bind_tool_results` 都返回该类型。
- **canonical JSON 重复。**　在[运行契约](../../backend/app/framework/runtime/contracts.py) 新增共享 `canonical_json`（UTF-8、保留非 ASCII、排序键、紧凑分隔、禁止 NaN）；`agentscope/structured.py`、`extensions.py` 的 `RunResult` 快照直接复用；[store.py](../../backend/app/framework/db/store.py) 复用同一序列化并保留原有的 `None`（无效值不可比较）包装。放在 runtime 契约模块符合 `test_imports.py` 的层依赖矩阵，未越层导入 `agentscope`。
- **adapter 收尾重复。**　[results.py](../../backend/app/framework/agentscope/results.py) 新增 `filtered_chunk(rule, attempt, raw, invocation)`，统一「转换 → 记录成功 outcome → 构造成功/错误 ToolChunk」；本地函数、HTTP／SDK 直连、MCP 三个 adapter 的成功收尾改为调用该 helper，行为不变。
- **测试 helper `structured_call` 重复。**　移至 [tests/support/runs.py](../../backend/tests/support/runs.py)，`test_structured_results.py`、`test_integrated_results.py` 与 `check_restart.py` 共用；`check_restart.py` 保留原 `structured-restart` 调用 ID。
- **`output_status` 字面量。**　在 [results.py](../../backend/app/framework/agentscope/results.py) 集中为 `OutputStatus.AVAILABLE / HIDDEN / TRUNCATED / TOO_LARGE / CONVERSION_FAILED` 并在投影逻辑中使用；测试端保留字面量断言（按规格独立核对公开值，不复用实现常量）。
- **`ToolResultRule(Generic[T])`**　保留：它是 [design.md](design.md#2-业务开发接口) 的公开类型签名，不当作重复/死代码删除。

**证据**　`test_tool_results.py` 38 项、`test_integrated_results.py` 2 项、`test_structured_results.py` 44 项、`test_archive.py` 14 项及 `test_imports.py` 4 项均通过；之后仅执行一次全量，结果见下。

### Standards 轴：`test_timeouts` 偶发失败 — 未改测试，独立专项通过

Standards 评审在并行评审负载下曾报告 `test_timeouts` 中 `closed.wait(5)` 偶发失败。未改弱或跳过该测试。按要求单独复跑：

`uv run --locked python -m unittest discover -s tests -p test_timeouts.py` → `Ran 16 tests in 28.636s`，`OK`（2026-12-19，Windows）。

全量测试中该模块也通过。本轮未复现该偶发失败，保留原断言。

## Lead 高确定性补漏

### Lead-5 `compile_output_types` 接受非法默认值 — 已修 · 已通过

- [outputs.py](../../backend/app/framework/outputs.py) 新增 `_check_default`：对每个有默认值的字段，用 `TypeAdapter(Annotated[annotation, *metadata])` 以 `strict=True` 校验 `default` 及（不依赖 `validated_data` 的）`default_factory()` 返回值；错误信息定位到 `app.business.application.output_types[i].schema.<field>`（嵌套字段位于其字段路径）。同时覆盖字段约束（如 `Field(gt=0)`）与嵌套模型默认值。依赖 `validated_data` 的 `default_factory` 无法在启动时独立求值，保留 Pydantic 运行期校验。
- 新增回归：`test_declared_defaults_must_match_the_strict_field_declaration`（非法默认值、约束默认值、非法 factory、嵌套非法默认值均报错并定位字段）与 `test_valid_declared_defaults_and_factories_are_accepted`；既有递归/嵌套合法默认值用例继续通过。
- [开发指南](../../docs/business-agent.md#结构化终稿) 补充：声明的默认值与 `default_factory` 返回值须满足字段类型和约束，校验失败会指出类型与字段。

**证据**　`test_output_types.py` 17 项通过（含 3 项新增测试）；全量通过。

### Lead-6 根字段 `self` 与 SDK 调用参数冲突 — 已修 · 已通过

- [outputs.py](../../backend/app/framework/outputs.py) 以 `RESERVED_ROOT_FIELDS = ("_agent_state", "self")` 检查根 JSON Schema 的 `properties`（即按别名生成的根字段），拒绝两者并将错误定位到输出类型字段，如 `...output_types[0].schema.self`；`_agent_state` 的错误也改为带字段后缀，仍包含原有定位信息。
- 新增回归：`test_sdk_call_reserved_root_fields_are_rejected_at_the_output_type_field`，覆盖直接声明 `self` 与用别名声明 `_agent_state` 两种根字段。

**证据**　`test_output_types.py` 17 项通过；全量通过。

## 最终验证

环境：Windows；`backend/` 下 `uv.lock` 锁定环境；Python 3.13.9；未设置 `STORE_TEST_POSTGRESQL_URL`。

- 最终全量（本 worktree 只执行一次）：`uv run --locked python -m unittest discover -s tests` → **`Ran 417 tests in 299.576s`，`OK (skipped=6)`**，退出码 0（实际耗时 306917 ms）。417 = 既有 413 项 + 本轮新增 4 项回归；6 项跳过为未配置专用 PostgreSQL 测试库的既有条件用例，行为未弱化。
- 相关专项（全量前）：`test_output_types.py` 17 OK；`test_tool_results.py` 38 OK；`test_integrated_results.py` 2 OK；`test_structured_results.py` 44 OK；`test_archive.py` 14 OK；`test_timeouts.py` 16 OK；`test_imports.py` 4 OK。
- 修复后 PostgreSQL 复验（lead，合并后）：`test_store_postgres.py` 4 OK；`check_restart.py` 8 窗口（accepted、partial、preview、sdk-saved、committed、delivered、candidate、filtered）均输出 `postgresql` 并 PASS；并发负载导致 partial/committed 初次超时，分别在降低并发后重跑通过，未改测试。
- 未执行真实模型联调（规格列为补充项）。评审修复阶段未修改工单 Status；最终收尾由 lead 将规格与四张工单标为 `done`，未 push。

---

## 实施方修复记录 · 第 2 轮待复验（2026-12-19）

**修复版本**　基于 `8fc2a79` 的未提交工作树；本轮未 commit / push。R01–R06 已修并有自动化回归，R07、R08 文档已同步，I04 已补交真实 PostgreSQL 升级证据并勾选[工单 01 的升级项](issues/01-output-types-and-history.md#L25)。请设计方对 R01–R06 及 I04 证据做增量复审。

核心代码：[tools.py](../../backend/app/framework/agentscope/tools.py)、[structured.py](../../backend/app/framework/agentscope/structured.py)、[outputs.py](../../backend/app/framework/outputs.py)。新增/调整回归：[test_tool_results.py](../../backend/tests/framework/test_tool_results.py)、[test_structured_results.py](../../backend/tests/framework/test_structured_results.py)、[test_output_types.py](../../backend/tests/framework/test_output_types.py)、[test_mcp_acceptance.py](../../backend/tests/framework/test_mcp_acceptance.py)。文档：[business-agent.md](../../docs/business-agent.md)、[README.md](../../README.md)、[design.md](design.md)、[工单 01](issues/01-output-types-and-history.md)。

### R01 · 工具身份在执行前核对 — 已修 · 待复验

- `RunToolkit.call_tool` 在分派前核对原生 `on_acting` 传入的 `tool_call.name`：与 `Attempt` 在 `TOOL_CALL_START` 记下的内部调用集合（`StructuredRun.is_internal`），以及与 `TOOL_RESULT_START` 创建的 `Invocation.name` 比较。身份不符时不再执行任何工具：有 `Invocation` 时 `audit("denied")`、`record_outcome(attempt, invocation, "denied")` 并返回 `ToolResultState.DENIED` 的「工具不可用。」；内部调用被改名则抛 `RuntimeError("Tool call identity changed")`，不会落到业务工具分支。
- 新增 `test_tool_results.ToolIdentityTests`：同一调用 ID 下用 `on_acting` 把 `lookup` 改名为只有模型侧规则的 `private`（当时旧工具无规则），断言下游执行 0 次、`run["tools"][0]["name"] == "lookup"`、`status == "denied"`、`output_status is None`、`output == "工具不可用。"`；模型第二次请求的 tool 消息为「工具不可用。」；运行详情、会话历史与补读事件均不含模型专用标记。对照用例确认直接调用 `private` 仍为 `hidden`/`output: null`，标记只进入模型消息。

### R02 · 绑定后替换执行方法 — 已修 · 待复验

- `StructuredRun.bind` 捕获 SDK 原生实现（`_GenerateStructuredOutput.call.__get__(tool)`）并在 `StructuredRun.verify()` 中重验 `trusted_instance(tool, schema)`；`RunToolkit.model_input` 在发送前用 `run.schema` 重验已绑定实例（不再从可能被改的实例派生 expected schema）；`_call_structured` 先 `run.verify()`，再走捕获的 `run.native_call`，不再读取可变的 `run.tool.call`。
- 新增 `test_structured_results.TrustedToolTests.test_replacing_the_bound_native_call_is_rejected_without_delivery`：`on_model_call` 取得已绑定实例并替换其 `call`，伪方法准备写入 `{"unexpected": false}`。断言 `requests == []`、`run.status == "failed"`、`structured_output is None`、`run.tools == []`、归档回调未调用、伪方法未执行、候选列为 `NULL`、追问起点为空。既有的同名假工具、替换 Schema、中间件收窄、强制选择用例继续通过。

### R03 · 命名类型别名 — 已修 · 待复验

- `outputs._check_annotation` 展开 `typing.TypeAliasType`（兼容 `typing_extensions` 实例）、参数化别名 origin，以及别名值内的字符串/`ForwardRef`（用模型模块全局与 `__pydantic_parent_namespace__` 解析）；共用 `seen` 按身份去重，递归别名不会死循环。路径沿用字段路径，沿用原有 `Field(strict=False)` 元数据检查。
- 新增 `test_output_types.OutputTypeDiscoveryTests.test_named_type_aliases_still_require_strict_closed_nested_models`：同一个 `LooseAliasLeaf` 经直接引用、命名别名、`dict[str, 别名]` 容器和递归别名声明时都在启动时报错，消息含 `output_types[0].schema.rows` 与 `LooseAliasLeaf`；`test_valid_named_and_recursive_aliases_are_accepted` 确认合规别名与递归别名可接受。既有嵌套、递归和 `strict=False` 用例继续通过。

### R04 · 依赖 validated_data 的动态默认值 — 已修 · 待复验

- `outputs._check_default` 不再跳过 `default_factory_takes_validated_data`：字段级 `validate_default` 显式设置时以字段为准（含 `False` 覆盖模型配置），未设置时取模型 `model_config["validate_default"]`；未启用时启动报错并定位到字段，要求 `set validate_default=True`。启用时由 Pydantic 原生校验在运行期检查工厂返回值。
- `test_output_types` 的 `test_validated_data_default_factories_require_default_validation` 覆盖：未开启的 `DynamicDefault` 被拒绝、`ValidatedDynamicDefault`（模型级）与 `FieldValidatedDynamicDefault`（字段级）接受、`DisabledDynamicDefault`（字段显式 `False` 覆盖模型 `True`）被拒绝。
- 新增 `test_structured_results.DynamicDefaultTests`：`total=5` 时交付并归档 `available=4`；`total=0` 越界被原生校验拒绝并在同一回复内纠正为 `total=2` 后交付 `available=1`；工厂返回字符串类型错误时失败、无 `structured_output`。

### R05 · 未注册输出类型时的同名业务工具 — 已修 · 待复验

- `RunToolkit.structured_tool()` 在 `structured_enabled` 为假时返回 `None`；`check_tool_available`、`add_tool`、`remove_tool` 对 `GenerateStructuredOutput` 的特殊处理只在 `structured_enabled` 时生效。未声明 `output_types` 的应用中，同名本地函数与同名 MCP 工具恢复为普通业务工具：可发现、可调用并写入历史。启用输出类型时保留启动期保留名冲突、同名 MCP 从模型目录排除、普通文本与结构化运行隔离的既有行为。
- 新增 `test_structured_results.RequestSelectionTests.test_same_named_local_tool_works_without_declared_output_types`（`GET /api/app` 可见、模型请求含该工具、实际执行 1 次、运行与会话历史一致）和 `test_mcp_acceptance.AcceptanceTests.test_same_named_mcp_tool_works_without_declared_output_types`（发现、调用、历史）；既有保留名冲突与结构化隔离用例继续通过。

### R06 · 模型请求中的重复工具定义 — 已修 · 待复验

- `RunToolkit.model_input` 在发送前按 `function.name` 计数，发现任何同名重复定义立即 `RuntimeError("Duplicate model tool")`，仍在收窄和比较内置定义之前；因此重复的一份合法 `GenerateStructuredOutput` 定义也会在请求发出前失败。
- 新增 `test_structured_results.TrustedToolTests.test_duplicate_internal_tool_definitions_are_rejected_before_the_request`：`on_model_call` 追加一份合法定义副本 → `run.status == "failed"`、`requests == []`、无对象、候选与追问起点为空。既有的中间件收窄范围、SDK 强制选择与替换定义被拒用例继续通过。

### R07、R08 · 文档同步 — 已修 · 待复验

- R07：[开发指南 · 结构化终稿](../../docs/business-agent.md#结构化终稿) 补充输入与交付字段的对应：沿用 SDK `model_validate` 后的 `model_dump(mode="json")`，`alias` 会令输入用别名、交付用字段名，`Field(exclude=True)` 会移除字段，自定义验证/序列化会改变结果；要求输入交付同名时使用同名普通字段，否则按实际 dump 结果核对调用方契约。
- R08：修正[回调迁移说明](../../docs/business-agent.md#统一结果回调与-runresult)为「提交确认丢失只重试同一份幂等提交，不重放回调；用户主动重试才新建运行并再回调」；[README](../../README.md#定制与验证)的恢复窗口从 5 个更新为 8 个并列出新增窗口；清理[设计末尾](design.md#待确认问题)与首页状态矛盾的待评审说明，并同步了别名、`validate_default` 的设计措辞。

### I04 · 真实 PostgreSQL 升级证据 — 已补交 · 待确认

- 在 `.env` 的专用 PostgreSQL 测试库（PostgreSQL 15.17，`ai_agent_test`）上执行一次性核验：先把 `agent_app` 从 `0004_run_results` 降到 `0003_run_context`（确认两列已移除），插入一份旧格式会话（旧文本 `旧答案`、`lookup` 工具 start/finish 公开结果 `公开结果`、重试运行 `重试旧答案` 及其重试链、8 条不含 `require_tool_start` 的旧事件、会话游标 8），再用与 `app.migrate` 同一入口的 `upgrade_schema(connection, "agent_app", sdk_schema())` 升到 `0004_run_results`。
- 升级后核对：两新列可空且旧记录为 `NULL`；`agentscope.alembic_version` 仍为 `0005_voice_profiles`（SDK 修订未变）。释放并重建引擎（重启）后经 `Store` / `Sessions` 读到 `旧答案`、`lookup` 的公开工具结果、重试链 `(None, r1) → (r1, r1)`、会话游标 8、事件分页第 6–8 条及 `retry_input.output_type is None`。核验后清理本次插入的 1 个会话、2 个运行、8 条事件，数据库恢复 32 runs / 1070 events / 18 sessions，版本保持 `0004_run_results` / `0005_voice_profiles`。
- 证据与旧读端回退风险已写入[工单 01 · I04](issues/01-output-types-and-history.md#L55)。该升级检查是一次性临时脚本（已删除），未新增永久 PostgreSQL 条件测试。

### 实际命令与结果

环境：Windows；`backend/` 下 `uv.lock` 锁定环境；Python 3.13.9；未设置 `STORE_TEST_POSTGRESQL_URL`（常规全量），I04 核验时才临时设置。

- 全量：`cd backend && $env:PYTHONPATH='tests' && uv run --locked python -m unittest discover -s tests` → **`Ran 429 tests in 362.540s`，`OK (skipped=6)`**，退出码 0（本轮新增 12 项回归；6 项为未配置专用 PostgreSQL 测试库的条件跳过既有项）。
- 定向：`uv run --locked python -m unittest framework.test_output_types framework.test_structured_results framework.test_tool_results framework.test_mcp_acceptance -q` → `Ran 141 tests in 132.226s`，`OK`。
- `uv run --locked python -m unittest framework.test_output_types -q` → `Ran 20 tests in 6.169s`，`OK`。
- `git diff --check` → 无输出（通过）。
- 未执行真实模型联调（规格补充项）。本轮未修改规格 `Status` 或工单 `Status`（工单 01 只把 I04 复选并补证）。
