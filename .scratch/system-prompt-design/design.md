# 系统提示词四层基础正文与业务三文件设计

规格：[spec.md](spec.md)

设计来源：`/Users/huangjialong/Desktop/ai-agent-platform-latest/agent-service-template-system-prompt-design/.scratch/system-prompt-design/design.html`（2026-12-29 技术评审稿）、`prompt-architecture.html` / `.json`。初版通用正文与本轮取舍见 [README.md](README.md)。

## 现状与起点

现行实现按 [ADR 0027](../../docs/adr/0027-context-prompt-architecture.md) 组成六段：通用约束（`common.md`）→ Agent 专属指令（业务 `instructions`）→ 本次业务要求 → 运行环境 → 知识检索与引用 → 可用能力。关键现状：

- `framework/prompts/loader.py` 用 `FRAMEWORK_TEMPLATE_SCHEMA` 固定加载 `system/*.md` 与 `runtime/*.md`，并校验占位符集合；`BusinessPrompts` 提供 `instructions`、`requirements`、`compression`、`public_instructions`。
- `framework/prompts/sections.py` 的 `build_base_sections()` 拼出 `common + agent` 静态基础段；`assemble_system_message()` 再追加本次业务要求、运行环境、知识、能力段。
- `framework/agentscope/context/prompt.py` 的 `BasePrompt.on_system_prompt` 安装静态基础文本；`model_call` 以 `prompt_sources` 记录 `common`/`agent`/`environment`/`capabilities`，有要求或知识时分别追加 `requirements`/`knowledge`，并记录 `prompt_revision`。
- `Run.update_prompt(requirements=..., data=...)` 可在运行中改本次要求与业务数据；`prompt_revision` 随本次业务要求递增。

四层初版正文已经落在目标目录，但**尚未接入 loader**（`FRAMEWORK_TEMPLATE_SCHEMA` 还没有它们），没有任何 PromptManager / 贡献器：

- `backend/app/framework/prompts/platform/EXECUTION_CONTRACT.md`
- `backend/app/framework/prompts/agent/PROFILE.md`、`SOUL.md`、`AGENTS.md`
- `backend/app/framework/prompts/runtime/TASK_CONTEXT.md`

业务三文件（`business/prompts/BUSINESS.md`、`WORKFLOW.md`、`OUTPUT.md`）由业务人员填写，本轮并未创建。本设计把「四层方案」作为目标态，现行六段继续工作到迁移完成。

## 模块与接口

### 目标目录与职责

新增（零 Agentscope / Web / ORM 依赖，继续留在 `framework/prompts/` 纯提示词层）：

```text
backend/app/framework/prompts/
├── platform/EXECUTION_CONTRACT.md    05 平台执行契约（已有初版正文）
├── agent/PROFILE.md                  10 助手身份与职责
├── agent/SOUL.md                     10 交互风格
├── agent/AGENTS.md                   10 通用工作方法
├── runtime/TASK_CONTEXT.md           90 任务上下文
├── bundle.py                         [新] 清单校验、候选快照、预算核算
├── manager.py                        [新] 四个贡献器与 PromptManager
├── loader.py                         [改] 接入新资源校验，保留动态段构建所需模板
├── sections.py                       [改] 保留动态段构建，迁移后移除 build_base_sections
├── system/*.md                       [过渡保留] 现行六段；迁移完成后删除不再使用的文字
└── runtime/*.md                      [保留] 运行期辅助文案
backend/app/framework/agentscope/context/prompt.py  [改] 薄适配：安装本次快照的基础正文、记录来源
backend/app/business/prompts/                         [业务维护] BUSINESS.md → WORKFLOW.md → OUTPUT.md
```

`bundle.py` 不依赖 Agentscope；`context/prompt.py` 只消费纯文本与不可变快照，不能反向让 `framework/prompts` 依赖 SDK、FastAPI 或数据库。编辑/审核/发布规则属于治理约定，不在本模块内新增后台功能。

### 接口

