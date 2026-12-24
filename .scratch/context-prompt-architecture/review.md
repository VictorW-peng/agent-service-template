# 评审记录

## 评审摘要

- 当前轮次　2 / 3（无追加轮次）
- 本次操作　增量复审
- 评审结论　**正式评审通过**（适用版本：分支 `feat/context-prompt-architecture`，基线 `1120a99` + 当前工作区未提交的 `context-prompt-architecture` 改动）
- 未解决阻塞项　0 个（其中待复验 0 个；`R01` 已复验通过）
- 非阻塞建议　1 个保留：`R05`（P2，合理保留不阻塞；原 `R02`–`R04` 已顺带优化并复核无回归）
- 必要验收　8 / 8 通过（`CP01`–`CP08` 全部复核通过；`CP08` 含 1 项需 Docker 环境的跳过用例）
- 下一步　结束评审。提交前请将工作区中无关特性改动（`.scratch/chat-assistant-ui/`、`docs/adr/0028-*`、`docs/prototype/*`）与本特性分离；向 `main` 创建 PR 前按项目约定在本地完成完整离线 Python 测试，并运行 `/doc-sync context-prompt-architecture` 同步现行文档、关闭 `spec.md` 并随 PR 归档本 `review.md`。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P1 | 已通过 | 依据：[spec.md](spec.md) 实现决策第 3、5 节与 Out of Scope（重构保持既有行为等价），原实现（`agentscope/prompt.py` 与 `business/agent.py`）均通过 `Path.read_text()` 读取 `.md` 并由 Python 通用换行符自动规范化为 LF。新实现 `backend/app/framework/extensions.py::read_prompt_file` 改用 `resolved.read_bytes().decode("utf-8-sig")` 且未规范化换行符；`backend/.gitattributes` 仅固定 `*.sh text eol=lf`。触发条件：在 Windows 默认 Git 配置（`core.autocrlf=true`）检出模板，或业务开发者在 Windows 编辑器中以 CRLF 保存 `agent.md`、`requirements/*.md`、`compression.md` 时。 | 多行框架模板（`common.md`、`environment.md`、`knowledge_base.md`、`capabilities_section.md`、`business_data.md`、`knowledge_fragments.md`、`history_citations.md`）及多行业务提示词会把 `\r\n` 原样带入系统提示词和运行期上下文消息，与编排层 `"\n\n".join(...)` 混用形成混合行尾，并导致 `"本次业务数据，仅作分析依据\n"`、`"知识片段\n"` 等跨平台行为回归。 | 在 `read_prompt_file` 中将 `\r\n` 与 `\r` 统一规范化为 `\n`（或使用等价的通用换行读取），在 `backend/tests/framework/fast/test_prompts.py` 补充含 CRLF/CR（及 UTF-8 BOM）提示词文件的读取用例验证统一输出 LF，并复跑 `tests/framework/fast/test_prompts.py` 与 `tests/framework/test_context_prompts.py`。 |
| R02 | P2 | 已处理 | `backend/app/framework/agentscope/context/prompts/assets.py::CompiledPrompts` 持有 `framework: FrameworkTemplates`，但运行时 `sections.py` 与 `wrappers.py` 始终通过全局缓存函数 `framework_templates()` 读取，未使用已编译对象上的 `framework` 字段。 | 不影响现网行为（生产仅用默认 `TEMPLATES_ROOT`），但存在轻微双轨状态与测试隔离冗余。 | 可选：清理未使用的字段，或在编排层统一消费已编译的 `FrameworkTemplates`。 |
| R03 | P2 | 已处理 | `backend/app/framework/agentscope/context/prompts/assets.py::compile_prompts` 校验 `compression_prompt` 冲突时同时检查 `model_fields_set` 与默认值差异，而校验 `system_prompt` 冲突时仅检查 `"system_prompt" in business.agent.model_fields_set`。 | 常规 Pydantic 构造、赋值与 `model_copy` 均可正确触发冲突，仅在绕过字段追踪的低层修改时存在微小不对称。 | 可选：为 `system_prompt` 冲突判断补充默认值比对以保持对称。 |
| R04 | P2 | 已处理 | `backend/app/framework/extensions.py::_parse_prompt_template` 与 `read_prompt_file` 均拦截 `\x00`，但 `render_template` 未校验运行期参数 `value` 中的 NUL 字节。 | 运行期若误传含 `\x00` 的字符串参数，不会在渲染入口被及时拒绝。 | 可选：在 `render_template` 的参数类型校验后追加 `"\x00" in value` 检查并补测。 |
| R05 | P2 | 建议 | `backend/app/business/prompts/agent.md` 当前为单行中文句（配合 `README.md` 可直接运行），未展开轻量化结构骨架（如角色定位 / 回答原则 / 边界说明）。 | 不影响功能与既有验收项，但结构化小标题对新业务团队上手更有引导性。 | 可选：在保持简短可运行的前提下为 `agent.md` 补充轻量结构分段。 |

