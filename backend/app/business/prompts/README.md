# 业务提示词目录

本目录受模板子树升级保护，只存放业务团队维护的提示词资产；升级框架提示词和编排逻辑时不会覆盖本目录。

## 文件组织与声明方式

在 `app/business/agent.py` 中用 `BusinessApp(prompts=BusinessPrompts(bundle="manifest.yaml"))` 声明本目录的提示词清单。框架只读取 [manifest.yaml](manifest.yaml) 列出的基础正文。要求模板和压缩提示词通过 `BusinessPrompts` 单独注册，框架不会扫描目录。

- **`manifest.yaml`（必选）**：列出格式版本 `version: 1`、`bundle`、`bundle_version`、`app_id`、`environment`、`release_seq`、`budget` 与 `resources`。每个资源记录 `key`、`priority`、`contributor`、`file`、`version`、`digest`、`required`、`enabled`。`digest` 是文件正文（UTF-8、统一换行、去掉首尾空白后）的 `sha256:<hex>`；修改正文后同步更新该资源的 `digest` 和 `version`，发布时核对 `bundle_version` 与 `release_seq`。
- **业务提示词（30 层，三份必选）**：`BUSINESS.md` 写业务定义（范围、术语、判断口径、例外）；`WORKFLOW.md` 写办理流程（必要输入、取数顺序、工具条件、失败与转交）；`OUTPUT.md` 写交付规范（字段、单位、排序、示例）。三份文件在清单中按 BUSINESS → WORKFLOW → OUTPUT 列出；任一缺失或为空则整组不通过。
- **`requirements`（可选）**：按名称注册的要求模板，例如 `requirements/alarm_report.md`，声明为 `requirements={"alarm_report": "requirements/alarm_report.md"}`；运行期通过 `run.render_prompt("alarm_report", ...)` 渲染并交给 `run.update_prompt(requirements=...)`。
- **`compression`（可选）**：自定义历史压缩提示词的相对路径；兼容 `{current_time}` 时间占位符。

## 框架托管的内容

以下段落由框架按固定优先级自动加载，**请勿**在业务文件中重复编写：

1. 05 平台执行契约（`framework/prompts/platform/EXECUTION_CONTRACT.md`）；
2. 10 助手通用基线（`agent/PROFILE.md` → `SOUL.md` → `AGENTS.md`）；
3. 90 任务上下文（`runtime/TASK_CONTEXT.md`，仅渲染 `current_date`、`timezone` 两个平台可信变量）；
4. 本次业务要求、运行环境、知识检索与引用、可用能力等动态段。

框架在 10 与 90 层之间插入业务提示词。日期和时区由平台任务上下文提供。任务上下文段可在清单里 `enabled: false` 关闭（该项 `required` 必须为 `false`）。

## 占位符与启动校验

- 模板仅支持严格字面占位符 `{{key}}`（`key` 为 ASCII 标识符），不求值、不二次展开；正文可直接书写 JSON 单花括号。
- 压缩提示词和静态的 05/10/30 层不接受 `{{...}}`；`requirements` 模板按运行参数严格渲染。
- 应用启动与生产预检会校验清单字段、路径边界（禁止越出根目录或经符号链接越界）、UTF-8 编码、非空内容、优先级与贡献器、摘要以及整组渲染预算。
- 候选校验失败不会替换当前有效版本；每次运行绑定开始时的不可变快照。
- `BusinessApp.prompts` 与显式 `AgentData.system_prompt` 互斥。仅显式设置 `compression` 时才与自定义 `ContextConfig.compression_prompt` 冲突。
