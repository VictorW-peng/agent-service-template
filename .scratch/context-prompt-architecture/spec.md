# 上下文提示词架构重组与声明式业务接入

Status: done

对应架构决策 [ADR 0027](../../docs/adr/0027-context-prompt-architecture.md)，修订 [ADR 0012](../../docs/adr/0012-system-prompt-ownership.md) 的系统提示词段落清单与资产组织方式，补充 [ADR 0020](../../docs/adr/0020-intent-based-capability-discovery.md)、[ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md)、[ADR 0023](../../docs/adr/0023-knowledge-retrieval-and-citations.md) 与 [ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md)。

## Problem Statement

当前模板的提示词实现随着能力发现、上下文压缩和外部知识检索逐步演进，整体组织已经明显散乱：

1. **文码混放且文案四散**：框架侧仅有一份通用约束文档裸放在适配器代码目录中，而运行环境说明、能力发现指引、知识检索与引用规则、工具兜底提示、历史压缩补充指令以及各类临时上下文消息前缀都以硬编码字符串分散在多个业务模块里，难以整体审阅最终送给模型的完整提示词。
2. **职责边界耦合**：系统提示词拼装逻辑同时承担了系统消息组装、临时业务数据消息注入与观测元数据记录，并被多处上下文和模型代码以不同方式重复调用；知识检索与引用规则没有独立段落，被隐式附着在运行环境之后，在运行观测中也无法单独溯源。
3. **业务侧空心且命名易混淆**：受子树升级保护的业务提示词目录只有一行英文占位文案，与框架中文文案不统一；业务入口需手写路径拼接和文件读取并塞入底层代理配置；缺少多文件拆分、动态要求模板管理和启动期校验机制，且沿用“系统”一词容易让人误以为业务在覆盖整条系统提示词。

## Solution

将所有模型面向的提示词资产统一归入上下文管理，实现代码与文本资产分离、系统提示词与运行期上下文包装解耦，并为业务团队提供清晰自解释的中文骨架与声明式接入入口：

- **框架侧收口与文码分离**：将系统提示词模板、运行期辅助提示词与编排代码收口到上下文管理下的独立提示词子包，彻底分离 Python 编排代码与纯文本模板目录；消除分散在业务和上下文模块中的硬编码提示词。
- **六段显式系统提示词与观测补齐**：框架段落始终默认自动加载，按明确顺序组合六段系统提示词，将「知识检索与引用」提升为独立条件段落并纳入运行观测；系统提示词编排器只产出唯一一条首位系统消息，业务数据、知识片段和历史引用等临时上下文消息统一归口包装层。
- **业务侧去歧义与声明式接入**：在受保护的业务提示词目录提供简洁自解释的中文起始骨架；在公共扩展层提供一等提示词声明，按领域术语清晰区分 `Agent 专属指令`、`要求模板` 与可选的历史压缩提示词，启动期与生产预检统一校验；运行期提供正交的模板渲染入口配合既有动态更新方法，并保持存量接入方式和中间件扩展向后兼容。
- **零依赖安全渲染**：框架与业务模板共用内置的严格字面占位符渲染，避免与 JSON 花括号冲突，也不引入通用模板引擎的依赖和表达式注入风险。

## User Stories

### 平台与模板维护者

1. 作为模板维护者，我希望所有框架级提示词文本都集中存放在上下文管理的纯文本模板目录中，不再与 Python 源码混放或硬编码在逻辑里，以便独立评审和迭代文案。
2. 作为模板维护者，我希望系统提示词模板与运行期辅助提示词（历史压缩补充指令及临时上下文消息包装）清晰分区存放，以便一眼区分系统级指令与运行期包装文案。
3. 作为模板维护者，我希望系统提示词编排器只负责组装唯一一条首位系统消息，不再兼职注入临时业务数据消息，以便窗口预算、令牌估算和实际发送路径复用同一套干净契约。
4. 作为模板维护者，我希望将知识检索与引用规则提升为独立条件段落，以便新增或调整平台能力规则时只需维护显式段落而不再往运行环境里塞文本。
5. 作为模板维护者，我希望提示词模块的依赖保持单向并符合既有架构依赖矩阵，以便业务扩展声明层不反向依赖底层代理适配层。
6. 作为模板维护者，我希望框架提示词资产继续参与模板子树三方合并升级、同时源码包和容器镜像完整包含文本资产，以便派生应用升级和交付不丢失模板文件。