## 评审历史

### 第 1 轮 · 首次评审

- 比较基准与交付版本　目标分支 `main`（`1120a99`），当前分支 `feat/context-prompt-architecture`，共同祖先 `1120a99`，HEAD 尚无新提交，全部实施改动位于工作区未提交文件（涉及 `backend/app/bootstrap.py`、`backend/app/extensions.py`、`backend/app/framework/extensions.py`、`backend/app/framework/config/paths.py`、`backend/app/framework/agentscope/`、`backend/app/framework/agentscope/context/prompts/`、`backend/app/business/`、`backend/tests/framework/` 及领域文档 `docs/GLOSSARY.md`、`docs/adr/0027-context-prompt-architecture.md`、`docs/current/README.md`）。注：工作区同时存在无关特性的未提交/未跟踪文件（`.scratch/chat-assistant-ui/`、`docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md`、`docs/prototype/preview.py`、`docs/prototype/web-app.html`），本次评审未纳入，提交前须拆分隔离。
- 检查范围与证据　
  - **需求与设计**：逐项对照 [spec.md](spec.md)、[ADR 0027](../../docs/adr/0027-context-prompt-architecture.md)、[ADR 0012](../../docs/adr/0012-system-prompt-ownership.md) 与 [GLOSSARY.md](../../docs/GLOSSARY.md) 核查全部新增与修改文件及 20 份框架 `.md` 模板。文码分离、上下文归属、单向依赖、六段系统提示词编排、运行期包装解耦、`BusinessPrompts` 声明与 `Run.render_prompt` 正交入口、冲突检测与向后兼容、以及零依赖严格 `{{key}}` 渲染总体实现干净、字符语义与旧版等价。
  - **质量与失败路径**：发现 1 项跨平台阻塞缺陷 `R01`（`read_prompt_file` 丢失原 `Path.read_text` 的 CRLF→LF 换行规范化）及 4 项非阻塞建议 `R02`–`R05`。
  - **独立回归与验收复核**：
    1. 框架提示词、编排、扩展、知识检索、上下文窗口、观测与预检套组（`tests/framework/fast/test_imports.py`、`tests/framework/fast/test_prompts.py`、`tests/framework/test_context_prompts.py`、`tests/framework/test_extensions.py`、`tests/framework/test_business_context.py`、`tests/framework/test_runs.py`、`tests/framework/test_model_observation.py`、`tests/framework/test_context_window.py`、`tests/framework/test_context_readback.py`、`tests/framework/test_context_retention.py`、`tests/framework/test_knowledge_auto.py`、`tests/framework/test_knowledge_structured.py`、`tests/framework/test_knowledge_history.py`、`tests/framework/test_structured_results.py`、`tests/framework/test_preflight.py`，其中 `test_preflight.py` 从 `backend/` 目录复跑）：290 passed（含 79 subtests）。
    2. 溯源与预算套组（`tests/framework/test_context_provenance.py`、`tests/framework/test_complete_budget.py`）：15 passed。
    3. 生命周期、发布与模板发版脚本套组（`backend/scripts/tests/test_lifecycle.py`、`backend/scripts/tests/test_release.py`、`scripts/tests/test_release_template.py`）：45 passed, 1 skipped（Docker）。
    4. 静态扫描 `backend/app/**/*.py` 与 `backend/scripts` / `scripts` / `examples` / `backend/tests`：确认无残留硬编码框架提示词或旧路径（`prompt.py` / `common.md` / `prompts/system.md`）引用。
