# MVP 任务 06 · 上下文管理与本地 Skill 设计

[MVP 规格已关闭](spec.md) · [评审记录](review.md) · [按用户意图发现能力](../capability-discovery/design.md)

## 模块与接口

### 1. 设计依据与改动范围

任务 04 已合入主线。以[现行运行契约](../../docs/current/agent-service.md#结构化终稿与工具结果状态)和[任务 04 最终设计](../structured-output-and-tool-results/design.md)第 2、4、5、6 节为基线。任务 06 保留对话 API、事件游标、结构化终稿、工具结果两侧筛选和成功起点，在模型请求、成功状态与现场交付三个位置扩展。无须前端改动或新的常驻服务。

#### 1.1 已确认决策核对

| 已确认的内容 | 对照规格和 ADR 的结果 | 设计落点 |
| --- | --- | --- |
| Q1、Q2 默认 1M，优先让长调查继续 | 决策 1–2 和 [ADR 0017](../../docs/adr/0017-context-window-and-retention.md) 一致。单次工具限长无法约束总输入。SDK 在业务中间件装配完整请求前就可能发起压缩，摘要也可能超限 | 第 3、6 节。业务与摘要请求都做预检，分批整理，必要内容确实放不下才报容量错误 |
| Q3、Q4、Q7 用户要求自动延续，少数值须精确 | 决策 3 无遗漏。[ADR 0012](../../docs/adr/0012-system-prompt-ownership.md) 的本次业务要求和预查数据仍只在本次有效 | 第 2、4、6 节。默认助手零声明，业务按来源指定原值 |
| Q8 加入 M06-17 | 相比原四项能力新增，决策 4 与 ADR 0017 已承接。现有受理授权无法单独判断同一次运行中的撤权 | 第 2.3、4、6.4 节。携带本次复核能力，引用仅用于定位 |
| Q5、Q6、Q9 完整目录、动态维护、按需阅读 | 决策 5 和 [ADR 0018](../../docs/adr/0018-local-skills-per-run.md) 一致。原生 `SkillViewer` 按名返回主说明符合预期。单靠运行开始时解析主说明无法固定稍后才读取的文件 | 第 5、7 节。固定文件版本，额外资料按需取，现场可用 `docker-compose.yaml` |
| Q10–Q14 二进制资源、整包脚本授权、后端 Python 和随包依赖 | 原规划中的只读限制已由决策 5–7 和 ADR 0018 更新。受信脚本共用容器，隔离不受信代码仍在范围外 | 第 7、8 节。复用 [ADR 0016](../../docs/adr/0016-tool-result-visibility.md) 的结果规则，新增单包制作命令 |
| 后续调整，首轮目录与能力发现 | [ADR 0020](../../docs/adr/0020-intent-based-capability-discovery.md) 修订 ADR 0012 的第五段和 ADR 0018 的索引可见时机，补充 ADR 0017 的窗口计量 | 第 5.2、6.2、7.1、9.1 节。按任务筛选后再估算和发送，新增验收见[能力发现规格](../capability-discovery/spec.md#验收清单) |

未发现仍需裁决的范围冲突。按[术语表](../../docs/GLOSSARY.md)区分业务记录的**证据引用**和定位已卸载片段的**回读引用**。前者可以是量测记录编号，后者由模板签发，二者都不能替代访问授权。任务 05 的身份和历史访问体系不作为前置条件。

#### 1.2 模块归属与依赖方向

下文 `F/` 表示 `backend/app/framework/`。模块（Module）按一次运行中的职责划分，接口（Interface）同时约定调用顺序、错误和可见范围。

| 改动位置 | 职责及依赖 |
| --- | --- |
| `backend/app/bootstrap.py`、`F/config/settings.py`、`F/config/paths.py` | 在装配点合并生成参数、校验窗口和业务声明，绑定本应用的存储、读取权限和 Skill 根目录。`config` 仅解析值，应用实例之间不共享可变注册项 |
| `backend/app/extensions.py`、`F/extensions.py`、`F/outputs.py` | 导出第 2 节声明，编译输出类型和字段路径。业务只通过 `app.extensions` 接入。输出类型校验继续复用任务 04 的编译过程 |
| `F/api/runs.py` → `F/runtime/{runs,contracts,errors}.py` | 创建和重试时绑定本次授权，传递执行参数和成功候选，统一安全错误。`runtime` 只依赖标准库和自身，契约只用普通数据类型 |
| `F/db/{schema,store,sqlite,permissions}.py`、`F/db/alembic/versions/` | 读指定起点，按范围读私有片段，成功事务提交、墓碑和分批清理。只依赖运行契约、错误和配置，不解释 SDK 消息 |
| `F/agentscope/{service,agent,events,model,prompt,structured,tools,results}.py` | 在现有 `Attempt` 上按运行装配。保留 AgentScope 的队列、推理循环、中间件、工具调度、结构化生成与保存确认。维护受信工具实例、调用来源和事件边界 |
| 新增 `F/agentscope/context/{window,history,retention,offload}.py` | 分别负责输入预算、消息分组和摘要、精确字段与授权、SDK 卸载适配和范围读取。只通过 `runtime.contracts` 中的函数读取存储，不导入 `db` 或 API |
| 新增 `F/agentscope/skills/{catalog,resources,runner,bootstrap_script}.py` | 固定本次目录，按名查看、解析受限资源，运行受信子进程。`bootstrap_script.py` 为固定启动文件，只依赖标准库。包内代码仅在子进程执行。`F/tools/` 继续维护普通工具和 MCP 授权，不反向导入 AgentScope |
| `scripts/package_skill.py`、`scripts/package_sources.py`、`.env.example`、`compose.yaml`（保留默认配置）、`README.md`、`docs/business-agent.md` | 新增制包入口，复用依赖源解析，说明运行参数、开发契约和现场流程。模板发布仍按 [ADR 0014](../../docs/adr/0014-frontend-backend-images.md) 成对交付镜像 |

按 [ADR 0004](../../docs/adr/0004-business-code-ownership.md) 和 [ADR 0005](../../docs/adr/0005-business-agent-execution.md) 保留默认助手、业务中间件和 Agent 子类入口。生产代码不导入示例，不注册量测方法或业务数据。框架新目录留在现有依赖层，`backend/tests/framework/fast/test_imports.py` 沿任务 04 的允许方向检查，不增加跨层豁免。

### 2. 业务声明与运行接口

#### 2.1 保留字段的三个方案

1. **在来源上列出字段。** `ToolResultRule(retain=(Keep(...),), ...)` 和 `OutputType(retain=(Keep(...),), ...)` 复用一份声明。模型侧先选值，模板再按路径从同一份 JSON 取数。字段改名需同步修改路径。
2. **回调动态选行。** `retain(view, value) -> RetentionPlan` 根据本次数据返回行号和字段路径。能表达依赖行内容的筛选，业务每次都要处理缺失、空集合和重复键，运行时才知道声明是否合法。
3. **在值上标注。** 选择函数返回 `Keep("object")(reading)`，终稿用 `Annotated[Reading, Keep("object")]`。标注与值相邻，但同一语义需要解释两种载体，改变任务 04 的普通 JSON 返回约定，还要处理序列化别名与嵌套标记。

**采用方案 1。** 从接口深度（Depth）看，一份声明覆盖精确值、范围、来源、去重和恢复，普通助手没有额外入口。工具、脚本、终稿共用路径求值和恢复逻辑（Leverage）。变更集中在结果声明和提取模块（Locality）。需要动态筛选时，已有 `model(run, raw)` 可先生成小型关键记录集合。接缝（Seam）放在任务 04 完成模型侧筛选及限长之后、终稿经 `verified_structured` 确认之后。路径求值是纯计算，存储、权限和模型请求才需要适配器（Adapter）。

#### 2.2 声明与提取

以下为拟新增的 Python 接口，省略原字段。新字段仅限关键字，声明冻结，默认值兼容现有应用。

```python
Keep(*, scope: Literal["session", "object"], fields: tuple[str, ...],
     evidence: tuple[str, ...] = (), each: str | None = None)
ToolResultRule.retain: tuple[Keep, ...] = ()
OutputType.retain: tuple[Keep, ...] = ()

measurement = Keep(scope="object", each="/records",
                   fields=("/layer", "/offset", "/unit"), evidence=("/record_id",))
rule = ToolResultRule(model=select_records, public=show_details, retain=(measurement,))
report = OutputType(name="report", description="量测报告", schema=Report,
                    retain=(measurement, Keep(scope="session", fields=("/standard",))))
```

- 路径用 JSON Pointer，按最终 JSON 键名匹配，支持 `~0`、`~1` 和从零开始的数组下标。`each=None` 取根对象一次，`each=""` 遍历根数组，`each="/records"` 遍历指定数组。`fields` 和 `evidence` 相对于同一条记录，路径 `""` 可选当前节点。禁止通配符、负下标和追加下标。空数组产生零项。保留 JSON 类型和原值，包括合法的零、负数、空值及字符串编号。
- 启动检查作用域、非空字段集、语法、重复选择和已知终稿 Schema 中确定不存在的路径。动态字典和可选分支在得到实际值后校验。没有本次对象时对象级声明不适用。适用声明在**完整成功值**中找不到必保字段时报告 `retention_failed`，指出出错声明，日志不带数据。本次不发布新起点，不能用空值代替缺字段。需要支持缺值的业务可将结果规范为明确的 `null` 或空数组。
- 当前 `results.Projection(text, ok, public)` 中的 `ok` 只反映能否给模型正常反馈。截短文本仍可能是 `True`，超限 JSON 或模型侧转换失败则是 `False`。在 `results.project` 内增加 `model_complete` 和可空的只读 `model_value`。复用已有的冻结值，在字符与 token 限长均通过后才保留完整类型化值，`public="same"` 仍只转换一次。由限长函数显式报告截短，不靠搜索提示文本识别。
- 只有执行成功且 `model_complete` 为真的值才进入 `Keep`。截短文本最多卸载实际可见且带标记的部分，不能补回尾部。超限 JSON 提示、转换失败、公开专有值、原始值、预查、失败调用及纠错草稿均不取事实。未配规则的原有工具只允许卸载最终交给模型的安全内容，禁止序列化 SDK 元数据。
- 工具按模板 `invocation_id` 关联同次调用的记录，以调用顺序和行序号排序，避免并发完成顺序改变来源。终稿从确认的对象取值，包含默认值。原文在输入中已完整覆盖同一来源和路径时省略重复补充。新旧读数并存时带上时间和来源，按新指令解释旧记录。仅按同一来源、作用域、条目与路径去重，不按数值、同名字段或相似文本合并不同证据。业务应只标确需保留的少量值，大批明细用第 6.4 节回读。

#### 2.3 当前授权复核

```python
ReadTarget(*, session_id: str, run_id: str, origin_run_id: str,
           scope: Literal["session", "object"], context: dict | None,
           source: tuple[str, ...], ref: str | None,
           start: int | None, count: int | None)
type Recheck = Callable[[ReadTarget], Awaitable[bool]]
ContextPolicy.authorize: Callable[[Request, C | None], Awaitable[Recheck | None]]
AcceptedRun.recheck: Recheck | None = None
```

`ReadTarget` 为 `runtime.contracts` 中的只读元数据，经 `app.extensions` 导出。`origin_run_id` 指内容来源，`run_id` 指发起读取的本次尝试。`context` 是作用域核对所需的对象快照副本，`source` 取普通工具的 `("local", 注册名)`、MCP 的 `("mcp", 服务名, 定义名)`、脚本的 `("skill", 包名, 脚本相对名)`、终稿的 `("output", 输出类型名)` 或对话消息的 `("message", 消息标识)`。业务可捕获受理时确认的主体标识，在 `recheck(target)` 内查询现行权限。不得把 `Request`、凭据、回调或允许结果存入数据库、提示词、日志或重试参数。

1. 创建和重试仍分别执行 `ContextPolicy.snapshot/restore`、`authorize`。拒绝和服务异常沿用 403、503。允许原函数继续返回 `None`，新增返回值须可异步调用。沿 `Runs.accept/retry → dispatch → execute → AcceptedRun → Attempt` 仅在内存传递，重试重新取得。`Runs.execute` 按第 4.1 节核对本次授权对象和已存对象，不能把起点对象当作本次授权对象。
2. 无对象策略的默认助手沿用同一应用内可访问会话的边界，每次核对活动运行、会话、起点和来源。配置策略时，原受理授权仍支持普通追问和当前对象事实。要允许受保护内容的**卸载回读**，策略需返回可复核权限的函数。缺少函数时关闭受保护回读，部署文档说明如何启用，不用旧许可推测。提供函数后，恢复、补入、摘要、回读和实际发往模型前对受保护来源都复核。仅一次组装内相同目标可合并检查，不跨请求缓存。
3. 同时检查当前获准的数据来源。普通函数看本次注册身份对应的稳定名称，MCP 以服务和定义名解析当前 `Target` 并复核模型权限，脚本检查本次同名 Skill 和执行授权。规则只决定后续调用如何转换，旧值不重新执行旧函数。来源下线、权限收回或无法判定时，不把受限内容或其派生摘要补回。显式回读统一返回不可用。权限服务异常与明确拒绝在内部区分记录，停止和超时继续向外传播。

#### 2.4 Skill 的可选业务扩展

```python
SkillScripts(*, name: str)
type ToolKey = Callable | tuple[str, str] | SkillScripts
Run.read_skill_asset(*, skill: str, path: str) -> Awaitable[bytes]
ScriptReceipt(*, invocation_id: str, skill: str, script: str, status: str,
              model_complete: bool, output_status: str | None)
RunResult.script_receipts: tuple[ScriptReceipt, ...] = ()
```

- `BusinessApp.tool_results[SkillScripts(name="metrology")]` 可为整包提供任务 04 的 `ToolResultRule`。在现有 `ToolResultIndex` 中新增按包名的独立映射，保留原本地函数身份和 MCP 二元键。规则不授予执行权限。动态新增包没有专用规则时仍走第 7.3 节的默认筛选。
- `RunResult` 增加仅关键字、默认空元组的 `script_receipts`，文本和结构化运行的 `after_result` 均能取得本次不可变快照，旧 `after_saved` 仍只接收正文。`ScriptReceipt` 由 `app.extensions` 导出，只含模板确认的调用标识、包名、包内脚本名、执行状态、模型值完整性和公开展示状态。不附带参数、输出、凭据或真实路径。业务未指定必需脚本时不增加交付条件。
- `Run.read_skill_asset` 供受信业务工具按需读取本次已选包的资源，复用第 7.2 节检查。返回字节副本，失败只给受控原因，运行结束后失效。此方法不注册为模型工具，不返回文件句柄、真实路径或通用目录列表。脚本可直接使用本包相对资源。

## 数据结构

### 3. 模型窗口和部署配置

先按 [ADR 0013](../../docs/adr/0013-model-generation-parameters.md) 调用 `resolve_generation`，再执行 `resolve_window(environ, generation, context_config) -> Window`，最后创建模型。配置集中在根目录 `.env.example` 和部署说明，进程环境优先。`Window` 按应用冻结，模型、摘要和工具适配共用。

| 配置与记号 | 默认和校验 |
| --- | --- |
| `MODEL_CONTEXT_WINDOW`，W | **1,000,000 token**。正整数，传给 `EnvironmentModel` 的 `context_size`。由部署方核实端点容量，不按模型名猜测 |
| `MODEL_OUTPUT_RESERVE`，R | 未设时取 `max(M, min(8192, max(1, W // 8)))`，默认大窗口且无最大生成长度时为 8,192。显式值为正整数。要求 `M ≤ R < W` |
| `MODEL_COMPRESSION_TRIGGER_RATIO`，p | 未设沿用应用 `ContextConfig.trigger_ratio`，SDK 默认为 0.8。有限十进制数，`0 < p ≤ 0.9`。按 SDK 约束复核近期保留比例和提示缓冲比例均小于 p |
| `AGENT_SKILLS_DIR` | 未设置或留空关闭本地 Skill。相对路径从 `config.paths.ROOT` 解析，容器内使用绝对路径。显式目录须与可写工作区互不包含。挂载根不可读时不启用并记录原因，不能回退到工作目录扫描 |

M 取合并并映射后的 `max_tokens` 或 `max_completion_tokens`，缺省或显式取消仅在计算中记作 0。禁止把 R 补写到业务或摘要生成参数中。容量项留空同未设，非空非法输入、非正有效最大长度、比例冲突或窗口不足时启动失败，列出相关变量及冲突的 `ContextConfig` 字段。配置在业务代码提供的 Agent 副本上生效，不改原声明。可用输入 `B = W - R`，预计输入 `N ≥ ceil(B × p)` 时整理，`N ≤ B` 才允许发送。近期保留目标 `floor(B × reserve_ratio)` 是可调整的偏好，独立于 R。规格的 32,000、4,000、0.8 对应 B 为 28,000、触发点为 22,400。

### 4. 成功状态、分组和卸载数据

#### 4.1 沿成功起点恢复

`t_run.success_state` 仍是唯一追问快照。新增版本化外层，不增加另一条会话头指针。主线 `Store.execution` 只取 `base_run_id` 对应的状态，返回的 `context` 属于本次运行。任务 06 在同一读取事务中要求起点属于同一应用、同一可见会话且已成功，另取起点的 `business_context` 作为 `base_context`，随 `AcceptedRun` 在内部传递。无起点与起点存在但对象为空分开判断。有起点却查不到有效状态时报告存储错误。`AgentService` 先拆包再执行 `AgentState.model_validate`。外层不进入 SDK、HTTP、SSE 或业务回调。

| 位置 | 保存内容与不变量 |
| --- | --- |
| `version=1, sdk` | 版本和任务 04 的成功 `AgentState` 副本。剔除内部阅读、回读调用及返回块、临时注入和路径。保留业务工具配对、回复标识、已确认终稿及 SDK 继续运行所需的状态 |
| `history` | 以消息 ID、块位置及调用对映射来源、作用域和顺序。保存当前未装入 SDK 的其他对象的历史分组和各组摘要。每块只存一份。摘要保留其来源集合，混合来源受所有相关限制 |
| `facts` | 每组存 `scope, object_key, origin, item, fields, evidence`。`origin` 含原运行号、来源种类、业务目标、调用或终稿标识、取得时间。保存路径到原 JSON 值的映射，标明工具观测、已交付分析或待核信息。终稿通过结构校验不提升结论的可信度 |
| `refs` | 可从该起点到达的引用清单。每项包含不透明 `ref`、写入运行号、内容来源、作用域、对象键、单位、条目数或文本长度及原有截短标识。只存定位信息，不复制已卸载正文 |
| 仅 `Attempt` 内 | 本次授权、暂存事实、新卸载条目、已选 Skill、快照目录、内部调用表、脚本进程、调用回执和取消状态。候选只在本次可读。运行结束丢弃临时资源 |

- `object_key` 来自受理时 `ContextPolicy.snapshot` 的完整、类型严格的 JSON 值，在 `ContextPolicy` 的快照往返、`Store` 重试核对、`Runs.execute`、事实匹配与回读授权处统一用 `runtime.contracts.canonical_json` 比较 JSON 表达，区分 `true`、`1` 和 `"1"`。主线部分对象检查仍采用普通相等比较，需在这些边界补齐。未传对象单独成组，不能匹配其他对象。会话级标准只在本会话有效，业务显式声明为会话级的字段应可跨对象使用。引用默认随原消息所属对象，不能因其中某一字段是会话级就把整份记录放宽。
- 保留会话用户要求和按对象分组的证据。普通追问装入当前获准分组，未选分组随成功快照保留供切回。重试拷贝原问题**执行前**的分组和引用集合，成功后形成新分支。不得按时间、运行号大小或会话所有已完成行合并。例如 R1 成功取得 A，R2 取得 B，R3 取得 C。重试 R2 只继承 R1，新尝试产生的引用只在新分支可达。
- 旧版裸 `AgentState` 继续按任务 04 恢复，`facts/refs` 初始化为空。对原起点本次交付的对象用 `base_context` 约束。更早的混合记录不能一律归到起点对象，来源不明时不据此新增跨对象补充或回读授权。旧摘要中的工作区定位文本不转换为有效引用。保留旧公开记录，不从历史事件、旧工作区或筛选前值补造事实。未知封装版本或损坏起点明确报存储错误，禁止退回空会话或最近的 SDK 临时状态。

#### 4.2 分段存储及读写协议

选择应用私有表 `agent_app.t_context_fragment`，沿用现有 SQLAlchemy 元数据、`audit()`、`row_id` 和应用账号。原因是 SQLite 与 PostgreSQL 可用同一提交事务保存起点和卸载内容，重启后不依赖某个容器的文件路径。避免在每份成功快照中重复复制大量明细。代价是增加一张表、清理工作和磁盘用量。

| 列或索引 | 设计 |
| --- | --- |
| `session_id, run_id` | 非空内部行标识，所属会话和**实际写入片段**的运行。内容可能来自更早的消息，原始来源另由快照记录 |
| `ref` | `String(64)`，模板随机生成的不可猜标识，同一份内容共用一个。与文件名、工具调用 ID、证据编号相互独立 |
| `part_no, start_at, length` | 非负整数。数组按完整条目，一项一行。单个 JSON 对象作一个条目。文本按 Unicode 码点每 4,096 个一行，最后一行可短。空集合由清单长度和空首段明确表示 |
| `kind, payload` | `kind` 为 `text` 或 `json`。`payload` 为非空 Text，分别保存获准文本或单项严格 JSON，空集合用 `[]` 与 `length=0` 表示。结构化结果绝不按字符拆开 |
| 约束与查询 | 唯一键 `(session_id, run_id, ref, part_no)`，按会话和行 ID 建清理索引。只查覆盖所需范围的段，核对连续性、长度和类型，缺段不拼接 |

```python
# runtime.contracts，省略类型细节
ExecutionState(snapshot: dict, fragments: tuple[Fragment, ...])
Fragment(ref, part_no, start_at, length, kind, payload)
RunStore.read_fragments(current_run_id, owner_run_id, ref, first_part, last_part) -> Awaitable[tuple[Fragment, ...]]
AcceptedRun.read_fragments(owner_run_id, ref, first_part, last_part) -> Awaitable[tuple[Fragment, ...]]
RunStore.finish(rid, status, *, state=None, fragments=(), ...)
```

读取接口的段号范围闭合。`owner_run_id` 来自起点清单，由存储解析成内部 ID，`session_id` 和写入运行行标识由服务端绑定。`Executor.execute` 返回 `ExecutionState`，`Runs.execute` 将两部分传给 `finish`，同步更新执行器替身。`Runs` 通过 `AcceptedRun` 绑定只读函数，固定本次运行号。`Store` 复核应用、可见会话、活动运行、所属已成功写入运行及起点清单匹配。内存中的当次条目沿用同样的归属检查。`finish` 在已有锁和终态判定之后，仅当最终仍为 `completed` 时批量插入新段并写快照、推进 `context_head_run_id`。提交失败整体回滚，由原终态提交机制核对结果，不重新执行模型、工具或归档。会话逻辑删除立即阻断读取，`purge` 在运行行之前按现有批量策略清片段，保留墓碑供中断恢复。

#### 4.3 迁移与回退

1. 任务 06 的 `0005_context_fragments` 与任务 05 的 `0005_session_access` 都从 `0004_run_results` 分出。交付版本用 [`0006_context_fragments`](../../backend/app/framework/db/alembic/versions/0006_context_fragments.py) 合并两条路径。已有库仅执行缺失的迁移，保留原有数据。沿用启动校验和表与序列权限校验。
2. PostgreSQL 备份、停旧写者，走现有迁移锁与应用迁移入口。验证旧文本、纯对象、工具历史、重试和新片段往返。旧版本不能解析新成功快照，新旧写者不得混用。降级修订会丢片段，线上回退应停写并恢复匹配版本备份和镜像。
3. 任务 06 独立验收使用 SQLite 格式 3，合入任务 05 后的[当前格式为 5](../../backend/app/framework/db/sqlite.py)。同版本重启应恢复已提交状态。按 [ADR 0009](../../docs/adr/0009-agent-storage-selection.md) 保留不兼容的旧文件，按[升级说明](../../docs/first-deployment.md#登录与历史升级)备份并另选空工作区启动。

### 5. Skill 清单、离线包和运行副本

#### 5.1 现场布局

一个应用绑定一个只读根目录。以下示例含一个带脚本的量测包和一个只有主说明的诊断包。`release` 是部署方在该 Skill 下选择的目录名，省略时直接使用 `<name>/`。简单包可就地维护，涉及多个文件的上线和回退采用独立版本目录与一次清单切换。

```text
skills/
  enabled.json
  metrology/
    r1/                         # 留给回退
    r2/
      SKILL.md
      references/limits.md
      assets/report.xlsx
      scripts/offset.py
      scripts/offset.schema.json
      requirements.txt
      vendor/
      skill-package.json
  diagnosis/
    SKILL.md
```

```json
{
  "skills": [
    {"name": "metrology", "release": "r2", "allow_scripts": true},
    {"name": "diagnosis"}
  ]
}
```

- `skills` 为数组。每项只接受 `name`、可选 `release` 和严格布尔 `allow_scripts`，省略即关闭执行。名称和版本必须是合法单段，拒绝空白、绝对路径、分隔符、点段、盘符、设备名和同名或大小写折叠冲突。`SKILL.md` 的 front matter 须有与清单一致的非空字符串 `name` 和非空单行 `description`。不靠目录扫描自动启用，不将包内元数据当作授权。
- 空目录、无清单或无有效项均保持普通助手能力。清单无法解析、顶层无效或含歧义键时整份关闭，单项缺失、声明不符、重复名（所有冲突项）、快照失败或目录不安全仅排除相关项。记录应用、清单位置或条目序号、逻辑包名和原因码，不回传内部路径。执行依赖不完整时可保留有效说明，明确标识执行不可用。
- `references/`、`assets/` 是推荐目录，允许包内其他正常资料。`scripts/`、`vendor/`、`requirements.txt`、`skill-package.json` 及隐藏配置不进入资料阅读入口。`scripts/` 仅将 `.py` 识别为可执行入口，参数约束可由同名 `.schema.json` 提供，支持子目录。`vendor/` 和 `skill-package.json` 由打包命令生成。纯说明或只用后端已有依赖的手工包可以不带二者。

#### 5.2 固定一套文件

`await open_skills(root, run_id) -> SkillSnapshot` 在 `AgentService.execute` 开始时、本次 MCP 绑定复核前完成。一次读取清单，按清单逐项在后台线程复制到后端私有、按尝试隔离的临时目录，发布给本次运行后只读使用。副本和索引保留在服务端。自动模式首次推理不提供具体 Skill 名称、用途或阅读入口，匹配后才按第 7.1 节提供。不使用指向原包的软链接、硬链接或仅缓存主说明，保证宿主机删除旧目录后本次仍可用。

1. 根目录与各条目都检查真实归属，逐层拒绝链接、重解析点、非普通文件、特殊设备及跨根路径。复制时按打开的文件核对身份和前后状态，比较前后目录清单。复制中变动或源消失使该项本轮失效，不拼接两次扫描的文件。另校验清单未在取样期间切换，发生切换时放弃不一致的快照并记录，下一次运行重新获取。
2. 多文件发布先在未选中的新版本目录完成，最后同文件系统原子替换 `enabled.json`。单文件编辑建议临时文件写完后原子替换。对正在连续原地改写的多个文件，文件系统没有整包事务，必须用清单切换才能保证发布批次一致。回退选择旧目录，不覆盖活跃运行的副本。
3. 每次运行由 `AsyncExitStack` 统一管理副本和工作目录，停止时先结束子进程、等后台复制任务退出，再清理。启动恢复只清理由本应用标识、本服务拥有且已确认无活动运行的残留目录。运行副本与可写脚本目录分开，均不置于模型可浏览的 SDK 会话目录。MVP 接受按并发运行数复制启用包的磁盘、启动时延和 I/O 成本，不引入常驻同步服务或跨运行缓存。

## 关键流程

### 6. 一次运行的上下文管理

#### 6.1 装配与恢复

1. 创建时未知输出类型返回 422。`POST /api/runs/{rid}/retry` 不接受请求体和查询参数，先恢复并授权原对象，再核对原类型名。类型已下线返回 409，不创建运行。同名定义已更新则按当前定义重新执行，不重验已交付对象。`Runs.execute` 根据第 4 节取起点。`AgentService.execute` 创建 `Attempt`，绑定私有存储读取能力和本次 Skill 副本。把原状态拆成 SDK 工作副本与待复核的数据，其余分组单独保留。模型看到的对象信息仍仅来自业务明确选择的字段。
2. 在工作副本上按任务 04 的 `structured.prepare_follow_up` 去掉内部输出调用对及格式提示，保留真实正文和普通业务工具配对。仅以 `None` 判断无终稿，空对象 `{}` 也须处理。按原回复 ID 给实际交付的对象标记来源，作为助手内容恢复一次，避免连同精确字段重复注入。对象不匹配时保留在原分组，禁止先发往摘要或模型。不能从被重试运行自己的 `reply_context` 恢复。用 `upsert_session` 覆盖工作状态，再按既有方式排队原始 `UserMsg`。
3. `AgentService.middlewares` 取得运行工具、调用一次 `business.bind` 并校验 `RunHooks`。在本次 `TemplateAgent` 构造时用 `RunOffloader` 包装 `kwargs["offloader"]`，保留现有模型、工具包、状态、配置、中间件次序和实例校验。业务中间件仍可缩小工具范围和更新 `Run.update_prompt`，不能扩大注册范围。
4. 恢复过滤与每次推理前检查共用同一套来源判定。会话中的普通用户消息和未声明对象级保留的既有普通工具结果沿用 ADR 0012 的历史语义，保留 `test_business_context` 中可跨对象追问的普通标记。含对象级声明的结果及同组调用、对应对象终稿、由其派生的分析和摘要只在对象匹配且授权有效时输入。无法安全拆开的混合内容按最严格来源处理，可跨对象的标准单独取自显式会话字段。对象相关的卸载引用仍须匹配原对象。不能通过普通历史投影把受限字段重新补入。
5. 初次恢复还未完成服务端工具装配时只拆分和标记候选。当前工具和授权确认前不做模型调用，也不向中间件主动暴露未激活分组。用户要求、会话标准与本次业务要求分别处理。用户后来修正层数时，保留修正的先后关系，不把旧标准当成能覆盖新指令的系统规则。

#### 6.2 发送前核算与压缩

采用 AgentScope 2.0.12 已有的 `compress_context`、模型中间件、结构化摘要生成和 `Offloader` 接缝。模板不复制 ReAct 循环。SDK 的顺序是压缩钩子、运行提示注入、推理、模型调用。默认压缩可能在最终工具收窄前发送摘要，默认卸载还会把文件路径写进摘要。因此采用下列适配。

| 接缝 | 实现约定 |
| --- | --- |
| `RunToolBinding.on_compress_context` | 在业务中间件之后作为末端处理器，收集本轮摘要指示和配置，把本次自动整理安排到完整输入就绪时。不再把同一批消息交给 SDK 默认的超限后重试或截断分支。保留 `compression_tool_enabled=False`，关闭 `compression_fallback_to_truncation`。即使前序中间件短路，最终发送检查也不能跳过 |
| `RunToolBinding.on_model_call` | 在业务中间件之后通过 `RunToolkit.model_input` 校验实例、收窄工具和 `tool_choice`。按第 7.1 节筛选本步能力后，再用 `model_messages` 与 `window.prepare` 组装请求。预算调整后按实际发送范围固定工具与 Skill 名单，一次传给 `next_handler`。不重跑 `bind` 或中间件 |
| `EnvironmentModel` | 拆分“估算 SDK 原始候选”和“估算已装配请求”。后者直接复用基类 `count_tokens`，不再见到 system 就重复拼接业务段。恢复历史的 `fit_rebuilt_history` 和常规计量都只计本步提供项，禁止把后台目录计入并据此裁剪历史。整份输入取 SDK 估值与格式化估值的较大者。后者复用 `formatter.format` 和 `_format_tools`，将实际 `messages`、`tools` 及 `tool_choice` 用紧凑、非 ASCII 不转义的 JSON 编码，UTF-8 字节数除以 4 向上取整。含 SDK 自动追加的说明，单工具限长继续采用任务 04 的计数口径。`_call_api` 在进入原 `ModelBudget` 与网络前再核对最终参数，覆盖业务和绕过 `__call__` 的摘要路径。预检不产生模型用量记录，不吞掉真实端点错误 |
| `RunOffloader` | 实现 `offload_context`、`offload_tool_result`，把实际移出的单一来源内容交给第 4 节，只返回不透明引用。混合批次先分组。`offload_data_block` 沿用原能力，不授予模型任何文件读取权限。当前范围不增加多模态输入 |

每次推理按以下顺序执行，包括工具返回、回读、脚本结果、结构纠正和中途更新要求之后。

1. **确定不可丢失的内容。** 按 `Attempt.input_id` 锁定当前提问，核对其角色和原文，保持一次。保留唯一系统消息的五段顺序、最新临时要求与明确提供的业务数据、本步必需的工具定义、当前结构要求、未完成调用和必要纠正提示。已选阅读内容和回读片段至少有一次可用的后续输入机会。不能仅按文本相等删除用户消息或把本次问题并入摘要。
2. **形成候选。** 加入适用历史、上次摘要、已读内容、结果、未覆盖的精确值和可用引用。证据作为有来源的历史数据，不拼成用户要求或新系统段。按本步实际提供的范围渲染第五段。匹配的 Skill 只给名称和用途，工具说明与参数只随 `tools` 提供。使用第 3 节同一计算口径。低于阈值直接发送。
3. **优先精简。** 先缩减非必需的发现候选，更新工具定义、第五段和发现回执并重新计量。清除被替代的注入副本、重复引用和已消费的冗余提示。旧内部发现、阅读和回读副本按调用与返回整对移出。候选按当前授权重新查找，已选资料或获准片段可从本次副本或原引用再取。对同一条助手消息内并发调用按块分组，保留相邻调用及对应全部结果，不能丢掉混合消息中的正文或孤立工具返回。保留近期目标可逐步缩小至零，不动当前提问。
4. **压缩与卸载。** 从最旧的完整组起，优先整理历史，按第 6.3 节调用原生摘要。对多份累计过大的成功结果，保留调用和简要来源，以完整的引用描述替代已移出的结果。超出单批摘要容量的大条目先卸载，摘要仅接收来源和可容纳的完整记录。旧对话正文按带顺序的文本分段，结构化内容只按完整条目或整对象移动。已处理的部分不再作为新输入重复处理。
5. **重组和终止。** 每批应用后按来源补入仍需精确保留的值和必要引用，重新核算。对可缩减的引用目录只列当前相关项和最近项，完整清单留在起点。历史摘要中保留相应来源标签。未达阈值即停止，无可缩内容或下一步不能减少占用且 `N ≤ B` 时照常发送。每个原始组每轮至多消费一次，禁止递归压缩摘要请求或无进展循环。仍超出 B 时先收缩非必要摘要、已读页和普通参考索引，保留可再次获取的入口。只有必要内容依然超出 B 才抛 `ContextCapacityExceeded`，映射 `context_capacity_exceeded`，提示缩小本次问题或资料范围并核对模型窗口。沿用既有失败查询及 SSE，不发已知超限请求，不重做业务调用。

SDK 的单工具限长早于下一次合计核算。任务 04 的 `project` 已确定的完整值和所有新增工具输出须在进入 `ToolResponse` 之前用同一 `tool_result_limit` 检查。对这些受控结果，`TemplateAgent._split_tool_result_for_compression` 的适配仅放行符合限额的完整块，避免默认按字符再切 JSON、追加文件路径或保存未交付尾部。未配规则的旧工具保留原限长行为，未进模型的尾部不生成引用。后续因整窗压缩实际移出的模型可见部分仍可按第 6.4 节回读。检查 SDK 私有接缝的版本契约见 I02。

#### 6.3 摘要请求与异常

- `history` 按消息来源和顺序构造摘要批次。对同一轮中的用户目标、约束和修正独立保留时间顺序，和对象证据分组。摘要指示要求最新有效约束优先，分开记录进展、观测、推断、证据编号和待核事项。只送待整理的历史、允许使用的既有摘要、摘要说明及必要角色信息。排除本次问题、预查和临时指令、内部发现、Skill 阅读和回读调用对、脚本原始参数、输出工具内部块、纠错草稿。禁止把多个对象的数据先混合摘要再靠提示词区分。
- 复用 `ContextConfig.compression_prompt`、`summary_schema`、`summary_template` 和本次模型的 `generate_structured_output`。按 SDK 的真实格式计入末尾强制调用提示及 `generate_structured_output` 定义，调用 `_call_api` 时再验证。摘要与业务使用同一模型、凭据、超时和剩余整轮时限。保持 SDK 默认生成参数，不带 `attempt.generation`、本次业务输出类型、业务工具、发现入口或候选简介。SDK 摘要使用 `generate_structured_output`，终稿使用 `GenerateStructuredOutput`。按请求用途和受信实例区分二者，不共用终稿回执、调用 ID 账本、业务事件或 `after_result`。在摘要调用作用域设置并在 `finally` 复位请求用途，`completed_chunks` 校验流完整性时用本次摘要私有的调用 ID 集合，不写业务回复的 `Attempt.sdk_call_id`。
- 按 B 容纳的最大完整批次发送，过大先缩小批次。若单个旧块仍太大，先分段卸载，保留可用的来源提示和必保字段。连摘要固定开销都放不下时不发摘要，走可逆卸载，已有有效约束和必要信息仍要保留。对于不可分割的用户要求，保留原文优先于靠截断腾位置。
- 每批只有在返回完整、结构有效且仍处于活动状态时，才把摘要、卸载引用与剩余上下文同步替换到本次工作副本。维持 `reply_id`、当前回复、调用配对、使用量和原始已发正文，不用缩短后的模型视图重新构造公开回答。多轮摘要可能遗漏语义，精确字段始终取自原值。无效摘要不覆盖旧摘要。若原输入可容纳且仅是未生成有效摘要，可保留原组继续，不能因此忽略真实模型拒绝、超时、取消或 `attempt.failure`。无法无损继续则按摘要失败终止。端点实际拒绝按原错误类别处理，禁止清空失败标记或重新发送业务调用。

#### 6.4 受控回读

`read_context(ref: str, start: int, count: int)` 是模板内部只读工具。仅在本次存在可用引用且业务允许该工具时提供。若本次整理才产生首个引用，同一轮重算受信工具和预算，保持业务已收窄的集合。模型从当前结果占位、历史摘要旁的来源目录或精确字段旁取得引用。目录按本次授权重新渲染，不把旧摘要中的字符串当作许可。

1. `ref` 只接受模板标识。`start` 从 0 起，`count` 为正整数，拒绝布尔值、未知字段和越界。`unit` 为 `row` 或 `char`，分别按完整 JSON 条目或 Unicode 码点读取，最多每次 50 条或 16,384 字符，超过上限返回缩小范围提示。根数组按条目，有唯一 `each` 数组声明时为该路径单独建引用，其他字段在独立描述中保留。未声明时，只有一个顶层数组字段的对象按该字段建引用并标记字段名。其他对象整体为一项。回读该数组只返回所选条目，不附带完整的父对象。禁止模型自行指定 JSON 路径、数据库键或文件名。
2. 在第 4 节起点清单或当前尝试已实际移出的内容中精确查找，逐次执行第 2.3 节校验。存储读取前后核对运行未停止、会话未删除、归属与对象一致，结果发回模型前复核当前权限。切换对象、同轮撤权、早期重试、已删除或失败尝试、缺段和伪造引用统一返回 `{"status":"unavailable"}`。不解释内部原因，不把不可读取说成没有记录。
3. 返回 `{status, ref, origin, observed_at, unit, start, returned, total, partial, data}`。`origin` 只含可公开给模型的来源标签。合法空集合从 0 取时返回 `ok` 和空数组。请求尾部越过末尾时取交集并标注实际范围。超过单工具或剩余输入容量时先尝试整理旧内容，再缩减页长，标注 `partial=true`。不得截断结构化条目。完整单项仍放不下给出 `item_too_large`，需要更小业务结果时由用户意图和获准业务工具重新查询。
4. 原值已被任务 04 筛掉、截掉或替换为过大提示的部分从未进入存储，回读不能恢复。工具结果标明历史时间和范围，查询当前读数时必须重新访问获准来源。回读不重做工具或脚本，不把返回副本再次卸载，也不产生可绕过原授权的衍生引用。

#### 6.5 成功与失败

`AgentService` 仍先确认回复已保存、完整结束并与本次回执一致。`verified_structured` 后提取终稿字段，按任务 04 发内部 `reply.saved`。文本和结构化两条 `after_result` 入口均装配第 7.4 节的只读回执。原文本 `after_saved` 继续兼容，二者互斥。待必要回调成功后才允许提交。服务返回 `ExecutionState`，最终发布权在 `Store.finish`。停止、整轮超时、子进程中断、必要回调失败、存储提交不确定和进程重启均按原状态机处理。恢复程序只核定终态，不从 SDK 最新会话、已流出的正文、工具成功事件或未提交候选推导成功。SSE 的 `run.ended` 只告知终态，成功后通过运行与会话两处 GET 查询终稿，其他终态的 `structured_output` 均为 `null`。已交付历史不重算，后续业务操作的幂等与补偿仍由业务方负责。

### 7. 选择 Skill、读资料和执行脚本

#### 7.1 受信工具和可见性

每个有效副本独立调用 `LocalSkillLoader(directory=包根, scan_subdir=False).list_skills()`，只接受根目录匹配、唯一且通过清单校验的 `Skill`。这份服务端索引不直接拼进系统提示词。

按[能力发现设计](../capability-discovery/design.md)在每次运行建立独立的待选集。自动模式首个请求最多提供一个通用发现入口。浏览仅返回简介，任务检索命中后才在下一次推理提供相关工具定义或 Skill 简介和阅读入口。业务授权和 `ToolChoice` 始终限制范围，指定或强制工具不以发现代替。没有匹配 Skill 时不增设阅读工具。

每次运行单独构造 `SkillViewer`，其查询只允许本次请求实际提供的 Skill。复用原生 `Skill(skill)` 读取主说明。读取成功先记录待送达页，主说明首页实际送达模型后才允许读取该包的引用文件或使用获准脚本。压缩后仍能按本次固定版本续读。

| 工具与可用条件 | 对模型的结果 | 公开与后续运行 |
| --- | --- | --- |
| `discover_capabilities`，有可发现项且允许自动选择 | `list` 每页最多 5 项，仅浏览。`find` 最多 3 个相关候选，下一次推理按实际提供项生效 | 内部发现 |
| `Skill(skill)`，该名称在当前请求可选范围内 | 仅该包 `SKILL.md` 正文。长正文返回可容纳的首页和续读位置 | 内部阅读 |
| `read_skill_file(skill, path, start=0, count=8192)`，已选该包 | 指定 UTF-8 文本页和实际范围。`SKILL.md` 可用于续读 | 内部阅读 |
| `read_context(ref, start, count)`，有获准引用 | 第 6.4 节的片段或安全反馈 | 内部回读 |
| `run_skill_script(skill, script, arguments)`，已选且允许执行 | 第 7.3 节的模型侧结果 | 作为一次业务调用显示状态及获准的公开结果 |
| 任务 04 的内部输出工具 | 仅所选输出类型的原生生成、纠错和确认 | 继续依照任务 04 的受信实例与回执规则处理 |

- 在 `RunToolkit` 单独维护模板受信实例和每次实际发出的工具集合。可延迟启用的回读 Schema 在进入业务中间件前就参加候选筛选，最后按本次引用是否可用决定保留。业务已剔除的 Schema 不得因整理后出现了引用再补回。分派仍以该次模型请求实际发出的集合为上限。`_get_available_tools`、`model_input`、`check_tool_available`、`call_tool` 与 `_handle_error_tool_call` 共用同一判定，校验名称、实例、Schema、当前选择及执行资格。`ToolChoice` 和业务中间件只可收窄。生成请求时分别固定可选名称和主说明已送达的包集合。同批发现不能授予同批调用资格。已选 A 时即使能看到执行入口，也不得在同一批首次选 B 并执行 B。待下一次推理再开放 B。
- 复用 `ToolCallBinding` 在业务 `on_acting` 之前绑定的回复 ID、调用 ID 和名称。对新增受信入口同时保存原始参数，使用原始 JSON 严格校验。分派前核对调用身份、工具实例和参数，防止中间件只替换包名、脚本、引用或输入。缺少绑定或不一致时拒绝，不能回落到普通工具路径。
- 在模板能力启用期间保留对应名称。任务 04 未注册任何输出类型时同名普通工具的既有兼容行为不变。启动发现静态同名冲突报告具体声明，动态 MCP 同名目标不得覆盖模板工具。未获准的伪造调用只返回安全拒绝，不借名称获得内部工具身份。`public_tools` 和 `GET /api/app` 无内部发现、阅读、回读或结构化工具，动态脚本只通过已授权的统一执行入口调用，不按文件注册业务函数。
- `Attempt._receive` 按本次受信工具表和 `(reply_id, sdk_call_id)` 登记内部调用，从 `TOOL_CALL_START` 起屏蔽对应所有结果事件、增量和元数据。沿用任务 04 的调用 ID 去重、`runtime/content.py` 的开始记录和来源检查，禁止从 SDK 历史补出内部工具。
- 脚本是受筛选的本地业务调用。在 `RunTools.model_invocation` 接入本次受信执行入口，登记 `initiator="model"`、`source="local"`、`name="run_skill_script"` 和唯一 `invocation_id`。不能靠普通函数名或 MCP 名称猜来源。当前 `ToolResultIndex.for_invocation` 只认识两类普通键。需在 `TOOL_RESULT_START` 就把受信脚本加入 `filtered_invocations`，固定 `result_source="public_event"`，不等待包名规则解析。即使没有专用规则也只发布开始和结束事件，屏蔽原始增量和 SDK 元数据。选择函数按分派时已验证的包名解析。
- 以调用身份从摘要输入、卸载候选、成功状态及下轮输入剔除内部发现、阅读和回读的整对块及候选，包括错误、重复查看和正文片段。脚本只延续已筛选业务结果，移除其原始参数和内部路径，用可配对的安全调用描述保留来源。清理成功状态时保留实际已交付回答及普通业务结果，不修改 SDK 已保存的公开正文。说明中的命令不能改变权限。沿用 ADR 0016 的边界，模型可能在回答中复述可见内容，不能以隐藏工具详情代替入模前选择。

#### 7.2 资源寻址

`resources.resolve(snapshot, skill, relative, purpose)` 是唯一文件入口。查本次已选名称，解析包内相对路径，拒绝路径穿越、绝对或带盘符路径、UNC、反斜杠、空段、点段、NUL、链接及不属于当前包的真实目标。按普通文件打开后再次核对，不接受宿主机、工作区、另一份包或用户上传目录。对脚本另外固定在当前包的 `scripts/` 下，模型只传相对该目录的名称，如 `offset.py`。

文本读取严格按 UTF-8 解码，支持 BOM，按码点分页，每页至多 16,384 字符，返回 `start/returned/partial` 和续读位置。二进制、不可读或非法文件只给出安全反馈。`Run.read_skill_asset` 只对 `assets/` 中的常规资源返回字节，单次上限 16 MiB，更大的资源交给获准脚本在本包内流式处理。模型无二进制读取入口。每页都要满足单次工具和整体输入限制，被压缩移出后可按本次已选版本重新查看。

#### 7.3 Python 脚本协议和结果

```json
{"skill":"metrology","script":"offset.py","arguments":{"layers":["M1","M2"]}}
```

1. 使用模型原始参数做严格 JSON 校验。只收上述三个字段，`arguments` 是对象，拒绝重复键、非法 Unicode、非有限数字、超出 64 KiB 的 UTF-8 输入和未声明参数。带参脚本提供同目录 `offset.schema.json`，用现有 `tools.policy.checked_validator` 在本地编译对象 Schema，要求根对象 `additionalProperties:false`，禁止外部引用。无参数文件缺省仅接受 `{}`。格式错误只禁用相关脚本。参数说明由主说明或选用后可读的参考文档提供。参数声明与发布权限分离，新增脚本不需要后端注册。
2. `runner.execute(snapshot, skill, script, arguments, deadline)` 在分派前复核本次选择、清单授权、业务收窄和路径。只允许包内固定的 Python 文件。启动固定参数数组，使用 `sys.executable -I -B` 和模板随镜像提供的固定启动文件，明确传入已验证的包根与脚本位置。参数以一份 UTF-8 JSON 对象写入标准输入后关闭。禁止将模型参数当作解释器选项、程序片段、命令或任意路径。受信脚本同样不得将输入交给动态代码或命令解释器。
3. 每次调用使用独立子进程和 `<run_id>/<invocation_id>` 可写工作目录。构造最小环境，仅保留必要的语言、临时目录及系统启动项，不复制后端环境、凭据或宿主机 Python 路径。启动文件显式加入本包脚本目录和 `vendor/`，标准库优先，本包额外依赖优先于后端第三方库。不执行 `vendor` 中的路径配置，不改变父进程的 `sys.path` 或工作目录。脚本通过自身文件位置访问随包模板，工作文件只写调用目录。
4. 成功要求退出码 0，标准输出是一份严格 UTF-8 JSON 对象。例如 `{"model":{"average":-0.12,"unit":"nm"},"details":[...]}`。未配置规则时仅选 `model` 作为任务 04 的 `ToolValue`，公开侧默认隐藏。配置 `SkillScripts` 规则时由其两个选择函数从输出对象各自取值，`public="same"`、字符和 token 限长、展示状态、精确值保留全部复用 `results.project`。脚本无权自行改写 `status`、`output_status` 或输出类型。非零退出、协议无效和无法确认完成均不得记作成功。已确认完成但某侧转换失败，按任务 04 保留执行成功和该侧失败。
5. 默认执行上限 30 秒，与整轮剩余时间取小。并发读取标准输出和标准错误，分别设 1 MiB、64 KiB 硬上限，超过即终止，禁止截一段 JSON 冒充成功。超量、非法参数、超时、依赖缺失、环境不兼容和执行失败给出可区分的安全原因。日志只记运行、调用、逻辑包名、原因及耗时，不记录输入、输出、堆栈原文或凭据。
6. 子进程创建后即纳入 `Attempt` 的清理范围，处理启动与取消相撞的窗口。Linux 容器使用独立进程组，停止、超时、取消、关服或超量均先终止整组，最多等待 2 秒后强制结束，再等进程退出、回收管道并清理目录。Windows 本机运行用可整体终止的子进程作业或等效进程树管理，不能只取消等待协程。停止优先遵循原运行终态。脚本失败不自动重试。

#### 7.4 必需脚本如何确认

主线 `filtered_chunk` 会先用 `record_outcome` 记录实际执行成功，再根据 `Projection.ok` 决定 SDK 应收正常结果还是错误提示。`Attempt._receive` 在结束事件时取走 `tool_outcomes`。因此 `on_acting` 收到的 `ToolResponse.state` 不能证明脚本是否成功执行，业务回调也不能依赖已消费的公开事件缓存。

1. 对已通过授权和参数校验的调用，按 `invocation_id` 在 `Attempt` 独立记录第 2.4 节的回执。状态来自脚本执行器确认的退出情况和输出协议。执行成功后按 `results.project` 的结果填入 `model_complete` 及 `output_status`。复用同一次转换，不再执行脚本。未通过授权或无法确认目标的调用不能生成成功回执。
2. 生成 `RunResult` 时，按调用发起顺序冻结回执。并行或重复调用不得以包名或脚本名相互覆盖。`after_result` 先核对所需的包、脚本和对应执行状态，再做必要归档。缺失、失败或未确认的必需步骤应抛 `BusinessFailure`。如业务还要求完整模型值，则单独核对 `model_complete`。只要求执行成功时，模型提示或公开隐藏不能引发重跑。
3. 回执仅用于本次交付判断，不额外写入 SSE、查询字段、成功快照、精确事实或卸载片段。重试重新取得本次回执，不借旧尝试确认新步骤。

| 同一次调用的情况 | 执行状态 | 模型值完整 | 公开侧与交付判断 |
| --- | --- | --- | --- |
| 退出正常、协议有效、结果仅给模型 | `success` | 是 | `hidden`，只要求执行的步骤可通过 |
| 退出正常、模型侧 JSON 超限或转换失败 | `success` | 否 | 公开侧按自身规则处理。需要完整模型值时拒绝交付 |
| 退出正常、模型侧文本被截短 | `success` | 否 | 公开侧独立限长。可用文本不能充当精确原值 |
| 异常退出、超时或未确认完成 | 非成功或无回执 | 否 | 不公开原值，不能满足必需步骤。整轮停止或中断时直接遵循运行终态 |

本设计只支持经后端代码发布权限审核的脚本、Schema 与依赖。子进程仍共享容器内的资源和访问能力，环境变量筛选和目录校验没有提供安全沙箱。后续沙箱只需替换 `runner.execute` 的执行实现，保留参数校验、依赖声明、授权和结果规则。

### 8. 离线制包与现场更新

#### 8.1 准备机上的统一命令

以下是待实现的命令契约。`--image` 指准备机已有的**目标后端镜像**，`--output` 指本次新建的完整包目录。第二条示例用本地 wheel 仓库在断网准备机制作含依赖的包。

```sh
python scripts/package_skill.py ./src/diagnosis --image agent-service-template-backend:local --output ./delivery/diagnosis
python scripts/package_skill.py ./src/metrology --image agent-service-template-backend:local --wheelhouse ./wheels --output ./delivery/metrology/r2
```

1. 宿主机命令只编排校验、目录和短时 Docker 任务。检查源、目标互不包含，拒绝覆盖已有输出、越界链接和不完整声明。只复制实际交付文件，排除已有 `vendor/`、生成清单、虚拟环境、缓存、版本控制目录和本地凭据。用目标的 `.venv/bin/python` 验证主说明、入口和参数 Schema。探测目标操作系统、架构、Python 主次版本及 ABI。禁止隐式拉取镜像，禁止挂载生产 `.env`、工作区或 Docker socket。
2. 在输出同级创建独立暂存目录。没有额外依赖时跳过安装。需要时在同一 Linux 目标镜像的临时容器中用基础 Python 的 `python -m pip` 向空 `vendor/` 准备直接和传递依赖，使用 `--target`、`--ignore-installed`、`--only-binary=:all:`、`--no-compile`，不假定应用 `.venv` 中有 pip 或最终镜像中有 uv。制作前检查基础解释器与后端解释器目标一致且制包工具可用，缺失时报准备环境错误。
3. 指定 `--wheelhouse` 时将依赖目录只读挂载，使用 `--network none`、`--no-index` 和 `--find-links`。未提供时只允许准备机从 `scripts/package_sources.py` 解析的批准源取包，沿用 `PIP_INDEX_URL`、`build.env` 和 `backend/uv.toml` 的优先级。`requirements.txt` 限常规依赖声明，拒绝额外源选项、直接 URL、外部文件、可编辑安装与本机路径。建议固定版本。缺少目标 wheel 时先在匹配环境准备 wheel 再制包，现场不编译。
4. 输出 `skill-package.json`，记录格式版本 1、Skill 名称、Linux 架构、Python 主次版本、ABI、依赖声明与解析出的分发包名和版本。以目标解释器核对 `vendor/` 中发行元数据、必需文件和依赖集合。执行前复用这份清单，对照当前解释器、包名、声明以及仅从本包 `vendor/` 取得的发行元数据。存在非空依赖声明却缺少清单、私有库或必需文件时禁用执行并指出需重新制包，不能到全局路径补查。制包不自动运行具有业务副作用的脚本。用独立验收场景在实际镜像执行所需功能，尤其验证原生扩展和系统动态库。
5. 全部通过才将暂存目录原子改名为 `--output` 并以 0 退出。失败非零退出，给出失败环节和安全原因，清理本次暂存，不影响原交付目录或线上清单。业务方交付整个目录，含 `SKILL.md`、参考资料、模板、脚本、参数 Schema、依赖声明、`vendor/` 和生成清单。不要复制准备机虚拟环境。

#### 8.2 部署和回退

保留仓库 `compose.yaml` 作为已有模板和生命周期测试入口。现场可将完整配置命名为 `docker-compose.yaml`，将下列字段合入现有 `app` 服务，保留原镜像、端口、`env_file`、健康检查、`web` 服务及顶层卷声明。模板文档给出这一份增量示例，无需维护两份仓库默认配置。

```yaml
services:
  app:
    environment:
      AGENT_WORKSPACE_DIR: /service/workspace
      AGENT_SKILLS_DIR: /service/skills
    volumes:
      - agent-workspace:/service/workspace
      - type: bind
        source: ./skills
        target: /service/skills
        read_only: true
        bind:
          create_host_path: false
```

1. 首次启用时由部署人员创建配置文件旁的 `skills/`、设置发布权限并放入整包和清单。挂载**父目录**，独立保留原工作区卷。用 `docker compose -f docker-compose.yaml config --quiet` 检查配置，导入已交付的配套镜像后运行 `docker compose -f docker-compose.yaml up -d --no-build --pull never --wait`。初次增加挂载需更新容器配置，此后改目录内容无须重启。默认助手不要求创建本地 Skill 目录。
2. 新增或升级时先完整放入未选目录，再替换清单，下一次运行重新装配。停用从清单移除，回退改回已验证目录，删除旧目录前保留需要的回退版本。切换镜像时重新核对宿主机清单和目标兼容性。`enabled.json` 的执行许可和脚本维护权限按后端代码发布权限管理。
3. **缺包或缺文件**时核对 `requirements.txt`、生成清单、`vendor/` 中的实际分发包和脚本导入，重新制作或补齐整包，禁止用另一份 Skill 或后端同名库掩盖缺失。**目标不兼容**时核对 OS、CPU、ABI 与系统库。架构选错先重做匹配的包，确实需要其他 Python 或缺少系统库时才更新运行环境并重新验证。无法确诊的导入异常保留为执行失败，勿猜测原因或在线修补。
4. 每份 Skill 独立交付依赖，重复库、回退副本及并发运行副本都占磁盘。现场不增加安装服务或解释器，不修改后端虚拟环境。模板 `.dockerignore` 继续排除现场数据，开发文档说明不要把现场目录和私有依赖提交到模板仓库。生命周期验证覆盖生成应用仍含打包脚本和用法。

## 测试设计

### 9. 按用户可观察结果验收

以下以[规格验收清单](spec.md#验收清单)为唯一业务验收记录。原实施结果已按编号关联到各工单。C02 的新标准已通过能力发现 CD04 验证，原版工单证据只覆盖此前行为。表中的故事、决策、验收号分别对应规格的 User Stories、Implementation Decisions、Testing Decisions。测试文件名相对 `backend/tests/framework/`，可按下表新增模块。

#### 9.1 入口一　HTTP API 和 SSE

沿用 `tests/support/runs.py` 的 `with_model`、`model_stream`、`wait_run`、`replay`。经 `GET /api/app`、`POST /api/runs`、停止、重试、运行和会话查询、实时 SSE 及游标补读观察。保留真实 SDK、业务中间件、脚本子进程、运行事务与恢复机制，只替换模型端点、业务授权源和下游服务。用小窗口和已知长度的消息构造阈值两侧，捕获实际请求。分别标记原始数据、模型可见值、公开值、纠错草稿、Skill 版本和脚本结果。验收不依赖私有方法调用次序、缓存结构或摘要逐字匹配。

| 故事 | 决策 | 设计章节 | 验收 | 验证方法 |
| --- | --- | --- | --- | --- |
| 1、2、3 | 2 | 3、6.2 | A01、A02 | `test_generation`、`test_context_window` 验证默认、覆盖、冲突及显式取消。固定同一段历史对照 22,400 前后请求。`test_automatic_summary_uses_original_model_defaults` 显式设小窗口，按摘要工具和 Schema 区分请求，不能只判断是否有工具 |
| 4、5、6 | 1、2 | 6.1–6.3 | A03、A04 | 用多份合规结果、Skill 页、更新后的业务数据、输出 Schema 和一次纠错触发摘要。核对每份业务及摘要请求的容量、参数、配对、用户原文次数和实际终稿。对比两处 GET 与实时和补读 SSE。确认原工具各执行一次 |
| 6、7 | 1、2 | 6.2、6.3、6.5 | A05、A06 | 构造大历史可移出、只剩必要输入仍过大、摘要格式失败、端点拒绝、停止和超时。分别核对请求次数、终态、提示及下一次成功起点 |
| 8、9、10、11、12 | 3 | 2.2、6.1–6.3 | B01、B02 | `test_context_retention` 用无声明对话改变层数并留下待核项。两次强制摘要遗漏负值、单位和编号，核对工具与纯对象默认值仍在，截短文本未被当成完整值，推断未升级，临时预查和不可见数据消失 |
| 13、14、15、19 | 1、3、4 | 2.3、4.1、6.1 | B03、B04 | `test_business_context`、`test_structured_results` 依次传 A08、B09、不传、切回 A08，另测类型不同的相似标识及跨会话隔离。验证纯对象、空对象和正文共存，重试只取原起点及当前类型，下线后无新运行。实时读数取自新查询 |
| 17、18、19 | 3、4 | 2.3、4.2、6.4 | B05、B06 | `test_context_readback` 同轮和跨轮按引用取一项，对照空结果、过大条目、缺段、路径、跨会话、错对象、同轮撤权、逻辑删除、伪造与分叉引用。核对来源、范围、未请求标记缺席及调用计数 |
| 15、16、18 | 1、3、4 | 4、6.5 | B07、B08、B09 | `test_store`、`test_store_postgres`、`tests/check_restart.py` 在片段形成后、必要回调尚未完成和终态提交后分别停止或强制退出。重启核对失败引用失效、成功引用与终稿可用、重试分支正确且无业务重放 |
| 20、21、22、23、24 | 5 | 5、7.1、7.2 | C01、C02、C03 | `test_local_skills` 用空目录、坏清单、混合好坏包和双包标记核对服务端索引、按任务发现、按名选用与按页阅读。C02 对应[能力发现 CD04](../capability-discovery/spec.md#验收清单)。拒绝未选、跨包、链接与指令诱导的未授权调用 |
| 26、27、28 | 1、5 | 5.2、6.3、7.1 | C04、C05、C06 | 在已读主说明后暂停，换包后再读资源、执行和压缩。核对同次版本一致、追问与重试重新选择、多个 Skill 和受信终稿共存、内部调用未进公开事件或历史 |
| 29、30、31 | 6 | 7.1、7.3 | D01、D02 | `test_skill_scripts` 验证省略、关闭、开启授权及两脚本动态加入。用启动标记证明同批首次选包并执行、被移除的入口、替换原始参数、非法 Schema、越界路径、任意命令和临时代码均在启动前拒绝 |
| 25、32、33、34 | 1、5、6 | 2.4、7.2–7.4 | D03、D04、D05 | 真子进程处理工作簿，检查工作目录、最小环境和二进制隔离。按第 7.4 节逐行验证，覆盖必需脚本缺席、执行失败、模型侧失败和默认公开隐藏。核对回执、终态、公开记录、下一次起点及脚本启动次数 |

#### 9.2 入口二　离线打包命令与 Compose 部署

使用 `scripts/tests/test_package_skill.py`、`test_package_sources.py` 和 `test_lifecycle.py`。从第 8 节命令入口调用，用临时制作的无业务数据测试包、两个版本的同名测试库和传递依赖验证。部署后通过入口一发起同样的会话。保留一个可控模型端点，断开软件包下载，不依赖外网或真实设备。

| 故事 | 决策 | 设计章节 | 验收 | 验证方法 |
| --- | --- | --- | --- | --- |
| 34、35 | 7 | 5.1、8.1 | E01 | 同一命令制作无依赖、有直接及传递依赖的两包，检查输出可独立搬移，放入目标镜像后真实调用传递依赖 |
| 21、25、34、36 | 5、6、7 | 7.3、8.2 | E02、E03 | 用现有镜像和 `docker-compose.yaml` 验证只读挂载、原工作区可写、后端环境未变。交替调用两包不同版本，缺失的私有库不能从另一包借用 |
| 26、27、37 | 5、7 | 5.2、8.2 | E04 | 复用 C05 的暂停点，依次新增、切换、停用、整包回退。对照说明、资源、脚本与依赖四个标记，核对容器身份不变 |
| 35、38 | 7 | 8.1、8.2 | E05 | 模拟缺 wheel、半成品、缺传递依赖、ABI 不符和缺系统库。核对非零退出、旧目录不受损、现场原因可辨且无安装尝试 |

最后用规格的量测场景贯通两类入口。按任务发现并选用量测 Skill、读判定表、计算偏移、交付报告、压缩、追问一条记录、切换包并重试。逐步核对每次模型可见的数据、用户看到的事件和运行次数，验证无关 Skill 的简介、正文和资源均未注入。

### 10. 内部检查与实施顺序

以下六项检查均已完成。各项链接指向实施时的验证记录，集成后的变化见[评审记录](review.md#评审历史)。

- [x] **I01 声明与依赖。** 扩展 `fast/test_imports`、`test_extensions`。检查旧声明、旧回调零改动和新增回执的不可变性、路径语法和类型、空数组、必保路径缺失、业务示例隔离。验证相同声明能覆盖任务 04 各工具来源、脚本和含默认值终稿，且不改变模型选择函数调用次数。 [验证记录 06](issues/06-trusted-script-receipts.md#验证记录)
- [x] **I02 SDK 适配。** 固定 2.0.12，比较格式化前后计数输入、摘要末尾说明、实际工具选择、运行提示和最后一次检查。验证压缩不走默认超限发送分支，块级重组保持回复标识与配对，SDK 原生限长未产生半段 JSON 或工作区路径提示。 [验证记录 01](issues/01-model-window-and-summary.md#验证记录)
- [x] **I03 授权与泄露。** 检查 `Attempt` 内部调用表和任务 04 的公开投影。覆盖同名冒用、重复 ID、并发混合调用、同批跨包、篡改参数、缺开始事件、撤权和混合摘要。核对无专用规则的脚本从开始事件即禁用原始增量，事件结束后回调仍能读取本次回执。核对成功快照、片段、日志和工作区无筛选前值、公开专有值或内部阅读副本。确认原生 SDK 调试输出不会泄露路径、凭据或子进程原始错误。 [验证记录 06](issues/06-trusted-script-receipts.md#验证记录)
- [x] **I04 迁移与一致性。** 扩展 `test_store_migrations`、`test_sqlite_storage`、`test_storage_startup`、`test_store_purge`。核对应用 head、权限、旧裸状态读取、SQLite 旧文件保护、重复终态提交、停止竞争、回滚和清理中断。清单只接受当前分支引用，不把已卸载内容重复嵌入后续快照。 [验证记录 04](issues/04-authorized-context-readback.md#验证记录)
- [x] **I05 包与进程。** 检查符号链接、重解析点、复制中变更、全包快照、清理边界、子进程启动与取消竞争、两条管道超量、后代退出、两包依赖与主环境隔离。对照不可读目录和恶意参数确认没有提前执行脚本。 [验证记录 06](issues/06-trusted-script-receipts.md#验证记录)
- [x] **I06 部署兼容。** 检查生成应用含打包命令和文档、默认 `compose.yaml` 无 Skill 可用时仍能启动、现场示例可独立验证、制包不会污染现有镜像构建和发布流程。 [验证记录 07](issues/07-offline-deployment-and-rollback.md#验证记录)

#### 已确认的工单与依赖

1. [01 模型窗口与自动摘要](issues/01-model-window-and-summary.md) 与 [02 Skill 离线制包](issues/02-offline-skill-package.md) 无前置，可以并行。01 以任务 04 的结构化交付、工具筛选和联用测试为回归基线。02 在准备机独立验证交付物。
2. 01 完成后做 [03 关键事实与追问重试](issues/03-retained-facts-and-retry.md)，再做 [04 卸载与受控回读](issues/04-authorized-context-readback.md)。先验证内部回读不会进入公开事件，再复用这一机制接入 Skill。
3. 04 完成后做 [05 Skill 挂载与按需阅读](issues/05-local-skill-reading.md)，再做 [06 受信脚本执行与交付回执](issues/06-trusted-script-receipts.md)。两张工单按第 5 节构造测试包，不依赖 02。
4. [07 离线部署与整包回退](issues/07-offline-deployment-and-rollback.md) 依赖 02 和 06，使用真实制包产物。[08 长会话与双库联验](issues/08-long-session-and-restart.md) 只依赖 06，使用本地测试包。两条验收路径分别记录证据，可以并行。

每张工单列明最终负责的验收编号。跨工单场景由前置工单提供样本和阶段证据，负责最终验收的工单核对整条路径。正式合入前按项目流程评审。

#### 10.1 验证入口

遵循[验证范围](../../docs/contributing.md#验证范围)与[主线测试指引](../../README.md#日常验证)，记录版本、实际命令、环境、结果和跳过原因。纯文档变更核对内容和引用。以下为实施时的验证入口。

- **日常与完整离线验证。** 在 `backend/` 按改动选择 `uv run --locked pytest -q tests/framework/fast`、关联集成模块或 `uv run --locked pytest -q ../scripts/tests`。在 `backend/tests/conftest.py` 同步清除第 3 节的四个环境变量，避免读到开发机窗口或真实 Skill 目录。向 `main` 创建非纯文档 PR 前用 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`，不追加测试目录。全量清单已包含模板脚本。
- **重启与数据库专项。** 在 `backend/` 不设置 `STORE_TEST_POSTGRESQL_URL` 执行 `uv run --locked python tests/check_restart.py` 验证 SQLite。在已获准且已迁移的专用库设置该变量和 `PYTHONPATH=tests`，执行 `uv run --locked python -m unittest -v framework.test_store_postgres framework.test_business_database framework.test_storage_startup`，再运行同一重启脚本核对 PostgreSQL。离线 pytest 会清除专用库变量，不能用其结果勾选 B09。
- **交付专项。** 另按第 8 节从打包命令到只读挂载，在获准的 Docker 环境验证真实执行、更新和回退。沿用[专项验收](../../README.md#专项验收)的镜像检查，避免设置会触发推送的仓库变量。真实模型只用于补充评价摘要语义，未运行的专项分别留空并说明原因。

## 待确认问题

2026-12-19 已确认主线对齐后的设计和八张工单的依赖。当前没有阻塞实施的设计问题。以下事项在实施和验收时核对。

- **业务接入。** 第 2 节采用字段路径和可选的授权复核函数。既有授权函数返回空值时不开放受保护片段回读，业务方需按现行权限服务绑定复核函数。业务如有必需脚本，按第 7.4 节核对只读执行回执，明确是否还要求模型侧结果完整。
- **升级代价。** 第 4 节新增应用私有表。PostgreSQL 原地迁移，旧 SQLite 文件保留、备份并重新初始化。第 6 节使用 SDK 版本相关接缝，升级时重新验证 I02。
- **现场代价。** 第 5、7、8 节按并发运行复制启用包，使用目标镜像制包及后端受信子进程。投产前用实际最大包和预期并发测量临时磁盘及启动时间。额外 Python 库可随包更换，解释器和系统库仍受镜像限制。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-19 | 首版技术设计，覆盖 38 条用户故事、7 项实现决策、31 项规格验收和 6 项内部检查 | 明确窗口与摘要保护、成功起点和受控回读、整包按需使用及离线交付的实施边界 |
| 2026-12-19 | 对照已合入的任务 04 与本地测试流程，修订结果完整性、脚本回执、追问重试、来源核对和专项验收 | 区分真实执行、模型反馈和公开展示，避免用旧起点对象替代本次授权，防止离线用例被误记为数据库专项 |
| 2026-12-19 | 记录调整后的设计确认结果，在第 10 节关联八张本地工单 | 明确两组可并行工作，以及每项验收的最终责任 |
| 2026-12-20 | 按 ADR 0020 同步服务端索引、发现时机、窗口估算、分步授权和 C02 验收 | 避免无关目录参与普通对话，保留原始验证记录并单列新验收 |
| 2026-12-20 | 关闭 MVP 规格，核对第 4.3 节的迁移路径和 SQLite 格式 | 区分任务 06 独立验收版本与合入任务 05 后的交付版本 |
