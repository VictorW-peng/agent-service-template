# 04: 渐进式工具步骤条、五类结果展示状态、保密边界与可选调试模式

Status: done

Blocked by: [01: 自包含主题底座、独立完整对话页与重试分支原地切换](01-standalone-chat-theme-and-retry-branches.md)

## 交付目标

普通对话用户在日常无工具问答中只看到干净的提问与回答，不再面对常驻「运行详情」抽屉或任何工程运行编号；当助手调用工具调查时，回答上方在执行期展示微光动态进展，生成回答后自动收起为单行步骤摘要，用户按需点开即可看清每项工具的执行成败与五类公开结果展示状态（不会把按规则隐藏或数据超限误判为查无记录）；当单次运行超出用量预算失败时，页面给出清晰公开提示并保留已生成内容，全程严守零 Token 与零审计明细暴露；研发联调人员仅在显式开启调试模式时才可在消息操作栏查看并复制运行号、会话号与调用标识。

## 分工与接口

在 `01` 的单轮问答视图与协议核心之上，移除旧版 `RunDetails` 抽屉，补齐 `ToolCall.output_status` 全链路归并、自动收起的 `StepTrace` 步骤条、用量预算超限保密回归与按需挂载的 `DebugPopover`。

- **规格依据**：[故事 19～24](../spec.md#user-stories) · [决策 3](../spec.md#implementation-decisions) · [验收清单 UI04、UI09（用量保密边界部分）](../spec.md#验收清单)
- **设计依据**：[模块与接口 §1、§3.1](../design.md#模块与接口) · [数据结构 §1](../design.md#数据结构) · [测试设计 §2.2、§3](../design.md#测试设计)

### 向后续工单交付的共享契约

- **工具展示状态与自定义渲染隔离**：协议核心在会话快照、单次运行详情与 `tool.*` SSE 增量事件中完整保留 `output_status`（`available` | `hidden` | `truncated` | `too_large` | `conversion_failed` | `null`）；仅在 `available`（含兼容 `output_status` 为空且 `output` 非空）与支持截断展示的 `truncated` 状态下，向业务 `ToolRenderer` 传入经 `structuredClone` 隔离的只读副本（含 `output_status`），渲染器返回 `null` 或抛错时由组件错误边界降级至格式化文本／JSON（其中 `[]` 与 `{}` 明确呈现为有效空结果）；`hidden`、`too_large`、`conversion_failed` 直接渲染对应规范说明且绝不调用 `ToolRenderer`；调用本身失败、被拒或超时且无公开输出时仅显示执行状态。
- **步骤轨迹扩展槽位**：`StepTrace` 支持与 `07` 的已解决操作确认紧凑只读条目按发生顺序共同收纳在回答上方的过程轨迹中（当一轮运行既无公开工具调用也无确认记录时不渲染步骤条）。
- **调试模式门禁与观测保密红线**：仅当 `<ChatProvider debug={true} />` 或本地开发环境下 URL 查询串含 `debug=1` 时挂载 `DebugPopover`（展示并支持复制 `run_id`、`session_id`、运行状态码、`base_run_id`、`context_head_run_id`、`retry_of_run_id` 及工具 `tool_call_id`、`source`、`invocation_id`）；常规模式与调试模式下均严禁读取或展示任何 Token 数、模型请求次数、预算额度或内部审计字段。

## 验收

本单完整承接 `UI04`，并完成 `UI09` 中单次用量预算上限失败与观测保密边界的端到端验证。

- [x] **UI04 普通用户去工程化与自动收起工具步骤条**：在浏览器验证未调用工具的普通问答不渲染步骤条，且默认界面无「运行详情」按钮／抽屉、DOM 中不暴露 `run_id`、`session_id`、`tool_call_id` 或 `invocation_id`；验证工具执行期间步骤条微光高亮当前进展，进入稳定正文输出或运行终态后自动收起为单行步骤摘要（存在失败或被拒调用时在摘要旁给出状态提示）。（通过 `contract.spec.ts` 与 `chat.spec.ts` 端到端验证）
- [x] **UI04 五类工具结果展示状态与自定义 `ToolRenderer` 错误边界**：扩展浏览器联调测试夹具构造五类 `output_status` 及空集合／渲染异常场景，在浏览器展开步骤条逐一验证：`available`（正常触发自定义 `ToolRenderer`、渲染器抛错自动回退默认展示、`[]` 与 `{}` 明确显示有效空结果）、`truncated`（展示截断内容并固定附带截断标记）、`hidden`（“结果已按业务规则隐藏”）、`too_large`（“结果数据量过大，未在对话中展示”）、`conversion_failed`（“公开结果转换失败，无法展示”）以及无公开输出的失败调用状态均准确无误。（通过 `browser_service.py` `OUTPUT_STATUS_MATRIX`、`chat.spec.ts`、`contract.spec.ts` 与 `embedded.spec.ts` 验证）
- [x] **UI04 可选研发调试模式与 UI09 用量预算保密边界**：验证显式开启 `debug`（属性或开发态 `?debug=1`）后可在消息底部点开调试浮层查看并一键复制运行号、会话号、上下文起点指针与工具调用标识；构造触达单次用量预算上限失败的运行，验证页面展示友好公开错误提示并完整保留已保存正文与公开工具步骤，同时扫描常规态与 `debug` 态页面文本及网络公开响应确认零 Token 用量、模型调用次数、预算额度与内部审计泄露。（通过 `browser_service.py` `BUDGET_EXCEEDED`、`chat.spec.ts` 与 `contract.spec.ts` 验证）

## 验证记录

- 静态导入检查、TypeScript 类型检查与 Vite 生产构建：`npm run build`（`node scripts/check-imports.mjs && tsc --noEmit && vite build`）通过。
- 契约浏览器测试：`BROWSER_PORT=18757 npm run test:contract`（`test-host/tests/framework/contract.spec.ts`）52/52 通过。
- 完整页端到端浏览器测试：`BROWSER_PORT=18757 BROWSER_HOST_PORT=18758 npx playwright test tests/framework/chat.spec.ts` 13/13 通过（覆盖 `LOOKUP_PAIR` 微光进展与自动收起、`OUTPUT_STATUS_MATRIX` 五类 `output_status` + `[]`/`{}` + 自定义 `ToolRenderer` 正常与抛错回退、`BUDGET_EXCEEDED` 用量上限失败保留部分正文与工具且零 Token/审计泄露、`?debug=1` 调试浮层复制与普通模式零 ID 暴露）。
- 关联回归测试：`BROWSER_PORT=18757 BROWSER_HOST_PORT=18758 npx playwright test tests/framework/embedded.spec.ts tests/framework/reading.spec.ts` 28/28 通过。