### 业务 Agent 开发者

7. 作为业务开发者，我希望初始化模板后在业务提示词目录看到清晰的中文说明和默认 `Agent 专属指令` 骨架，以便立刻明白哪些由框架托管无需重复写、哪些归业务维护。
8. 作为业务开发者，我希望通过应用声明直接引用业务提示词文件，而无需手写路径拼接、编码读取和空白清理，以便应用装配代码简洁一致。
9. 作为业务开发者，我希望声明字段名和默认文件名与整体「系统提示词」明确区分，以便团队成员清楚业务只提供 `Agent 专属指令`，框架会自动拼入通用约束、运行环境和可用能力。
10. 作为业务开发者，我希望在业务复杂度增长时能把 `Agent 专属指令` 拆分为多个文件并按显式顺序组合，而不必把全部规则塞进单个大文件或自己写拼接代码。
11. 作为业务开发者，我希望为不同任务场景或输出类型预先维护独立的 `要求模板` 并在应用启动时注册，以便运行期复查和维护，不再在钩子代码里拼装长字符串。
12. 作为业务开发者，我希望在运行期通过专门的渲染入口按参数渲染已注册的 `要求模板` 并交给动态提示词更新接口，以便与现有业务数据传递自然配合。
13. 作为业务开发者，我希望能在同一声明入口下按需指定自定义历史压缩提示词文件，而无需深入底层代理配置对象，且不需要时不必新建空文件。
14. 作为业务开发者，我希望在应用启动和生产预检阶段就立即发现缺失文件、路径越界、非法编码、空内容、非法占位符或配置冲突，以便把错误挡在上线之前。
15. 作为业务开发者，我希望在提示词正文里自由书写 JSON 示例和花括号而不会触发模板语法报错，同时在漏传或误传占位符参数时立即收到明确错误。
16. 作为业务开发者，我希望业务提示词目录继续受到模板升级保护，以便升级框架提示词和编排逻辑时不会覆盖团队自己的指令资产。

### 存量应用与高级定制者

17. 作为存量业务应用维护者，我希望在不迁移到新声明字段时继续沿用原有的底层代理系统提示词和压缩提示词配置，以便平滑升级模板。
18. 作为业务开发者，我希望同时在底层代理配置和新声明字段里显式定义系统提示词或压缩提示词时启动直接失败，以便避免双处定义造成难以察觉的覆盖歧义。
19. 作为高级定制开发者，我希望原有的系统提示词中间件钩子继续在静态基础段落之后生效，以便已有中间件逻辑无需推倒重写。
20. 作为已有自动化集成方，我希望未启用知识检索时运行观测的提示词来源键集合保持不变，以便既有排障脚本和断言不受破坏。

### 对话用户与运维排障人员

21. 作为对话用户，我希望默认助手使用统一清晰的语言风格回应，并遵守通用约束与边界说明，不会因为中英文割裂导致行为漂移。
22. 作为对话用户，我希望业务数据始终作为仅供分析的非指令数据提供给模型，数据中的文本内容不会改写系统指令或越过模板约束。
23. 作为运维和排障人员，我希望在启用知识检索时能从运行观测步骤的提示词来源中看到知识规则对应的模板版本，以便按运行号精准核对本次推理实际生效的所有提示词来源和修订号。

## Implementation Decisions

### 1. 框架提示词独立成层、文码分离与上下文薄适配