- **PromptContributor 协议**：四个贡献器都实现 `build(snapshot, context) -> PromptSegment | None`，声明固定 `priority` 和名字；返回 `None` 表示本段可选且本次关闭。
  - `ProtectedExecutionContractContributor`（5）：只读 manifest 中 `required=true` 的平台执行契约资源，原样输出、不渲染变量；缺文件或试图关闭即校验失败。
  - `AgentPromptContributor`（10）：按清单的 PROFILE → SOUL → AGENTS 顺序拼装助手通用基线，三个文件都必需。
  - `BusinessPromptContributor`（30）：把该应用唯一整套业务三文件按 BUSINESS → WORKFLOW → OUTPUT 拼成一段；三份作为一组校验。
  - `TaskContextContributor`（90）：用平台登记的可信变量渲染 `TASK_CONTEXT.md`；可被关闭，关闭时直接跳过，不产生空段。
- **PromptManager**：`build_base_prompt(snapshot, context) -> PromptBuildResult`。按 `priority` 升序调用贡献器，渲染并 `strip()` 每段，只保留启用且非空段，以 `\n\n` 连接，返回基础正文、段来源和渲染后的 token 估算。不在这里拼本次要求、环境、知识、能力、业务数据。
- **候选校验**：`validate_prompt_bundle(manifest, ...) -> PromptBundleSnapshot`（或在应用启动/preflight 可调用的等价公开入口）。读取显式清单、解析文件、验证摘要和所有权后，调用 PromptManager 做候选渲染和预算核算；任意必需文件或字段失败就抛明确的校验错误，不产出候选。成功才产生不可变候选快照。
- **运行绑定**：在 `BusinessApp.bind(run)` 的同步绑定点取得当前已批准快照并绑定到本次运行（建议挂在每运行对象而非共享 Agent 配置上）。异步预查必须在第一次推理前完成，不能放在可重复执行的 `on_system_prompt` 中查询。
- **薄适配**：`BasePrompt.on_system_prompt` 安装由该快照生成的基础正文；`assemble_system_message` 继续在它之后追加本次要求 → 环境 → 知识 → 能力，并维持唯一 system 消息检查；`with_business_data` 仍在 system 后插入临时 UserMsg。`PromptMetadata`/`prompt_sources` 需补基础正文快照版本与逐段来源。

## 数据结构

字段名为建议，待实现时定稿。

```python
@dataclass(frozen=True, kw_only=True)
class PromptResource:
    resource_key: str        # 清单中的稳定资源键
    priority: int            # 5 / 10 / 30 / 90
    contributor: str         # 四个贡献器之一
    file: str                # 相对其所属提示词根的规范路径
    version: str             # 资源精确版本（不是可变别名）
    digest: str              # 内容摘要（例如 sha256:...）
    required: bool
    enabled: bool

@dataclass(frozen=True, kw_only=True)
class PromptBundleSnapshot:
    bundle_key: str
    bundle_version: str
    app_id: str
    environment: str
    release_seq: int
    resources: tuple[PromptResource, ...]   # 按清单声明顺序，保留 priority
    budget_warn_tokens: int | None
    budget_limit_tokens: int | None

@dataclass(frozen=True, kw_only=True)
class PromptBuildContext:
    run_id: str
    variables: Mapping[str, str]            # 仅平台登记的受信变量（日期、时区等）
    task_context_enabled: bool = True

@dataclass(frozen=True, kw_only=True)
class PromptSegment:
    priority: int
    contributor: str
    text: str
    resource_keys: tuple[str, ...]

@dataclass(frozen=True, kw_only=True)
class PromptBuildResult:
    text: str
    segments: tuple[PromptSegment, ...]
    token_count: int
```

### 清单（建议结构）

`design.html` 只定义「一份 manifest 清单记录文件顺序、版本和预算」这一决策，没有定 schema 的细节。实现前建议将下列字段作为最小清单；路径分别相对各自的提示词根，绝不从目录推导：

