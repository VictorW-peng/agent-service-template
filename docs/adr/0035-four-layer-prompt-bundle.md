---
status: accepted
---

# 四层基础系统提示词、PromptBundle 清单与运行快照

[ADR 0027](0027-context-prompt-architecture.md) 的六段式系统提示词解决了段落归位与运行期包装，但把「稳定的基础正文」和「本次运行追加的上下文」放在同一层文本中：助手身份、交互风格、通用方法、业务定义、办理流程和输出规范都写在业务 `instructions` 里，平台没有可独立审计且最高优先级的执行契约，也没有逐文件版本、内容摘要和预算。本决策把基础正文按维护职责拆成四层，并把静态基础段落的来源收进显式清单和不可变快照；[ADR 0027](0027-context-prompt-architecture.md) 中关于动态段落、知识检索、运行环境、能力发现和运行期包装的约定保持不变。

## 四层基础正文与四个贡献器

| 优先级 | 贡献器 | 正文来源 | 必需性 |
| ---: | --- | --- | --- |
| 5 | `ProtectedExecutionContractContributor` | 平台执行契约 `platform/EXECUTION_CONTRACT.md` | 必需，始终启用，不渲染变量 |
| 10 | `AgentPromptContributor` | 助手通用基线 `agent/PROFILE.md` → `agent/SOUL.md` → `agent/AGENTS.md` | 必需 |
| 30 | `BusinessPromptContributor` | 业务三文件 `BUSINESS.md` → `WORKFLOW.md` → `OUTPUT.md` | 必需，三份作为一组 |
| 90 | `TaskContextContributor` | `runtime/TASK_CONTEXT.md`（`current_date`、`timezone`） | 可选，可由清单关闭 |

`framework/prompts/manager.py` 的 `PromptManager.build(snapshot, context)` 按优先级升序调用贡献器，渲染后取首尾空白，只保留启用且非空的段，以 `\n\n` 连接成一份基础正文，并返回逐段来源与 token 估算。数字只决定文本顺序，权限仍由执行端核验。四个贡献器只产出基础正文：本次业务要求、运行环境、知识检索与引用、可用能力继续由 `assemble_system_message` 按现行顺序追加，业务数据仍是系统消息之后的一条临时 UserMsg。

## 显式清单、不可变快照与运行绑定

业务提示词根目录的 `manifest.yaml` 是唯一清单，由 `BusinessPrompts(bundle="manifest.yaml")` 声明。清单列出 `bundle`、`bundle_version`、`app_id`、`environment`、`release_seq`、`budget` 与 `resources`；每个资源记录 `key`、`priority`、`contributor`、`file`、精确 `version`、`digest`（正文正常化并 strip 后的 sha256）、`required`、`enabled`。读文件只走显式资源路径，经 `read_prompt_file` 约束根目录与符号链接；清单校验拒绝越界路径、逃逸符号链接、未知贡献器、错误优先级、重复键、摘要不符、必需文件缺失或为空，以及业务组不完整。候选还由 `PromptManager.build` 做一次整组渲染和预算核算（`budget.warn_tokens` / `budget.limit_tokens`，超限抛 `PromptBudgetExceeded`），通过后才成为 `PromptBundleSnapshot`。

`PromptBundleSource` 在每次 `AgentService.execute` 新建 Attempt 时刷新候选：成功就替换、失败保留上一个有效快照；该运行把 `attempt.prompt_snapshot` / `attempt.prompt_result` 固定下来，`BasePrompt.on_system_prompt` 只读取它，不追随运行中的文件改动。下一次新运行才可能读取新版本。

`backend/app/business/prompts/manifest.yaml` 是模板默认清单（业务三份文件 + 框架层，版本均 `1.0.0`）。删除旧的 `system/common.md`、`system/agent.md`、`BusinessPrompts.instructions` 与 `build_base_sections`。未声明 `BusinessPrompts` 的兼容路径（`AgentData.system_prompt`）把该文本当作 30 业务段，其余三层仍由框架默认资源生成，`bundle_key` 记为 `legacy`。

## 任务上下文与观测

`framework/prompts/task_context.py` 提供平台可信变量 `trusted_task_context_variables()`：只登记 `current_date` 和 `timezone`（`ZoneInfo`，默认 `Asia/Shanghai`）。模板出现未登记占位符或缺少受信变量时严格失败；任务上下文可在清单中 `enabled: false`，或在 `PromptBuildContext(task_context_enabled=False)` 时跳过。

模型步骤的观测继续保留 `prompt_sources`、`prompt_revision` 与动态段键，基础正文四层的键为 `contract`、`agent`、`business`、`task_context`（值为该层资源 version 的 `+` 拼接）。新增 `prompt_bundle`（快照键、版本、应用、环境、发布序号）、`prompt_segments`（优先级、贡献器、资源键、版本、摘要、token）、`prompt_tokens` 与 `prompt_budget`（预警/上限/是否预警）。`public_role` 与策略戳改按快照 `fingerprint()`（`resource_key:version:digest` 列表的 sha256）判断，原版默认正文白名单随之更新。

## 后果

- 平台、助手通用、业务与任务上下文各有独立文件与维护人，四层改动都可从清单与运行快照区分配置版本。
- 修改基础正文的任何文件都必须同步清单摘要并在发布前整组校验；候选失败不覆盖上一有效快照。
- 提示词预算变大（默认正文约 2.3k token），按模型窗口与典型任务实测来调整 `budget.warn_tokens` / `budget.limit_tokens`。
- 文本仍不能替代执行端的权限、确认、审计与回执校验。