- 参照既有外部工具与外部知识库分层，将所有与底层代理 SDK 无关的框架提示词资产、声明类型、安全模板渲染、启动编译与纯文本段落/运行期格式化提升为一级框架层，与业务提示词目录形成对称层级，移除原平铺在代理适配层根目录的旧提示词代码与通用约束文件。
- 纯文本模板目录直接划分为系统提示词模板与运行期辅助模板两类，与 Python 编排逻辑严格分离；代理适配侧的上下文管理子包仅保留轻薄的消息与中间件适配模块（并顺带收口原本散落在外的历史重建窗口裁剪模块）。
- 严格遵守单向架构依赖矩阵：框架提示词层零代理 SDK、Web 及 ORM 依赖，公共扩展层仅重导出提示词声明类型，代理上下文薄适配层向下消费提示词层，避免循环或反向依赖。
- 保持构建、发布和容器打包对文本资产的完整包含，并维持业务提示词目录在子树升级中的保护范围不变。

### 2. 六段显式系统提示词编排与观测契约

系统提示词编排器统一负责产出位于消息首位的唯一一条系统消息（仍拒绝缺失、非首位或重复系统消息的非法输入），框架维护的段落始终由框架默认自动加载并在固定顺序下组合，空的可选段自动省略：

| 顺序 | 段落 | 归属 | 生效条件 | 观测 `prompt_sources` 键与版本 |
| --- | --- | --- | --- | --- |
| 1 | 通用约束 | 平台 | 必选，框架自动加载 | `common`（模板版本） |
| 2 | `Agent 专属指令` | 业务 | 必选且非空，由业务声明加载 | `agent`（应用版本） |
| 3 | `本次业务要求` | 业务 | 可选，运行期设置非空要求时出现 | `requirements`（应用版本） |
| 4 | 运行环境 | 平台 | 必选，框架自动加载 | `environment`（模板版本） |
| 5 | 知识检索与引用 | 平台 | 条件可选，启用知识检索时出现；内部按是否结构化终稿、是否强制依据及必填字段路径动态拼装 | `knowledge`（模板版本） |
| 6 | 可用能力 | 平台 | 必选，按意图发现与本步候选 Skill/工具状态拼装 | `capabilities`（模板版本） |

- 保留既有两阶段扩展语义：静态基础段落（第 1、2 段）先由基础提示词中间件产出，允许业务中间件通过 `on_system_prompt` 钩子在其后追加高级定制，再在每次模型调用或令牌估算前由编排器追加动态段落（第 3–6 段）。
- 启用知识检索时在模型步骤的 `prompt_sources` 中补充 `knowledge` 对应的模板版本；未启用知识检索时省略该键。`prompt_revision` 语义保持不变，每次更新 `本次业务要求` 递增。
- 编排器输出系统消息与配套观测元数据，不再顺带向消息列表注入临时业务数据消息。

### 3. 运行期辅助提示词与临时上下文消息解耦

- 将所有非系统提示词的框架文案从各上下文与运行模块中抽离到运行期模板目录与统一包装层，覆盖：
  - 历史压缩补充指令；
  - 临时业务数据消息（角色与非指令分析声明保持原语义，由上下文组装路径在系统消息之后独立插入）；
  - 临时知识片段消息、历史引用目录消息、历史依据补充消息、历史出处尾注与上一轮结构化结果前缀。
- 令牌估算路径与实际模型请求路径共用同一套系统提示词编排和业务数据包装逻辑，保证窗口预算、重算、能力退让和观测记录看到的消息完全一致。

### 4. 业务侧默认骨架、去歧义声明模型与运行期渲染

- 业务提示词根目录采用极简自解释的中文起始骨架：
  - 一份简明目录说明，阐明业务提示词只承载 `Agent 专属指令`、可选 `要求模板` 和可选压缩提示词，说明框架自动托管哪些内容以免重复编写，并给出多文件拆分与按需新建要求模板的约定；
  - 一份中文默认助手 `Agent 专属指令` 骨架文件（命名与「系统提示词」区分，不再沿用易混淆的旧名称），替换原有单行英文占位内容；默认不预建空子目录或空压缩提示词文件。