```yaml
version: 1
bundle: <bundle-key>
budget: { warn_tokens: 2400, limit_tokens: 3200 }
resources:
  - { key: platform.contract, priority: 5, contributor: ProtectedExecutionContractContributor,
      file: platform/EXECUTION_CONTRACT.md, version: <exact-version>, digest: <sha256>, required: true, enabled: true }
  - { key: agent.profile, priority: 10, contributor: AgentPromptContributor,
      file: agent/PROFILE.md, version: <exact-version>, digest: <sha256>, required: true, enabled: true }
  - { key: business.definition, priority: 30, contributor: BusinessPromptContributor,
      file: BUSINESS.md, version: <exact-version>, digest: <sha256>, required: true, enabled: true }
  - { key: task_context, priority: 90, contributor: TaskContextContributor,
      file: runtime/TASK_CONTEXT.md, version: <exact-version>, digest: <sha256>, required: false, enabled: true }
```

清单的资源顺序就是段内顺序。五个框架文件与三份业务文件都必须来自显式列举项：不允许扫描目录；业务组重复（两个优先级 30）或业务三份缺失任一文件都拒绝。为演示的 2400/3200 预算阈值需可配置，正式阈值等模型窗口和典型任务实测后定。

## 关键流程

### 1. 初始化和发布前校验

1. 读取已批准来源的 manifest 与文件，得到候选 `PromptBundleSnapshot`。每个资源解析必须受根目录限制，拒绝越界路径和逃逸符号链接；校验必需项、启用项、贡献器名、摘要、排序和三份业务文件的完整性。
2. 用四个贡献器和 PromptManager 对候选快照做一次渲染：去掉各段首尾空白、跳过关闭段，计算 token 用量并核对预警/上限。任何必需文件缺失或渲染失败就整组不通过，不产生候选基础正文。
3. 只有整套候选校验通过才记录/发布：应用、环境、发布序号、资源键、精确版本和内容摘要。失败时拒绝发布，当前有效版本继续使用。
4. 预览输出每段的来源和顺序（05 → 10 → 30 → 90）及候选基础正文；同时能关联到同一运行的最终 system 消息与完整模型请求。

### 2. 一次运行

1. 运行开始，按 app 和 environment 取当前已批准的 `PromptBundleSnapshot`，用 `BusinessApp.bind(run)` 同步绑定到本次运行。该快照本运行固定，不被磁盘文件后续变更影响。
2. 每次模型调用由 PromptManager 生成基础正文；在 `on_system_prompt` 位置把 SDK 草稿替换为这份基础正文，保持 system 唯一且在首位。
3. 在 `on_model_call` 继续追加本次业务要求、运行环境、知识检索与引用（启用时）、可用能力（按实际工具和 Skill 候选）；若存在业务数据，在 system 消息之后插入临时 UserMsg，再接摘要、历史和当前问题。不得重复已有对话。
4. 运行中 `Run.update_prompt(requirements=..., data=...)` 仍可改变本次要求/数据（以及通过既有机制调整工具范围）；基础正文快照不变，每次实际执行前仍按当前权限校验。requirements 发生变化继续递增 `prompt_revision`。
5. 下一次新运行读取当时最新已批准快照。

### 3. 异常与失败

- 候选校验失败：不产生候选、不覆盖当前有效版本；启动/生产预检直接报错，不进入可用状态。
- 任务上下文关闭：跳过 90 段，不保留空段；模板变量缺失时严格渲染失败，不回退为猜测值。
- 运行中文件或清单变更：本次运行使用已绑定快照，不受影响；不得读取半新半旧的组合。
- 段内容为空：必需段为空（三份业务文件任一为空）就是校验失败；可选段为空可跳过。
- 业务规则与执行契约冲突：发布前复核要退回；文本规则不能替代执行端校验。

### 4. 迁移步骤

