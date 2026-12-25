# 06: 输出类型选择、结构化终稿直出与受保护业务终稿渲染扩展

Status: done

Blocked by: [02: 嵌入式三态对话入口、右下角 AI 悬浮球与跨入口会话接续](02-embedded-entries-widget-and-host-binding.md), [05: 知识引用角标、悬停出处预览与单文档原文两段式鉴权隔离](05-knowledge-citations-and-original-auth.md)

## 交付目标

当业务助手注册了输出类型时，用户可在输入框工具栏左下角通过轻量的「回答格式」胶囊按需选择结构化输出类型（未注册输出类型的默认助手完全不显示该控件），嵌入式宿主页面也可通过会话绑定预设默认输出类型；运行成功完成后，无论伴随说明正文还是正文为空字符串的纯结构化运行，结构化终稿都会在对话回答区直接渲染为层次清晰的分组字段卡片，支持字段级知识引用角标预览与一键复制 JSON，且在运行未完成或失败时绝不把普通正文里的 JSON 文本误当作正式终稿；业务前端开发者还可在受模板升级保护的渲染器目录中按 `output_type` 定制专属业务卡片，异常时自动安全回退。

## 分工与接口

衔接 `02` 的嵌入式宿主绑定与输入舱工具栏，以及 `05` 的知识引用角标与资料面板，打通输出类型发现、请求发起、终态权威快照同步、通用分层字段卡片（含 RFC 6901 JSON Pointer 引用挂载）及受升级保护的 `OutputRenderer` 插槽。

