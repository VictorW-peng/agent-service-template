# 提示词资产归入上下文管理，实现文码分离与声明式业务接入

> **状态　部分修订**　[0035](0035-four-layer-prompt-bundle.md) 以四层 `PromptBundle` 取代六段式的前两个静态段及 `instructions` 声明。动态段、运行期包装与严格占位符约定保留。见[提示词指南](../current/agent-service.md#模型参数与分层提示词)。

平台和业务分别维护提示词文件。框架把不依赖 SDK 的声明、文件读取和渲染留在 [prompts/](../../backend/app/framework/prompts/)，由 [context/prompt.py](../../backend/app/framework/agentscope/context/prompt.py) 适配 AgentScope 消息。业务资产位于受[升级保护](0021-split-delivery-and-subtree-mounting.md)的 [business/prompts/](../../backend/app/business/prompts/)。

## 动态段与运行期包装

最初的六段式把通用约束和 Agent 专属指令放在前两段。现由 [PromptManager](../../backend/app/framework/prompts/manager.py) 生成四层基础正文，框架随后按下表追加动态段，最终只生成一条位于首位的 `SystemMsg`。

| 动态段 | 归属 | 生效条件 | `prompt_sources` 键 |
| --- | --- | --- | --- |
| 本次业务要求 | 业务 | 运行期提供或更新 | `requirements` |
| 运行环境 | 平台 | 自动加载 | `environment` |
| 知识检索与引用 | 平台 | [启用知识检索](0023-knowledge-retrieval-and-citations.md) | `knowledge` |
| 可用能力 | 平台 | 按 [ADR 0020](0020-intent-based-capability-discovery.md) 自动加载 | `capabilities` |

业务数据、知识片段、历史引用与上一轮结构化结果等临时消息由上下文适配层单独包装。相关模板与历史压缩补充指令保存在 `framework/prompts/runtime/`。

## 业务侧声明式接入与去歧义命名

通过 `BusinessApp.prompts` 声明 `BusinessPrompts`，文件路径均相对 `app/business/prompts/`。

- `bundle` 指向清单，文件顺序、版本与摘要见 [ADR 0035](0035-four-layer-prompt-bundle.md)。
- `requirements` 按名称注册要求模板。用 `run.render_prompt(name, **params)` 渲染，再由 `run.update_prompt(requirements=..., data=...)` 更新。
- `compression` 可选，显式指定时与 `ContextConfig.compression_prompt` 互斥。

## 零依赖严格字面占位符渲染

框架与业务模板统一采用内置的极简占位符语法 `{{key}}`，拒绝引入 Jinja2 模板引擎，也不使用 Python 原生 `str.format()`。原因在于提示词正文常含 JSON 示例与花括号，`str.format()` 容易误触发解析错误；而通用模板引擎会引入第三方依赖及表达式求值风险。

内置渲染器只做严格字面替换，不做表达式求值或控制流，且不递归二次展开已替换的值。条件分支由 Python 编排代码以强类型方式表达。缺失变量或传入未声明变量立即失败。结构化业务数据仍按 [ADR 0012](0012-system-prompt-ownership.md) 走独立临时消息，不拼入系统提示词模板。