- 在公共扩展层新增不可变的声明类型 `BusinessPrompts`，并在 `BusinessApp` 上作为可选的一等声明字段 `prompts` 接入：
  - `instructions`：相对业务提示词根目录的有序文件列表（单文件或多文件），按声明顺序加载并合并为 `Agent 专属指令`；
  - `requirements`：可选的命名 `要求模板` 映射（名称到相对路径），默认为空；
  - `compression`：可选的自定义历史压缩提示词相对路径，默认为未设置。
- 运行对象 `Run` 新增 `render_prompt` 方法，按名称和关键字参数安全渲染已注册的 `要求模板` 并返回字符串；既有 `Run.update_prompt` 保持原有参数签名与语义不变，两者正交配合。调用未注册模板名或运行已失效时立即报错。
- 模板自带的默认业务应用入口改为使用 `BusinessApp.prompts` 声明默认指令文件，不再手写路径与文件读取代码。

### 5. 启动校验、冲突检测与向后兼容

- 在应用启动和生产预检阶段统一校验框架模板资产与业务 `BusinessPrompts` 声明：
  - 业务声明的所有路径必须为规范相对路径，解析后不得越出业务提示词根目录（含符号链接越界拦截），文件必须存在且为合法 UTF-8 文本、不含空字符；
  - 静态指令合并后不得为空白；静态指令文件与压缩提示词文件默认不接受未解析的模板占位符（压缩提示词兼容底层代理约定的时间占位符除外）；命名 `要求模板` 校验占位符语法合法且正文非空；
  - 若框架内部模板缺失或损坏，同样在启动阶段快速失败。
- 冲突与兼容策略：
  - 声明 `BusinessApp.prompts` 且同时在 `AgentData` 中显式设置了 `system_prompt` 时启动失败（通过字段显式赋值集合区分默认值与显式传参）；
  - 声明 `BusinessPrompts.compression` 且同时在上下文配置中显式修改了 `compression_prompt` 时启动失败；
  - 省略 `BusinessApp.prompts` 时完全回退至 `AgentData.system_prompt` 与上下文配置的 `compression_prompt`（仍要求最终有效的 `Agent 专属指令` 非空），保障既有业务应用与测试无缝兼容；
  - 通过 `BusinessPrompts.compression` 自定义压缩提示词时，运行观测的摘要步骤同样按既有规则记录 `business_compression` 对应的应用版本。

### 6. 零依赖严格字面占位符渲染

- 框架与业务共用一套零外部依赖的内置模板渲染器，统一采用双花括号 `{{key}}` 占位符语法（键名为受限标识符）。
- 渲染规则：
  - 仅执行严格字面替换，不支持任何表达式求值、属性访问、函数调用、条件语句或循环；
  - 缺失必需变量、传入未在模板中声明的多余变量、或变量值非字符串时立即抛出明确异常；
  - 单遍扫描替换，不对替换后的值进行二次展开，防止运行期参数值中的 `{{...}}` 被二次解释造成提示词注入；
  - 普通单花括号（如 JSON 示例）原样保留，不转义也不报错；
  - 所有条件段落和动态分支留在编排代码中以强类型逻辑表达。

## Testing Decisions

### 测试接缝（Testing Seams）

本次设计**不新增任何专用测试接缝**，完全复用仓库已有的最高层测试接缝：

1. **主验证接缝（端到端 HTTP API + 可控模型传输层 + 装配/预检入口）**：通过既有可控模型客户端（`with_model`）、应用创建与生产预检入口（`create_app` / `check_production`）以及运行观测查询（`run_metrics`），直接检查到达模型 HTTP 传输层的实际请求体 `messages`、启动与预检报错以及持久化观测记录。这覆盖了外部可观察行为，不耦合内部实现细节。
2. **快速规则验证接缝（纯规则单元测试 + 静态导入检查）**：复用现有快速测试集，直接测试内置占位符渲染器的边界输入（JSON 花括号保留、缺参/多参拦截、防二次展开、非法语法）以及仓库静态导入策略检查，确保毫秒级反馈且架构边界不被破坏。

### 测试覆盖模块与现有先例

