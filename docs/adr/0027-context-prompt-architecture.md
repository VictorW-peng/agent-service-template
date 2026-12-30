---
status: accepted
---

# 提示词资产归入上下文管理，实现文码分离与声明式业务接入

> 基础正文的分层、清单与运行快照已由 [ADR 0033](0033-four-layer-prompt-bundle.md) 取代。下文的动态段落、运行期包装与占位符约定仍然有效；六段式的静态基础段（通用约束、Agent 专属指令）已移除。

随着能力发现、历史压缩与外部知识检索的演进，模板原有的提示词实现逐渐分散：`common.md` 裸放在适配器代码目录中，运行环境、能力发现、知识引用和历史压缩等提示词以字符串拼接硬编码在多个业务模块里；系统提示词拼装与临时业务数据消息注入耦合在同一函数中；业务侧也缺乏清晰骨架与校验入口，只能手写文件读取。本决策延续 [ADR 0012](0012-system-prompt-ownership.md) 的归属边界，将其细化为归属上下文管理的文码分离架构与声明式业务接入模型。

## 框架提示词独立成层，文码分离与上下文薄适配

参照 `framework/tools/`、`framework/knowledge/` 与 `framework/db/declarations.py` 的现行分层原则，将所有与 AgentScope SDK 无关的提示词资产、声明类型、严格渲染与纯文本拼装提升为一级框架层 `backend/app/framework/prompts/`，内部以 `system/` 与 `runtime/` 直接存放纯文本 `.md` 模板，与受升级保护的 `backend/app/business/prompts/`（[ADR 0021](0021-split-delivery-and-subtree-mounting.md)）形成镜像对称，消除 `.py` 与 `.md` 混放、过深嵌套目录和业务代码中硬编码成段提示词的问题。

`backend/app/framework/prompts/` 保持零 `agentscope`、零 Web/ORM 依赖，其 `declarations.py` 仅经公共扩展层重导出 `BusinessPrompts`。与 AgentScope 消息对象、中间件和上下文窗口直接耦合的薄适配代码集中于 `backend/app/framework/agentscope/context/prompt.py`，与 `window.py`、`history.py`、`history_access.py`、`retention.py`、`readback.py` 共同构成上下文管理子系统，依赖方向严格单向。

## 六段显式系统提示词与运行期包装解耦

本决策取代 [ADR 0012](0012-system-prompt-ownership.md) 的五段式段落清单，将此前隐式附着在运行环境下的知识检索与引用规则提升为独立条件段落，同时将临时业务数据消息注入移出系统提示词编排器，交由上下文包装层统一管理。系统提示词编排器只负责产出唯一一条位于首位的 `SystemMsg`。

| 顺序 | 段落 | 归属 | 生效条件 | 观测 `prompt_sources` 键 |
| --- | --- | --- | --- | --- |
| 1 | 通用约束 | 平台 | 必选，框架自动加载 | `common` |
| 2 | [Agent 专属指令](../GLOSSARY.md) | 业务 | 必选且非空，由业务声明加载 | `agent` |
| 3 | [本次业务要求](../GLOSSARY.md) | 业务 | 可选，运行期显式提供或更新 | `requirements` |
| 4 | 运行环境 | 平台 | 必选，框架自动加载 | `environment` |
| 5 | 知识检索与引用 | 平台 | 条件可选，启用知识检索时由框架自动加载 | `knowledge` |
| 6 | 可用能力 | 平台 | 必选，按 [ADR 0020](0020-intent-based-capability-discovery.md) 由框架自动加载 | `capabilities` |

平台维护的段落始终由框架默认自动加载并在固定位置组装，业务不手动引入框架提示词。启用知识检索时，观测步骤的 `prompt_sources` 补充记录 `knowledge` 对应的模板版本（补充 [ADR 0023](0023-knowledge-retrieval-and-citations.md) 与 [ADR 0024](0024-run-usage-and-tool-audit.md)）；未启用时省略该键，保持既有观测兼容。业务中间件的 `on_system_prompt` 钩子保留在静态基础段落（第 1、2 段）之后执行，用于高级定制兼容。

非系统提示词的运行期框架文案——包括历史压缩补充指令，以及业务数据、知识片段、历史引用、历史依据、历史出处与上一轮结构化结果等临时上下文消息包装——统一收口至 `backend/app/framework/prompts/runtime/` 与文本格式化/上下文薄适配层，避免散落在 `history.py`、`window.py`、`retention.py` 等模块中。

## 业务侧声明式接入与去歧义命名

在 `app.extensions` 与 `BusinessApp.prompts` 提供一等提示词声明模型 `BusinessPrompts`，字段按领域术语明确区分，避免与整条[系统提示词](../GLOSSARY.md)混淆：

- `instructions`：业务维护的 `Agent 专属指令` 相对路径列表（相对 `app/business/prompts/`，支持单文件或多文件有序组合）。模板默认起始骨架仅包含简洁自解释的中文 `README.md` 与 `agent.md`，不预建空目录。
- `requirements`（可选）：按名称注册的[要求模板](../GLOSSARY.md)映射（例如按任务或输出类型拆分到 `requirements/<name>.md`）。运行期通过 `Run.render_prompt(name, **params)` 渲染后交给既有 `Run.update_prompt(requirements=..., data=...)` 生效，两个入口正交分工。
- `compression`（可选）：业务自定义历史压缩提示词的相对路径；未设置时沿用默认机制。

应用启动与生产预检阶段统一校验声明的文件存在性、路径边界（禁止越出业务提示词目录）、UTF-8 可读性与非空性。声明 `BusinessApp.prompts` 时与显式传入的 `AgentData(system_prompt=...)` 及 `ContextConfig.compression_prompt` 互斥校验，防止双处配置静默冲突；省略 `BusinessApp.prompts` 时无缝回退至现有 `AgentData.system_prompt` 与 `ContextConfig.compression_prompt`，保持存量应用与测试兼容。

## 零依赖严格字面占位符渲染

框架与业务模板统一采用内置的极简占位符语法 `{{key}}`，拒绝引入 Jinja2 模板引擎，也不使用 Python 原生 `str.format()`。原因在于提示词正文常含 JSON 示例与花括号，`str.format()` 容易误触发解析错误；而通用模板引擎会引入第三方依赖及表达式求值风险。

内置渲染器只做严格字面替换，不做表达式求值或控制流，且不递归二次展开已替换的值，从机制上阻断模板注入；条件分支由 Python 编排代码以强类型方式表达。缺失变量或传入未声明变量立即失败。结构化业务数据仍按 [ADR 0012](0012-system-prompt-ownership.md) 走独立临时消息，不拼入系统提示词模板。