1. 先接入四层资源校验与 `PromptManager`，保留现行六段输出为默认；新旧不能同时进入同一条 system 消息。
2. 将旧通用约束（`common.md`）逐条拆到平台执行契约与通用 AGENTS，旧 Agent 专属指令中的共用身份/风格/方法移到 10，业务职责、流程和输出移到 30 三文件；重复句只留一个位置。
3. 切换 `BasePrompt` 到新基础正文；保留 `requirements`、`environment`、知识、能力四类动态段的顺序与现有行为；保持 `with_business_data` 的独立临时消息位置。
4. 迁移完成后，删除旧 `common.md` 等不再用的静态文案，更新 ADR 0027 及现有六段文档；若四层 base order 正式取代六段，须补写/修订 ADR。
5. 保留旧 `BusinessPrompts.instructions` 的过渡或彻底替换，作为「待确认问题」先定后再拆单，不能在同一运行中悄悄同时拼入旧 instructions 与 30 段。

## 测试设计

### 主要接缝

1. **运行级最终模型请求**：沿用现有可控模型传输层，捕获实际发往模型端点的 `messages`/`tools`。核对唯一首位 system 消息、05 → 10 → 30 → 90 基础段顺序、空段省略、动态段位置、业务数据临时消息的位置，以及旧段未重复。
2. **候选校验/预览公开入口**：用临时资源目录准备清单和文件，构造缺失必需文件、业务组缺一份、越界路径、符号链接逃逸、未知贡献器、无效启用项、摘要不符等候选，验证拒绝且不覆盖旧有效版本；验证通过时返回明确的来源、版本和预算预览。
3. **运行快照**：一次运行开始后改动文件，验证同一运行的后续推理仍是原快照；新运行生效新快照。
4. **运行观测**：验证 `prompt_sources`/`prompt_revision` 及新来源字段在真实模型步骤中记录逐段版本、来源与用量，且不会把业务数据或临时要求误报成基础段。

实现细节之外，内部约束用静态导入检查（`framework/prompts` 不依赖 Agentscope/Web/ORM）和不变量检查验证；不要以私有 helper 的字符串结果作为主验收。现有先例：`tests/framework/test_context_prompts.py`、`tests/framework/test_context_provenance.py`、`tests/framework/fast/test_prompts.py`、`tests/framework/test_business_context.py`。

## 待确认问题

1. **manifest 的物理位置、加载 API 与 schema。** HTML 中的 `prompt-bundle/manifest.yaml` 是逻辑资源包清单；没有说明它在仓库中的实际位置、是否由 `BusinessPrompts` 新字段声明、还是由平台统一加载。它影响校验入口和配置方式。建议先定「每应用目录内一份 manifest，由应用声明引用」，确认后写单。
2. **版本语义与持久化。** 「精确版本、内容摘要、发布序号」没有说明是文件版本、git 版本还是内容 SHA；是否要新增运行记录字段/表？建议同存精确版本标签和内容 sha256，运行快照在内存/运行记录中可追溯；不改现有表结构是首选。
3. **与 `BusinessPrompts.instructions` 的兼容。** 现行 `instructions`（业务 Agent 专属指令）与新的 30 业务三文件重叠。是同一迁移中替换、还是有兼容窗口？建议先明确：新清单生效时旧 instructions 不再拼入，免得两处规则重复；在实施前保留旧路径兼容。
4. **观测字段命名与兼容。** 现行 `prompt_sources` 有 `common`/`agent`/`environment`/`capabilities`/`requirements`/`knowledge`。新四层后 `agent` 的含义改成助手通用基线（原为应用版本）；需要确定新 key（如 contract/agent/business/task_context）以及是否保持旧 key 兼容。
5. **可信任务上下文的提供器。** `TASK_CONTEXT.md` 的 `{{current_date}}`、`{{timezone}}` 要由哪个平台服务/函数注入、注入位置在 `PromptManager` 还是 `PromptBuildContext`；以及如何表示「关闭 90 段」的配置。建议先定义平台可信提供器的只读接口与可渲染变量白名单。
6. **初始通用正文的采用。** README 的五份初版正文是文案建议，还需安全、质量、设备、EHS 等负责人审阅；本设计只决定分层和组装，文字内容不在架构判断内。
7. **预算正式阈值与迁移范围。** 2400/3200 只作演示；是否同时迁移旧 `common.md` 和 `agent.md` 的全部文案、还是先保留旧流程一段时间，需要确认。

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-30 | 根据 2026-12-29 的 design.html 生成初版：四层正文、四贡献器、清单/快照/迁移、测试接缝与待确认项。 | 用户要求 `/to-spec`、`/to-design`，此前本目录没有该四层设计的 spec 与 design。 |