- **系统提示词六段组装与消息隔离**：参照现有扩展、业务上下文与运行回归测试，通过捕获发往模型端点的真实请求体检验段落顺序、条件段落显隐、临时业务数据消息位置、`on_system_prompt` 中间件兼容及追问/重试隔离。
- **知识检索条件段落与观测溯源**：参照现有知识检索与模型观测回归测试，对照关闭知识检索、普通辅助检索、结构化终稿及强制依据指定字段四种组合，核对独立段落内容及 `prompt_sources` 中 `knowledge` 键的条件出现。
- **业务提示词声明、校验与兼容**：参照现有应用预检、业务配置与生成参数规则测试，验证单文件/多文件指令、命名要求模板、`compression` 自定义压缩提示词、各类非法路径与冲突拦截，以及省略 `BusinessApp.prompts` 时的兼容行为。
- **历史压缩与上下文包装回归**：参照现有上下文窗口、历史回读与事实保留测试，验证文案抽离后历史压缩、业务压缩来源观测、历史引用、历史依据和结构化续问行为全部保持正确。
- **静态架构边界与打包检查**：复用既有静态依赖矩阵检查测试及默认模板基础运行测试，确认无违规跨层导入且默认助手可直接跑通。

### 验收清单

- [x] **CP01 框架文码分离与依赖边界。** 核对框架系统提示词与运行期辅助文案已全部迁入一级模块 `backend/app/framework/prompts/{system,runtime}/`，不再在编排或上下文模块中硬编码成段提示词；静态导入依赖矩阵检查通过，无反向或跨层违规导入。
  - 验证：`tests/framework/fast/test_imports.py`、`tests/framework/fast/test_prompts.py`（通过，含 `test_framework_assets_are_separated_and_legacy_files_removed`、`test_dependency_matrix`、`test_repository`，覆盖 `6bd7cd9` 方案 B 调整）。
- [x] **CP02 系统提示词六段编排与数据解耦。** 通过可控模型传输层捕获实际请求，验证首位存在唯一系统消息且按「通用约束 → Agent 专属指令 → 本次业务要求 → 运行环境 → 知识检索与引用 → 可用能力」顺序组装；未设置要求或未启用知识检索时省略对应段落；业务数据始终作为独立非指令临时消息出现，且令牌估算与实际请求口径一致。
  - 验证：`.\service.ps1 test -q tests/framework/test_context_prompts.py tests/framework/test_extensions.py tests/framework/test_business_context.py tests/framework/test_runs.py`（通过，含 `test_six_section_order_data_isolation_and_knowledge_prompt_sources`、`test_token_estimation_matches_assembled_six_section_prompt_and_business_data`）。
- [x] **CP03 知识段落与运行观测。** 分别在未启用知识检索、普通文本检索、结构化终稿检索和强制依据指定字段场景下发起运行，核对系统消息中的独立知识段落文案完整准确，以及运行观测步骤的 `prompt_sources` 在启用时包含 `knowledge`（模板版本）、未启用时不含该键，`prompt_revision` 随要求更新正确递增。
  - 验证：`.\service.ps1 test -q tests/framework/test_context_prompts.py tests/framework/test_model_observation.py tests/framework/test_knowledge_auto.py tests/framework/test_knowledge_structured.py`（通过）。
- [x] **CP04 业务提示词声明与默认骨架。** 验证默认模板业务目录提供中文说明与 `Agent 专属指令` 骨架且默认助手可直接运行；验证 `BusinessPrompts` 支持单文件与多文件有序组合 `instructions`，且框架段落始终自动加载不被覆盖；验证启动与生产预检阶段对缺失文件、目录越界、非法 UTF-8、空指令及占位符语法错误快速失败。
  - 验证：`.\service.ps1 test -q tests/framework/fast/test_prompts.py tests/framework/test_context_prompts.py tests/framework/test_runs.py`（通过，含 `test_default_prompt_describes_actual_scope`、`test_multi_file_instructions_and_render_prompt_workflow`、`test_startup_conflict_and_production_preflight_validation`、`test_read_prompt_file_enforces_root_boundary_utf8_and_nul`、`test_read_prompt_file_blocks_link_escape`）。
