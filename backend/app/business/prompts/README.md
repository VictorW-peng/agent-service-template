# 业务提示词目录

本目录受模板子树升级保护，只存放业务团队维护的提示词资产；升级框架提示词和编排逻辑时不会覆盖本目录。

## 文件组织与声明方式

在 `app/business/agent.py` 中通过 `BusinessApp(prompts=BusinessPrompts(...))` 声明本目录内的相对路径文件：

- **`instructions`（`Agent 专属指令`，必选）**：默认使用 `agent.md`。随着业务复杂度增长，可拆分为多个文件并按显式顺序声明，例如 `instructions=("agent.md", "domain.md")`，框架会按顺序合并。
- **`requirements`（`要求模板`，可选）**：按任务场景或输出类型按需新建（例如 `requirements/alarm_report.md`），在 `requirements={"alarm_report": "requirements/alarm_report.md"}` 注册后，运行期通过 `run.render_prompt("alarm_report", ...)` 渲染并交给 `run.update_prompt(requirements=...)` 生效。
- **`compression`（自定义历史压缩提示词，可选）**：仅在需要自定义历史压缩规则时新建文件并声明相对路径；兼容 `{current_time}` 时间占位符。不需要时无需创建空文件。

## 框架自动托管的内容

以下内容由框架默认自动加载并按固定顺序拼装，**请勿**在业务提示词文件中重复编写：

1. 系统提示词的「通用约束」「运行环境」「知识检索与引用」和「可用能力」段落；
2. 临时业务数据、知识片段、历史引用、历史依据、历史出处等运行期上下文消息包装。

## 占位符与启动校验

- 模板仅支持严格字面占位符 `{{key}}`（`key` 为 ASCII 标识符），不求值、不二次展开；正文可直接书写 JSON 单花括号。
- 静态 `instructions` 和 `compression` 文件不接受 `{{...}}` 占位符。
- 应用启动与生产预检阶段会统一校验文件存在性、路径边界（禁止越出本目录或经符号链接越界）、UTF-8 编码、非空内容、占位符语法以及与底层 `AgentData.system_prompt` / `ContextConfig.compression_prompt` 的配置冲突。