## 实施定稿（2026-12-30）

按本设计实施时，将「待确认问题」定稿如下（代码已按此实现）：

1. **清单位置与声明**：业务提示词根目录的 `backend/app/business/prompts/manifest.yaml` 是唯一清单，由 `BusinessPrompts(bundle="manifest.yaml")` 引用；字段采用本设计的 `version`（=1）、`bundle`、`bundle_version`、`app_id`、`environment`、`release_seq`、`budget` 与 `resources`，资源使用 `key`、`priority`、`contributor`、`file`、`version`、`digest`、`required`、`enabled`。框架文件相对 `backend/app/framework/prompts/` 解析，业务文件相对业务提示词根解析。
2. **版本语义**：`version` 是精确版本字符串（本轮统一 `1.0.0`），`digest` 为 `sha256:<hex>`（正文统一换行、strip 后计算）。快照 `fingerprint()` 对 `resource_key:version:digest` 列表求 sha256，用于 `public_role` 原版白名单与 `policy_stamp`。
3. **instructions 替换**：删除 `BusinessPrompts.instructions`、`system/common.md`、`system/agent.md` 与 `build_base_sections`。`BusinessPrompts` 改为 `bundle`；未声明 `prompts` 的旧应用（`AgentData.system_prompt`）把该文本作为 30 业务段合成 `legacy` 快照，其余三层仍由框架默认资源生成。
4. **观测字段**：`prompt_sources` 新增 `contract` / `agent` / `business` / `task_context`（层版本，多个资源版本以 `+` 连接），保留 `requirements` / `environment` / `knowledge` / `capabilities`；新增 `prompt_bundle`、`prompt_segments`、`prompt_tokens`、`prompt_budget`。
5. **任务上下文提供器**：`framework/prompts/task_context.py` 的 `trusted_task_context_variables()` 只提供 `current_date` 与 `timezone`（`ZoneInfo`，默认 `Asia/Shanghai`；调用方可在 `PromptBuildContext.variables` 提供同一组受信变量）；其他占位符校验失败。清单把 `task.context` 的 `enabled` 设为 `false` 即关闭 90 段（其 `required` 为 `false`）。
6. **预算**：`estimate_tokens` 用 tiktoken `o200k_base`；`budget.warn_tokens` / `limit_tokens` 本轮名单设为 2400 / 3200（演示值）。超上限抛 `PromptBudgetExceeded` 并拒绝候选，超预警记录 `warn_exceeded`。
7. **刷新与运行绑定**：`PromptBundleSource` 在每次新运行的 `AgentService.execute` 调用 `refresh()`，验证成功替换快照、失败保留上一有效快照（`last_error` 留痕）；`Attempt` 保存 `prompt_snapshot` / `prompt_result`，`BasePrompt.on_system_prompt` 只读取它。

代码落点：`framework/prompts/bundle.py`（数据模型/清单校验/预算）、`manager.py`（四个贡献器与 `PromptManager`）、`task_context.py`、`loader.py`（编译与 `PromptBundleSource`）；适配层仍为 `framework/agentscope/context/prompt.py`。默认业务资产为 `BUSINESS.md` / `WORKFLOW.md` / `OUTPUT.md` 与 `manifest.yaml`。

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-30 | 按 spec 实现四层基础正文、清单校验、快照、观测，并回答上面 7 个待确认问题。 | 用户要求按设计实施。 |