- [x] **CP05 要求模板与安全渲染。** 验证注册命名 `要求模板` 后可通过 `Run.render_prompt` 渲染并经 `Run.update_prompt` 在后续推理生效；验证内置 `{{key}}` 渲染器保留 JSON 单花括号、对缺失或未声明参数报错、且不递归展开替换值中的占位符标记。
  - 验证：`.\service.ps1 test -q tests/framework/fast/test_prompts.py tests/framework/test_context_prompts.py`（通过，含 `test_render_template_preserves_json_braces_and_single_pass_substitution`、`test_invalid_placeholder_syntax_is_rejected`、`test_render_template_checks_missing_extra_and_types`、`test_multi_file_instructions_and_render_prompt_workflow`）。
- [x] **CP06 自定义压缩提示词与运行期包装回归。** 验证通过 `BusinessPrompts.compression` 自定义历史压缩提示词后实际摘要请求生效且观测记录 `business_compression`；验证未自定义时沿用默认框架补充文案；验证历史引用、历史依据、历史出处与结构化续问回归全部通过。
  - 验证：`.\service.ps1 test -q tests/framework/test_context_prompts.py tests/framework/test_context_window.py tests/framework/test_context_readback.py tests/framework/test_context_retention.py tests/framework/test_context_provenance.py tests/framework/test_complete_budget.py tests/framework/test_knowledge_history.py tests/framework/test_structured_results.py`（通过）。
- [x] **CP07 冲突检测与向后兼容。** 验证省略 `BusinessApp.prompts` 时继续兼容 `AgentData(system_prompt=...)` 与 `ContextConfig.compression_prompt`；验证同时显式声明两处配置时启动失败；验证既有 `on_system_prompt` 中间件钩子继续在基础段落之后生效。
  - 验证：`.\service.ps1 test -q tests/framework/fast/test_prompts.py tests/framework/test_context_prompts.py tests/framework/test_extensions.py tests/framework/test_context_window.py`（通过）。
- [x] **CP08 模板挂载、升级与交付回归。** 验证包含新提示词目录结构与默认业务骨架变更后，模板挂载、子树保护、源码包与构建归档相关脚本测试通过，无文本资产遗漏。
  - 验证：`6bd7cd9` 上运行 `backend/scripts/tests/test_lifecycle.py`、`backend/scripts/tests/test_release.py`、`scripts/tests/test_release_template.py`（45 passed, 1 skipped[Docker]）与 `tests/framework/fast/test_prompts.py`（`test_prompt_assets_respect_mount_protection_and_managed_upgrade` 通过）；关联框架回归（17 个测试模块）共 311 passed, 88 subtests passed。

## Out of Scope

- 不编写面向具体行业场景的业务提示词正文内容（默认模板只提供简洁通用的中文骨架）。
- 不引入 Jinja2 等第三方模板引擎，不支持模板内的条件判断、循环、继承或宏语法。
- 不提供运行期热更新提示词文件、在线提示词编辑器、管理 API 或前端提示词配置界面。
- 不改变现有权限授权、意图能力发现算法、上下文压缩/卸载算法、外部知识检索交付规则或数据库表结构。
- 不做提示词效果的真实大模型质量调优评测（文案重构保持既有行为约束等价）。

## Further Notes

- 详细架构取舍与替代方案见 [ADR 0027](../../docs/adr/0027-context-prompt-architecture.md)，领域术语见 [GLOSSARY.md](../../docs/GLOSSARY.md)，正式评审与复验记录见 [review.md](review.md)。
- 实施完成并通过正式评审后，已按方案 B 将零 SDK 依赖的提示词资产与渲染层提升至 `backend/app/framework/prompts/`、在 `agentscope/context/` 保留薄适配 `prompt.py` 并收口 `history_access.py`（提交 `6bd7cd9`），同步更新了 `ADR 0027`、`docs/business-agent.md`、`docs/current/agent-service.md` 与 `docs/current/README.md`，本规格已关闭。
- 向 `main` 创建 PR 前按[验证范围](../../docs/contributing.md#验证范围)在本地补跑一次完整离线 Python 测试即可。
