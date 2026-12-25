# 评审记录

## 评审摘要

- 当前轮次　1 / 3（追加轮次：0）
- 本次操作　首次评审
- 评审结论　**正式评审通过**（适用版本：分支 `feat/chat-assistant-ui` 提交 `8cc56c2`，本特性交付路径无未提交工作区改动）
- 未解决阻塞项　0 项（待复验 0 项）
- 非阻塞建议　2 项（R01、R02）
- 必要验收　9 / 9 项通过（`UI01`～`UI09`，对应工单 `01`～`07` 共 21 项验收子项全部通过；明确取消 0 项、失败 0 项、证据缺口 0 项）
- 下一步　结束评审。交接实施／收尾方在向 `main` 创建 PR 前完成本地完整离线 Python 测试，并执行 `/doc-sync chat-assistant-ui` 同步现行模块文档（含 R01）、将 [spec.md](spec.md) 设为 `Status: done` 后连同本 `review.md` 一并提交合入。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P2 | 建议（待 `/doc-sync` 收尾同步） | [规格收尾说明](spec.md#further-notes) 与 [ADR 0028](../../docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md)。当前 [网页对话现行文档](../../docs/current/web-chat.md)、[业务开发指南](../../docs/business-agent.md#宿主前端的四处接入点)、[功能清单](../../docs/feature-catalog.md) 及 [现行文档索引](../../docs/current/README.md) 仍保留任务 05 时期的 `antd`／`react-markdown` 依赖说明、常驻「运行详情」抽屉描述及旧版总包静态脚本预算表述。 | 不影响当前特性代码行为与构建回归；若收尾漏同步文档，宿主接入方阅读旧指南时可能多装已移除的旧依赖。 | 执行 `/doc-sync chat-assistant-ui` 时同步刷新上述文档中的配套依赖清单、`ChatWidget`／`businessOutputRenderers` 扩展说明、首屏主包 + 富媒体异步分包评估口径，并将 `ADR 0028` 索引状态更新为现行已实现。 |
| R02 | P2 | 建议（可选清理） | [style.css](../../frontend-module/style.css#L623) 仍保留已删除组件的 `.details pre` 与旧版 `.agent-chat-root.chat-drawer > button` 选择器（第 984 行）；[provider.tsx](../../frontend-module/core/provider.tsx#L42) 的本地开发 URL `?debug=1` 判定目前匹配 `localhost` 与 `127.0.0.1`，未包含 IPv6 回环 `[::1]`。 | 旧选择器已被 `.emb-drawer-frame` 与 `EmbeddedHeader` 覆盖且仍限定在 `.agent-chat-root` 作用域内，无全局样式污染；IPv6 本地地址可通过 `<ChatProvider debug />` 开启调试，不影响功能交付。 | 可选在后续维护中移除上述未命中选择器，并在 `readUrlDebugFlag` 中补充 `location.hostname === "[::1]"`，运行 `npm run build` 验证。 |

## 评审历史

### 第 1 轮 · 首次评审 · 2026-12-25

- **比较基准与交付版本**
  - 目标分支 `main`，共同祖先 `e0c7333b6c3e07f7c50bc80465b8be3ec4db73dd`，实施分支 `feat/chat-assistant-ui` HEAD 提交 `8cc56c2`（共 20 个提交，修改 67 个本特性相关文件）。
  - `git diff --check main...HEAD` 通过；`git diff HEAD -- frontend-module test-host backend .scratch/chat-assistant-ui docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md docs/prototype` 为空（工作区中另有其他并行任务未提交的 `0029`/`0030` 规划文档，与本特性路径完全隔离）。
  - 确认 `backend/app/` 正式运行时零改动（`git diff --name-status main...HEAD -- backend/app` 为空），仅扩展 [browser_service.py](../../backend/tests/browser_service.py) 浏览器联调回环夹具。

- **检查范围与证据**
  - **需求与设计核对**：对照 [spec.md](spec.md)（42 条用户故事、8 项实现决策、`UI01`～`UI09`）、[design.md](design.md)、[ADR 0028](../../docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md)（及关联 ADR 0007、0015、0016、0019、0021、0023、0024、0025、0026）与工单 [01](issues/01-standalone-chat-theme-and-retry-branches.md)～[07](issues/07-inline-operation-confirmation-and-resilience.md)，沿独立完整页（`ChatPage`）和三类嵌入式入口（`ChatWidget`、`ChatDrawer`、`ChatPanel`）逐条追踪请求、SSE 增量归并、重试分支选择、富媒体语法树渲染、工具展示状态、知识引用两段式原文鉴权、结构化终稿直出与单次操作确认完整链路。
  - **架构边界与质量安全核查**：
    - `core → components → renderers` 单向依赖、`core/stream.ts` 仅导入 `./types`、彻底移除 `antd`／`react-markdown` 以及受保护目录 [renderers/index.ts](../../frontend-module/renderers/index.ts) 仅 `import type` 核心层均由 [check-imports.mjs](../../test-host/scripts/check-imports.mjs) 与 [imports.mjs](../../test-host/tests/framework/imports.mjs) 强制锁定。
    - 全部样式收敛于 `.agent-chat-root`、`.ag-launcher-fab` 与 `.ag-float-portal` 作用域下，无宿主全局标签污染；业务 `ToolRenderer` 与 `OutputRenderer` 入参均经 `structuredClone` 隔离并包裹组件级 `ErrorBoundary`。
    - 富媒体与外链安全：Markdown HTML 节点按纯文本转义渲染，链接与原文跳转校验安全协议并附 `noopener,noreferrer`，KaTeX 强制 `trust: false`，Mermaid 强制 `securityLevel: "strict"`、危险标签预转义与模块内串行主题渲染队列。
    - 权限与保密隔离：[api.ts](../../frontend-module/core/api.ts) 的 `openCitationOriginal` 不缓存 URL，对单文档 `403`/`503` 先调用 `verify()`（`GET /app`）区分单文档拒绝与全局准入丧失；常规视图与 `?debug=1` 调试浮层均严守 [ADR 0024](../../docs/adr/0024-run-usage-and-tool-audit.md) 零 Token、调用次数、预算额度及内部审计暴露边界。
  - **评审实测验证（Windows，Node / Vite 8.2.1 / TypeScript 6.0.3 / Playwright 1.59.1 / Python 3.13）**：
    - 静态导入检查、TypeScript 编译与生产分包构建：在 `test-host/` 执行 `npm run build`（`node scripts/check-imports.mjs && tsc --noEmit && vite build`）通过（耗时 21.28s）；首屏主包 `index-TFKa6zJe.js`（393.82 kB / gzip 120.33 kB），`katex-DhON-x74.js`、`katex-DEcVZfaU.css`、`MermaidView-CFQrDijA.js`、`mermaid.core-BtZEPbvc.js`、`micromark-extension-llm-math-DxsSRu_h.js` 与各 `prism-*.js` 均拆分为独立异步 chunk。
    - 前端协议与离线原型契约套件：`BROWSER_PORT=18771 npx playwright test --config playwright.contract.config.ts tests/framework/contract.spec.ts --reporter=line` —— **65 / 65 通过**（覆盖两份静态原型离线零报错打开及全部流式、主题、步骤、引用、终稿与确认契约）。
    - 真实后端回环端到端浏览器套件：`BROWSER_PORT=18771 BROWSER_HOST_PORT=18772 npx playwright test --reporter=line`（覆盖 `chat.spec.ts`、`embedded.spec.ts`、`reading.spec.ts`、`streaming.spec.ts`）—— **67 / 67 通过**（耗时 2.1m）。
    - 模板交付与后端导入边界校验：`backend\.venv\Scripts\python.exe -m pytest scripts/tests/test_release_template.py backend/tests/framework/fast/test_imports.py -q` —— **11 / 11 通过**（含 54 个子测试，耗时 16.53s）。
  - **验收逐项匹配（9 / 9 项通过）**：
    - `UI01`（静态原型与构建分包门禁）：工单 [01](issues/01-standalone-chat-theme-and-retry-branches.md)、[03](issues/03-ast-rich-markdown-and-lazy-media.md) 记录与本轮 `npm run build`、`contract.spec.ts`、`streaming.spec.ts` 实测一致，通过。
    - `UI02`（独立完整页、时间分组、窄图标轨、`< m / n >` 分支与主题持久化）：工单 [01](issues/01-standalone-chat-theme-and-retry-branches.md) 记录与本轮 `contract.spec.ts`、`chat.spec.ts` 实测一致，通过。
    - `UI03`（嵌入式 `ChatWidget` 圆形 AI 悬浮球、可调宽 `ChatDrawer`、`ChatPanel`、`HistoryOverlay`、页面对象胶囊、宿主主题跟随与跨入口会话接续）：工单 [02](issues/02-embedded-entries-widget-and-host-binding.md) 记录与本轮 `embedded.spec.ts` 实测一致，通过。
    - `UI04`（移除常驻运行详情、自动收起 `StepTrace`、五类 `output_status` 与 `DebugPopover`）：工单 [04](issues/04-progressive-steps-output-status-and-debug.md) 记录与本轮 `contract.spec.ts`、`chat.spec.ts`、`embedded.spec.ts` 实测一致，通过。
    - `UI05`（语法树富媒体流式渲染、Prism 按需高亮、KaTeX／Mermaid 懒加载与流式容错、阅读滚动锚定）：工单 [03](issues/03-ast-rich-markdown-and-lazy-media.md) 记录与本轮 `reading.spec.ts`、`streaming.spec.ts` 实测一致，通过。
    - `UI06`（输出类型胶囊显隐与宿主绑定预设、混合／纯结构化终稿直出、伪 JSON 防伪、下线重试 `409` 与受保护 `OutputRenderer` 异常回退）：工单 [06](issues/06-output-types-and-structured-output-cards.md) 记录与本轮 `contract.spec.ts`、`chat.spec.ts`、`embedded.spec.ts` 实测一致，通过。
    - `UI07`（正文与结构化字段 RFC 6901 `paths` 引用角标、悬停／触屏预览卡、资料面板、强制依据等待态及 `/original` 实时鉴权与单文档 `403/404/503` 会话隔离）：工单 [05](issues/05-knowledge-citations-and-original-auth.md)、[06](issues/06-output-types-and-structured-output-cards.md) 记录与本轮 `contract.spec.ts`、`chat.spec.ts` 实测一致，通过。
    - `UI08`（内嵌非遮挡 `ConfirmCard`、实时倒计时与停止锁定、防连点与瞬态恢复、拒绝续答、双入口 `409`/`503` 自动快照同步、悬浮球待确认角标及决定／执行事实分层）：工单 [07](issues/07-inline-operation-confirmation-and-resilience.md) 记录与本轮 `contract.spec.ts`、`chat.spec.ts`、`embedded.spec.ts` 实测一致，通过。
    - `UI09`（Cookie／Bearer 双模式 `resetChatIdentity` 全状态清理、运行中撤权 `access.closed` 暂停与恢复、`object_denied` 保留会话、切回前台先核验身份及预算超限与零内部用量／审计泄露）：工单 [04](issues/04-progressive-steps-output-status-and-debug.md)、[07](issues/07-inline-operation-confirmation-and-resilience.md) 记录与本轮 `chat.spec.ts`、`embedded.spec.ts`、`streaming.spec.ts`、`contract.spec.ts` 实测一致，通过。

- **结论与依据**
  - **正式评审通过**（无未解决 P0／P1 阻塞项，`UI01`～`UI09` 全部验收与回归证据齐备；保留两项非阻塞建议 R01、R02，无需复审）。