- **规格依据**：[故事 38～41](../spec.md#user-stories) · [决策 6](../spec.md#implementation-decisions) · [验收清单 UI06、UI07（结构化字段引用部分）](../spec.md#验收清单)
- **设计依据**：[模块与接口 §1、§3.1](../design.md#模块与接口) · [数据结构 §1](../design.md#数据结构) · [关键流程 §1、§3.3、§3.4](../design.md#关键流程) · [测试设计 §2.1、§3](../design.md#测试设计)

### 关键契约与边界约束

- **输出类型显隐、绑定预设与重试兼容**：读取 `AppInfo.output_types: { name, description }[]`；为空数组时隐藏「回答格式」胶囊；非空时默认提供「普通回答」（不传 `output_type`）与各已注册类型（展示名称与描述）。`useChatBinding` 支持 `outputType?: string` 预设该绑定会话的默认选择（宿主切换 `key` 或 `outputType` 时同步更新默认项，用户发问前仍可手动切换）。对历史运行执行重试继续调用无请求体的重试接口，若原 `output_type` 已下线返回 `409`，通过轻提示展示后端返回的明确原因。
- **权威终稿判定与字段级引用路径匹配**：收到 `run.ended`（及断线重连）时重读权威运行数据同步 `output_type`、`structured_output` 与 `citations`。仅当 `status === "completed" && structured_output !== null` 时渲染终稿卡片（有正文时排在正文下方，空正文 `answer === ""` 时直接作为回答主体并提供「复制 JSON」）；运行进行中或失败／停止结束时若 `output_type` 非空仅展示目标格式状态标记，严禁解析 `answer` 中的 JSON 字符串冒充终稿。默认 `StructuredCard` 递归渲染嵌套对象与数组（准确表达 `{}`、`[]`、布尔值、数值与长文本），按 RFC 6901 编码路径（根 `""`、字段 `/risk_level`、数组项 `/layers/0/action`）匹配 `citation.paths` 挂载 `05` 的可交互引用角标 `[n]`。
- **受升级保护的 `OutputRenderer` 扩展**：核心层导出 `OutputRenderer` 与 `OutputRenderContext`，受保护目录 `frontend-module/renderers/index.ts` 新增导出 `businessOutputRenderers`（默认空数组，保持仅 `import type` 核心层以通过导入门禁），`ChatProvider` 支持 `outputRenderers`；传入经 `structuredClone` 隔离的 `output` 与 `citations`，未匹配或渲染抛错时由组件错误边界自动回退至默认 `StructuredCard`，且卡片外围始终保留本轮 `已参考 N 份资料` 汇总与 JSON 复制入口。

## 验收

本单完整承接 `UI06`，并闭环 `UI07` 的结构化终稿字段路径引用验收。

- [x] **UI06 输出类型胶囊显隐、手动选择、宿主绑定预设与下线重试 `409` 提示**：对比验证未注册 `output_types` 时输入舱不显示格式控件，注册后可查看类型描述并在「普通回答」与目标类型间切换；在嵌入式宿主测试页验证 `useChatBinding({ outputType })` 默认选中预设类型且支持手动改选；模拟原输出类型下线后重试返回 `409`，确认界面展示清晰的不可重试原因提示。
- [x] **UI06 结构化终稿直出、纯结构化空正文运行与未完成／失败防伪隔离**：扩展浏览器联调测试夹具验证「说明正文 + 结构化终稿」与 `answer === ""` 纯结构化运行均直接渲染分层字段卡片（含空数组／空对象／布尔值展示与一键复制格式化 JSON）；构造普通正文输出 JSON 字符串但运行失败（`FAKE_JSON_FAIL`）或尚未完成的场景，确认界面绝不将其渲染为结构化终稿卡片。
- [x] **UI06 自定义 `OutputRenderer` 错误边界回退与 UI07 字段级 `paths` 引用角标**：验证包含根路径 `""` 与嵌套 JSON Pointer 字段路径的 `citations` 在默认 `StructuredCard` 对应标题／字段旁准确渲染 `[n]` 角标并复用悬停预览与实时原文鉴权；分别注册正常渲染与故意抛错的 `OutputRenderer`（同时核验受保护 `renderers/` 导入门禁通过），确认正常接管专属视图且保留引用汇总，抛错时平滑回退到默认通用字段卡片而不影响整轮对话。

## 验证记录

2026-12-24 在 `wt-06`（分支 `feat/chat-assistant-ui-06`，预留端口 `BROWSER_PORT=18761`、`BROWSER_HOST_PORT=18762`）完成以下分级验证：

1. **静态导入门禁、TypeScript 编译与 Vite 生产构建**：
   - 命令：`npm run build`（执行 `node scripts/check-imports.mjs && tsc --noEmit && vite build`）
   - 结果：通过（含 `renderers/index.ts` 仅 `import type { OutputRenderer, ToolRenderer } from "../core"` 门禁校验与 `katex`/`mermaid` 独立分包产出）。
2. **协议与交互契约套件（`contract.spec.ts`）**：
   - 命令：`BROWSER_PORT=18761 npx playwright test --config playwright.contract.config.ts tests/framework/contract.spec.ts`
   - 结果：`62 passed`（新增验证空 `output_types` 隐藏格式胶囊、非空选择与切回、嵌入式 `useChatBinding({ outputType })` 预设/改选/切 key 与 `resetChatIdentity()` 复位、下线输出类型重试无请求体 `409` Toast 提示、混合与纯结构化空正文终稿、RFC 6901 根路径 `""` 与转义路径 `/layers/0/a~1b~0` 字段引用角标及单文档 `403` 隔离、失败/运行中伪 JSON 防伪与目标格式标记、`OutputRenderer` `structuredClone` 隔离及抛错回退）。
3. **真实后端浏览器端到端套件（`chat.spec.ts` + `embedded.spec.ts`）**：
   - 命令：`BROWSER_PORT=18761 BROWSER_HOST_PORT=18762 npx playwright test tests/framework/chat.spec.ts tests/framework/embedded.spec.ts`
   - 结果：`41 passed`（扩展 `backend/tests/browser_service.py` 注册 `OutputType(name="risk_analysis", description="设备风险评估", schema=RiskAnalysisModel)` 与 `after_result`，端到端覆盖 `TEXT_AND_STRUCTURED`、`PURE_STRUCTURED` 嵌套字段/空集合/布尔值与真实字段级引用及 `/original` 两段式鉴权、`FAKE_JSON_FAIL`、`STRUCTURED_CUSTOM`、`STRUCTURED_THROW`、模拟下线类型重试 `409`，以及嵌入式 340px 面板预设输出类型与页面上下文胶囊并存零横向溢出）。