- 结论与依据　**评审未通过**。存在 1 个未解决阻塞项 `R01`（P1），其余 `CP01`、`CP02`、`CP03`、`CP05`、`CP06`、`CP07`、`CP08` 复核通过，`CP04` 待 `R01` 修复并补充 CRLF 规范化验证后复验；另有 `R02`–`R05` 为非阻塞建议。

### 第 1 轮修复（实施方）

- 修复版本　分支 `feat/context-prompt-architecture` 当前工作区未提交改动（基线 `1120a99`）。
- 修复内容　
  - **R01（待复验）**：在 `backend/app/framework/extensions.py::read_prompt_file` 解码后统一规范化换行符（`.replace("\r\n", "\n").replace("\r", "\n")`）；在 `backend/tests/framework/fast/test_prompts.py` 新增含 UTF-8 BOM + CRLF/CR 的 `read_prompt_file` 用例及多行 CRLF `instructions` / `requirements` / `compression` 的 `compile_prompts` 用例。
  - **R02（顺带优化）**：移除 `backend/app/framework/agentscope/context/prompts/assets.py::CompiledPrompts` 中未使用的 `framework` 字段，`compile_prompts` 仍保留启动期/预检磁盘模板校验。
  - **R03（顺带优化）**：`compile_prompts` 对 `AgentData.system_prompt` 冲突校验补充默认值比对（`model_fields_set` 或 `!= AgentData.model_fields["system_prompt"].default`），与 `compression_prompt` 对称，并在 `test_prompts.py` 补充 `AgentData.model_construct` 覆盖用例。
  - **R04（顺带优化）**：`backend/app/framework/extensions.py::render_template` 追加运行期参数值 `\x00` 检查，并在 `test_prompts.py` 补充拦截用例。
  - **R05（说明）**：`backend/app/business/prompts/agent.md` 保持精简单行中文骨架，避免超出既有紧窗口预算测试（`test_context_provenance.py` / `test_complete_budget.py`）的令牌基线。
- 验证结果　在 `backend/` 运行 `.\service.ps1 test -q tests/framework/fast/test_prompts.py tests/framework/fast/test_imports.py tests/framework/test_context_prompts.py`：44 passed, 45 subtests passed。

### 第 2 轮 · 增量复审

- 比较基准与交付版本　沿用目标分支 `main`（`1120a99`），复查分支 `feat/context-prompt-architecture` 当前工作区未提交的修复改动（涉及 `backend/app/framework/extensions.py`、`backend/app/framework/agentscope/context/prompts/assets.py`、`backend/tests/framework/fast/test_prompts.py`）。工作区仍包含第 1 轮已说明的无关特性文件（`.scratch/chat-assistant-ui/`、`docs/adr/0028-*`、`docs/prototype/*`），未纳入本特性。
- 检查范围与证据　
  - **R01 复验（已通过）**：核对 `backend/app/framework/extensions.py::read_prompt_file` 已在 UTF-8-SIG 解码与 NUL 检查后执行 `.replace("\r\n", "\n").replace("\r", "\n")`；核对 `backend/tests/framework/fast/test_prompts.py` 新增 UTF-8 BOM + CRLF/CR 读取用例与多行 CRLF `instructions` / `requirements` / `compression` 编译用例，覆盖 `CP04` 缺口。
  - **顺带优化核查（R02–R04）**：核对移除未使用的 `CompiledPrompts.framework` 仍保留启动期磁盘模板校验、`AgentData.system_prompt` 冲突对称比对与 `model_construct` 用例、`render_template` 运行期参数值 NUL 字节拦截与用例，均干净无回归；`R05` 保留不阻塞。
  - **独立定向复跑**：在 `backend/` 运行 `.\.venv\Scripts\pytest.exe -q --tb=short tests/framework/fast/test_prompts.py tests/framework/fast/test_imports.py tests/framework/test_context_prompts.py tests/framework/test_preflight.py`：75 passed, 45 subtests passed；结合第 1 轮未受影响路径的有效回归证据，`CP01`–`CP08` 全部满足。
- 结论与依据　**正式评审通过**。阻塞项 `R01` 已复验通过，未引入新缺陷，必要回归与验收 `CP01`–`CP08` 均有通过证据（`CP08` 含 1 项需 Docker 环境的跳过用例），保留非阻塞建议 `R05`。结束评审。
