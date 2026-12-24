# MVP 任务 10 · 通用对话助手界面重构与交互补齐 技术设计

规格：[spec.md](spec.md)　·　架构决策：[ADR 0028](../../docs/adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md)　·　静态交互原型：[独立完整页](../../docs/prototype/web-app.html)、[嵌入式侧栏与面板](../../docs/prototype/chat-entries.html)

- 设计评审人：待填
- 计划工时：待填

### 规格与既有决策核对结论

对照 [spec.md](spec.md) 的八项实现决策、`UI01`～`UI09` 验收判据、[领域术语表](../../docs/GLOSSARY.md)及关联 ADR（0007、0015、0016、0019、0021、0023、0024、0025、0026、0028）：

- **无方向冲突或遗漏**：42 条用户故事与六项 MVP 能力（`M01-02`、`M02-01`～`M02-05`）均在下方模块接口、状态转移和测试切缝中有明确落点；后端 `backend/app/` 正式运行时协议保持零改动。
- **核心设计术语约定**：本文采用深模块（**Deep Module**）设计方法，统一以 **Module**（模块）、**Interface**（接口，含签名、不变量、时序与错误模式）、**Implementation**（内部实现）、**Seam**（切缝）、**Adapter**（适配器）、**Depth**（深度）、**Leverage**（调用方杠杆）和 **Locality**（维护局部性）描述架构。

---

## 模块与接口

### 1. 目标目录结构与依赖方向

保持 [ADR 0021](../../docs/adr/0021-split-delivery-and-subtree-mounting.md) 与 [`test-host/scripts/check-imports.mjs`](../../test-host/scripts/check-imports.mjs) 强制校验的单向切缝：

```text
frontend-module/
├── index.ts                          模块唯一默认入口（加载 ./style.css，导出 Provider、三大入口、Binding 与类型）
├── style.css                         作用域限定在 .agent-chat-root 与 .ag-float-portal 的 CSS 变量主题与基础排版
├── core/                             协议与状态深模块（仅依赖 React 运行时，零 UI / CSS / 第三方库依赖）
│   ├── index.ts                      核心层公开接口导出
│   ├── types.ts                      协议数据类型、渲染器契约、分支分组纯函数与标识工具
│   ├── transport.ts                  HTTP 请求与 fetch SSE 帧解析器、全局准入错误甄别
│   ├── api.ts                        绑定 viewer_key 的受保护请求、确认提交与两段式原文鉴权
│   ├── stream.ts                     仅依赖 ./types 的会话 SSE 增量状态机（正文预览、工具状态、确认事件）
│   ├── turns.ts                      按 original_run_id 聚合重试分支组、维护选中分支与活动尝试自动聚焦
│   ├── context.ts                    Identity、Bindings、ToolRenderers、OutputRenderers、Theme/Debug 上下文
│   ├── provider.tsx                  ChatProvider、ChatGate、resetChatIdentity、主题解析与焦点身份复核
│   └── hooks/
│       ├── paint.ts                  按 requestAnimationFrame 合并高频流更新并与身份复核屏障协同
│       ├── useSession.ts             快照读取、SSE 订阅、run.ended 终稿重读与指数退避重连
│       ├── useChatBinding.ts         宿主 key / context / sessionId / outputType 绑定管理
│       └── useConversation.ts        发送、停止、重试、输出类型选择、确认提交防重与原文打开动作协调
├── components/                       自包含界面模块（可导入 ./components/**、../core 及标准配套前端依赖）
│   ├── ChatPage.tsx                  独立完整对话页（时间分组侧栏、窄图标轨、会话搜索、外观切换、右侧资料栏）
│   ├── ChatPanel.tsx                 页面常驻内嵌面板（高区分度边框卡片、AI 品牌顶栏、独立新建与历史记录图标面板）
│   ├── ChatDrawer.tsx                右侧悬浮卡槽式侧栏（承载嵌入对话体、兼容受控开关与收起还原焦点）
│   ├── ChatWidget.tsx                右下角圆形 AI 悬浮触发球（带待确认/活动角标）+ 可在右下悬浮窗与右侧边栏间互切的悬浮助手
│   ├── EmbeddedHeader.tsx            嵌入态统一顶栏（左上 AI 品牌图标+助手名+会话副标题；右上新建对话、历史记录、停靠切换、最小化图标按钮）
│   ├── HistoryOverlay.tsx            嵌入容器内滑出的历史对话记录面板（搜索过滤、时间分组、会话切换与删除）
│   ├── ChatAccess.tsx                打开中与全局准入异常回退视图
│   ├── Conversation.tsx              完整页与嵌入态共用的对话主舞台、阅读短线与资料面板编排
│   ├── Sider.tsx                     时间分组会话栏、折叠窄控制轨与会话搜索弹窗
│   ├── MessageList.tsx               基于分支组的轮次流、自动滚底、上翻保持与阅读定位测量
│   ├── TurnItem.tsx                  单轮问答视图（用户气泡、工具步骤条、等待态、正文、终稿卡、确认卡、操作栏）
│   ├── Composer.tsx                  大圆角胶囊多行输入舱与按需显示的「回答格式」胶囊选择器
│   ├── StepTrace.tsx                 自动收起的工具与检索步骤条、五类 output_status 展示与 ToolRenderer 错误边界
│   ├── StructuredCard.tsx            通用分层 JSON Pointer 字段卡片、字段级引用角标与 OutputRenderer 错误边界
│   ├── ConfirmCard.tsx               内嵌单次操作确认卡片（实时倒计时、防连点锁定）与已解决决定/执行事实条
│   ├── Citations.tsx                 引用角标、视口自适应悬停预览卡、已参考资料汇总胶囊与资料列表（宽屏侧栏/窄屏内联）
│   ├── DebugPopover.tsx              仅在 debug 模式下挂载的运行/会话/上下文起点/调用号查看与复制浮层
│   ├── ui/                           零外部 UI 库依赖的自包含基础原语
│   │   ├── AnchoredLayer.tsx         基于 Portal + getBoundingClientRect 的视口防溢出悬停卡与下拉弹层
│   │   ├── Modal.tsx                 焦点捕获与 Esc 关闭的轻量模态框
│   │   └── Toast.tsx                 非阻塞状态与局部错误轻提示（替代旧版单行纯文本 notice）
│   └── markdown/                     语法树富媒体深模块
│       ├── RichMarkdown.tsx          流式节流 → mdast 解析 → AST 渲染主入口
│       ├── parseAst.ts               micromark + mdast（GFM、Math）解析与正文 [n] CitationNode 语法树注入
│       ├── CodeBlock.tsx             代码块顶栏（语言名、复制、mermaid 图表/代码切换）与 prismjs 按需高亮
│       ├── MathView.tsx              动态 import('katex') 懒加载与流式未闭合公式上一帧保持/源码回退
│       └── MermaidView.tsx           动态 import('mermaid') 懒加载、strict 安全转义、串行主题队列与流式前缀容错
└── renderers/                        子树三方合并受保护目录（仅允许 type-only 导入 ../core）
    └── index.ts                      导出 businessToolRenderers 与 businessOutputRenderers（默认均为空数组）
```

**构建与导入检查门禁约束**：
- `core/stream.ts` 仅导入 `./types`（满足 `check-imports.mjs` 第 23 行既有硬约束）。
- 所有全局与主题样式收敛在 `frontend-module/style.css`（由 `frontend-module/index.ts` 唯一导入），`components/**` 不跨层导入 `../style.css`；KaTeX 样式在 `components/markdown/MathView.tsx` 首次动态加载 `katex` 时按需 `import("katex/dist/katex.min.css")`。
- 在 `test-host/package.json` 中移除 `"antd"` 与 `"react-markdown"`，替换为轻量标准依赖：`"clsx"`、`"lucide-react"`、`"mdast-util-find-and-replace"`、`"mdast-util-from-markdown"`、`"mdast-util-gfm"`、`"mdast-util-math"`、`"micromark-extension-gfm"`、`"micromark-extension-llm-math"`、`"prismjs"`、`"katex"`、`"mermaid"`（及对应 `@types/*` 开发类型包）；在 `test-host/tests/framework/imports.mjs` 新增断言禁止 `frontend-module/` 导入 `antd` 或 `react-markdown`。

---

### 2. 关键接口的 Design-It-Twice 比较与深模块选型

#### 决策 A：重试分支、实时确认与流状态归并接口（`core/stream.ts` + `core/turns.ts`）

- **备选方案 1（浅模块透传）**：`useSession` 仍直接向界面暴露平铺的 `Session.runs` 与原始确认事件回调，由 `MessageList`、`ChatPanel` 各自遍历 `original_run_id` 分组、计算倒计时失效并在 `409` 时手工拼接状态。该方案下，完整页与嵌入式入口需要重复处理分支焦点迁移与补读去重，**Locality** 极差。
- **选定方案 2（深模块聚合）**：
  - `core/stream.ts` 的 `createStream(snapshot)` 内部统一吸收 `confirmation.requested`、`confirmation.resolved` 与携带 `output_status` 的 `tool.*` 事件，保证任何时刻 `view()` 产出的 `Session` 快照与后端 `GET /sessions/{sid}` 结构完全同构。
  - `core/turns.ts` 提供纯函数模块 `groupTurnBranches(runs)` 与轻量 Hook `useTurnBranches(runs)`：将相同 `original_run_id` 的运行聚合成 `TurnBranchGroup[]`，自动处理“默认聚焦最新尝试、新重试受理时自动切至新活动分支、手动切换 `< m / n >` 时稳定保持选择”。界面层只需渲染 `TurnBranchGroup` 的 `selectedRun`，接口表面积最小、**Depth** 与 **Leverage** 最高。

#### 决策 B：单篇文档原文打开的权限甄别接口（`core/api.ts`）

- **备选方案 1（共用全局 `send` 通道）**：直接调用 `send("runs/{rid}/citations/{n}/original")`。由于后端 `knowledge.py` 对单文档无权限抛出 `403 access_denied`、对解析器故障抛出 `503 access_unavailable`，`transport.ts` 的 `isAccessError` 会将其误判为整个助手准入丧失，触发 `viewer.close()` 销毁当前对话。
- **选定方案 2（深模块两段式甄别）**：在 `chatApi` 新增 `openCitationOriginal(runId, citationNumber)` 方法，把“单文档拒绝 vs 助手准入丧失”的复杂甄别完全隐藏在方法内部：
  1. 发起带 `X-Chat-Viewer` 的原文请求（不经过无条件关闭会话的 `denied` 分支）；
  2. `200` 返回 `{ url }` 时校验 URL 为 `http:` 或 `https:` 后返回给调用方打开新标签页；
  3. 捕获 `403` 或 `503` 时，内部自动调用一次 `verify()`（请求 `GET /app`）：若 `verify()` 失败（真失去了助手准入或登录已换人），由 `verify()` 统一关闭助手；若 `verify()` 通过（本人仍有助手准入），抛出携带安全公开文案的 `CitationOriginalError`，界面仅弹出 Toast 轻提示，当前会话、SSE 订阅和公开引用列表毫发无损。

#### 决策 C：语法树富媒体与正文引用渲染接口（`components/markdown/`）

- **备选方案 1（字符串正则预处理 + 插件拼装）**：先用正则把 `[n]` 改写为伪链接再喂给通用 Markdown 组件。流式输出中遇到半截反引号、代码块中的数组下标 `arr[1]` 或数学公式时极易误替换，且静态引入 `katex`/`mermaid` 会导致首屏主包膨胀逾 `1.5 MB`。
- **选定方案 2（深模块语法树管线）**：对外仅暴露单一 `<RichMarkdown text streaming citations onOpenOriginal onInspectCitation />` **Interface**：
  - 内部先经流式帧节流（生成中按 `~48ms` 合并解析，终态立即精确解析），再由 `micromark` + `mdast` 生成标准语法树；
  - 仅在语法树的普通 `text` 节点上按本轮已交付的 `citations[].number` 白名单执行 `findAndReplace` 注入 `CitationNode`（天然跳过 `inlineCode`、`code`、`math`、`inlineMath` 节点，且忽略未交付编号）；
  - `MathView` 与 `MermaidView` 作为内部异步 **Adapter**，仅在语法树实际出现 `math/inlineMath` 或 `code[lang=mermaid]` 节点时才首次触发 `import("katex")` / `import("mermaid")`。

---

### 3. 核心模块公开接口签名

#### 3.1 模块入口与宿主配置接口（`frontend-module/index.ts` & `core/types.ts`）

保持向后兼容既有宿主调用（`ChatProvider`、`ChatPage`、`ChatPanel`、`ChatDrawer`、`useChatBinding`、`resetChatIdentity`、`businessToolRenderers`），新增自带右下角圆形悬浮触发球的 `ChatWidget`、主题、调试、输出类型与结构化终稿渲染扩展：

```ts
export type ThemeMode = "light" | "dark" | "auto" | "inherit";
export type WidgetLayout = "floating" | "drawer";

export interface OutputTypeInfo {
  name: string;
  description: string;
}

export interface ChatOptions extends ChatTransportConfig {
  home?: string;
  /** 独立页默认 "auto"（持久化用户切换）；嵌入态未指定时默认 "inherit" 跟随宿主页面 */
  theme?: ThemeMode;
  /** 显式开启研发调试入口；未传时仅在本地开发地址含 ?debug=1 时开启 */
  debug?: boolean;
  renderers?: readonly ToolRenderer[];
  outputRenderers?: readonly OutputRenderer[];
}

export interface ChatBindingSelection {
  key: string;
  context?: object;
  /** 可选的人类可读关联对象标签（展示在输入框底部工具栏胶囊中，如 "设备 A08"，支持用户按需开关本次提问是否携带） */
  contextLabel?: string;
  sessionId?: string;
  /** 宿主为本次绑定预设的默认输出类型名称（空串或 undefined 表示普通回答） */
  outputType?: string;
}

export interface ChatWidgetProps {
  binding: ChatBinding;
  /** 展开时的初始停靠形态，默认 "floating"（右下角悬浮窗），用户可在顶栏一键切换为 "drawer"（右侧悬浮卡槽侧栏） */
  defaultLayout?: WidgetLayout;
  /** 默认收起为右下角圆形 AI 悬浮球（false），或初始直接展开（true） */
  defaultOpen?: boolean;
}

export type ToolRenderer = (
  result: Readonly<Pick<ToolCall, "initiator" | "source" | "name" | "status" | "output" | "output_status">>,
) => ReactElement | null;

export interface OutputRenderContext {
  readonly output_type: string;
  readonly output: Record<string, unknown>;
  readonly citations: readonly Citation[];
  readonly openOriginal: (citationNumber: number) => void;
}

export type OutputRenderer = (ctx: OutputRenderContext) => ReactElement | null;
```

**接口不变量**：
- 传给 `ToolRenderer` 的 `output` 与传给 `OutputRenderer` 的 `output`、`citations` 均经过 `structuredClone` 隔离，业务渲染器原地修改对象不会污染会话缓存。
- 任一业务渲染器返回 `null` 或在渲染期抛出异常时，外层错误边界捕获并自动降级为内置默认视图。

---

## 数据结构

### 1. 前端协议核心状态模型（对齐后端任务 04 / 07 / 09 公开投影）

与后端 [`backend/app/framework/api/schemas.py`](../../backend/app/framework/api/schemas.py) 及 [`backend/app/framework/api/events.py`](../../backend/app/framework/api/events.py) 逐字段严格对齐，无任何数据库变更：

```ts
export type Status = "accepted" | "running" | "stopping" | "completed" | "failed" | "stopped" | "interrupted";

export type ToolOutputStatus = "available" | "hidden" | "truncated" | "too_large" | "conversion_failed" | null;

export interface ToolCall {
  invocation_id?: string | null;
  initiator?: "business" | "model" | null;
  reply_id?: string | null;
  tool_call_id: string;
  name: string;
  source: string;
  status: string;
  output: unknown;
  output_status?: ToolOutputStatus;
}

export interface Citation {
  number: number;
  library: string;
  document_id: string;
  chunk_id: string;
  title: string;
  version?: string | null;
  location?: Readonly<Record<string, string | number>> | null;
  paths: readonly string[];
}

export interface PendingConfirmation {
  confirmation_id: string;
  action: string;
  target: string;
  parameters: Record<string, unknown>;
  impact: string;
  requested_at: string; // UTC ISO 8601
  expires_at: string;   // UTC ISO 8601
}

export type ConfirmationResolution = "approved" | "rejected" | "expired" | "invalidated";
export type ConfirmationExecution = "pending" | "not_sent" | "completed" | "rejected" | "failed" | "unknown";

export interface ConfirmationRecord extends PendingConfirmation {
  resolution: ConfirmationResolution;
  resolved_at: string | null;
  reason: string | null;
  execution: ConfirmationExecution;
  executed_at: string | null;
  result_summary: string | null;
}

export interface Run {
  session_id: string;
  run_id: string;
  input: string;
  answer: string;
  status: Status;
  error: string | null;
  error_code?: string | null;
  base_run_id: string | null;
  retry_of_run_id: string | null;
  original_run_id: string;
  output_type: string | null;
  structured_output: Record<string, unknown> | null;
  citations: Citation[];
  pending_confirmation: PendingConfirmation | null;
  confirmations: ConfirmationRecord[];
  tools: ToolCall[];
}

export interface TurnBranchGroup {
  original_run_id: string;
  attempts: readonly Run[];
  selectedIndex: number;
  selectedRun: Run;
}
```

### 2. CSS 变量主题、容器比例边界与一体化输入舱契约

所有样式规则均置于 `.agent-chat-root`（对话容器）、`.ag-launcher-fab`（右下角圆形悬浮触发球）与 `.ag-float-portal`（视口浮层容器）下，不污染宿主全局标签选择器。嵌入式容器采用克制干净的 `1px` 卡片描边、悬浮内嵌留白与多层立体阴影同宿主底板建立边界（不添加顶部彩色横条），默认提供舒展的桌面阅读比例（`ChatWidget` 悬浮窗约 `472px × 688px`，`ChatDrawer` 侧栏默认 `clamp(460px, 30vw, 528px)` 并支持左边缘拖拽调宽，`ChatPanel` 内嵌面板约 `clamp(456px, 33%, 536px)`）；对话消息流使用纤细滚动条并与底部大圆角输入舱共处同一块 `--ag-bg-base` 画布（仅用柔和底部渐隐遮罩衔接，无生硬灰底分割条），`contextLabel` 关联对象胶囊与回答格式胶囊并排置于输入框下方工具栏内：

| 变量层 | 关键 CSS 变量 | 解析优先级 |
| --- | --- | --- |
| 宿主桥接层 | `--app-color-brand`、`--app-color-text`、`--app-font-family-sans` | 宿主已定义时自动采用，缺省回退至模板内置科技蓝与中性深灰 |
| 明暗状态判定 | `data-ag-theme="light" \| "dark"` | 1. `ChatProvider` 显式传 `light`/`dark`；2. 独立页 `ChatPage` 读取用户切换（`light`/`dark`/`auto` 系统媒体查询），存储于 `localStorage["agent-chat-theme"]`；3. 嵌入式 `ChatPanel`/`ChatDrawer` 默认 `inherit`：检测宿主祖先节点 `data-theme`/`data-ds-dark-theme`/`.dark` 类或宿主背景亮度，未标记时跟随 `color-scheme` |

### 3. 会话时间分组规则（`components/Sider.tsx`）

基于每条 `SessionSummary.updated_at`（UTC ISO 时间戳）与当前本地自然日零点比较，按顺序归入四个非空分组：
1. **今天**：本地当日 `00:00` 及之后；
2. **昨天**：本地昨日 `00:00` 至当日 `00:00` 之前；
3. **7 天内**：本地近 7 日内（不含今天、昨天）；
4. **更早**：其余更早记录。
当窗口跨午夜重新聚焦或可见时自动刷新分组基准时间。

---

## 关键流程

### 1. SSE 实时流、操作确认与终稿校准时序

```mermaid
sequenceDiagram
    participant U as 用户 (完整页 / 侧栏 / 面板)
    participant C as core (useSession + stream)
    participant A as Agent 后端 API / SSE

    U->>C: 发送提问 (input, session_id?, context?, output_type?)
    C->>A: POST /runs
    A-->>C: 202 { session_id, run_id }
    C->>A: GET /sessions/{sid} + GET /sessions/{sid}/events?after={cursor}&live=1
    A-->>C: stream.ready -> tool.started / answer.preview / answer.delta
    opt 触发需要确认的工具操作
        A-->>C: SSE confirmation.requested (带游标 seq, PendingConfirmation)
        C->>U: 设置 activeRun.pending_confirmation，紧贴输入舱上方渲染 ConfirmCard 及倒计时
        U->>C: 点击「同意」或「拒绝」(立即锁定双按钮防连点)
        C->>A: POST /runs/{rid}/confirmations/{cid} {"decision": "approve"|"reject"}
        alt 200 决定已记录
            A-->>C: SSE confirmation.resolved (ConfirmationRecord, execution="pending"|"not_sent")
            C->>U: 清除 pending_confirmation，收拢为紧凑状态条
        else 409 另一入口已处理或刚过期 / 503 结果待核实
            C->>A: 重新请求 GET /sessions/{sid} 快照校准
            C->>U: 更新真实决定状态并弹出 Toast 提示
        end
    end
    A-->>C: SSE run.ended
    C->>A: GET /runs/{rid} 读取权威终稿
    A-->>C: 完整 Run (含 structured_output, citations, confirmations, tools[].output_status)
    C->>U: 校准结构化终稿卡片、引用角标与步骤条折叠态，重新按最新游标订阅
```

### 2. 引用角标悬停与单篇原文两段式鉴权流程

```mermaid
flowchart TD
    Click["用户点击引用预览卡或资料面板中的「打开原文」"] --> Req["GET /runs/{rid}/citations/{n}/original (不缓存 URL)"]
    Req -->|200 { url } 且为 http/https| Open["window.open(url, '_blank', 'noopener,noreferrer')"]
    Req -->|404 未配置原文入口或绑定停用| Toast404["保留当前会话与公开出处，Toast 提示暂无可用原文链接"]
    Req -->|403 或 503| Verify["调用 verify(): GET /app 复核身份与助手准入"]
    Verify -->|/app 返回 200 且 viewer_key 未变| ToastLocal["判定为单篇文档无权限或下游核验异常：保留会话与订阅，Toast 就地提示原因"]
    Verify -->|/app 返回 401 / 403 / viewer_changed| GlobalClose["判定为登录失效或失去助手准入：关闭订阅并切换至 ChatAccess 回退视图"]
```

### 3. 异常、竞争与边界处理细节

1. **确认倒计时与本地时钟偏差**：`ConfirmCard` 每秒计算 `Math.max(0, Math.ceil((Date.parse(expires_at) - Date.now()) / 1000))`。归零、运行状态变为 `stopping` 或非 `running` 时立即置灰按钮；若客户端时钟略快或略慢，最终仍以服务端 `POST /confirmations/{cid}` 响应和 `confirmation.resolved` 事件为权威结果。
2. **断线补读与历史回放防闪现**：断线重连先请求 `GET /sessions/{sid}` 最新快照，`createStream(snapshot)` 以快照游标为起点，已结束的旧 `confirmation.requested` 事件因序号 `<= seq` 直接忽略，绝不会重新激活按钮。
3. **纯结构化运行与未完成运行隔离**：`TurnItem` 仅在 `run.status === "completed" && run.structured_output !== null` 时挂载 `StructuredCard`；复制按钮在 `answer` 非空时优先复制原文（若同时有 `structured_output`，终稿卡片右上角独立提供「复制 JSON」），在 `answer === ""` 且有 `structured_output` 时底部复制按钮直接复制格式化 JSON。
4. **结构化字段路径引用匹配**：`StructuredCard` 遍历对象属性与数组下标时按 RFC 6901 编码路径（`~` 转 `~0`，`/` 转 `~1`，如 `/risk_level`、`/layers/0/action`，根级为 `""`），将 `citation.paths` 精确挂载到对应字段行；若某条 `citation.paths` 因业务自定义 `OutputRenderer` 接管而未在自定义 DOM 内渲染，卡片底部的 `已参考 N 份资料` 汇总栏仍完整列出全部已交付引用，确保零遗漏。
5. **Mermaid 与 KaTeX 安全性与流式容错**：
   - `MermaidView` 固定使用 `mermaid.initialize({ startOnLoad: false, securityLevel: "strict", suppressErrorRendering: true, theme: isDark ? "dark" : "default" })`，渲染前转义 `<img` / `<image` 标签，通过模块内 Promise 串行队列执行 `mermaid.render`，防止同一屏多张流程图并发修改全局主题；流式未完成时回退尝试除末行外的完整前缀并保留上一帧有效 SVG。
   - `MathView` 调用 `katex.renderToString(expr, { throwOnError: true, strict: false, Trust: false })`（默认 `trust: false` 阻断 `\href{javascript:...}`），流式未闭合抛错时保留该节点上一次成功 HTML，首次未闭合则显示纯文本源码。

---

## 测试设计

### 1. 测试切缝（Seams）与验证分工

沿用 [spec.md](spec.md#testing-decisions) 确认的两处既有工程切缝，不引入绑定组件内部实现细节的脆弱单元测试：

| 切缝 | 位置与工具 | 覆盖的不变量 |
| --- | --- | --- |
| **切缝 1：静态架构与分包构建门禁** | `test-host/`：`node scripts/check-imports.mjs && tsc --noEmit && vite build` 及 `tests/framework/imports.mjs` | `core → components → renderers` 单向依赖、`core/stream.ts` 仅依赖 `./types`、彻底移除 `antd` 与 `react-markdown` 依赖、Vite 生产构建产物中 `katex` 与 `mermaid` 拆分为独立异步 chunk 而非打入入口主包 |
| **切缝 2：端到端浏览器与网络协议切缝** | `test-host/tests/framework/*.spec.ts`（Playwright）+ 扩展后的 [`backend/tests/browser_service.py`](../../backend/tests/browser_service.py) | 通过真实浏览器操作独立完整页（`/`、`/tools/chat/`）与嵌入式宿主页（`/embedded`、`/embedded?drawer=1`，Cookie 与 Bearer 双模式），经真实 FastAPI + AgentScope 执行循环验证 `UI01`～`UI09` 全部外部可观察行为 |

### 2. 浏览器联调测试服务扩展（`backend/tests/browser_service.py`）

在不改动 `backend/app/` 正式代码的前提下，为测试夹具 `browser_service.py` 装配确定性触发指令，支撑 Playwright 端到端回归：

1. **输出类型与结构化终稿**：注册 `OutputType(name="risk_analysis", description="设备风险评估", schema=RiskAnalysisModel)`（使用 `after_result` 统一回调兼容文本与结构化运行）；当输入为 `PURE_STRUCTURED` 或选择了 `risk_analysis` 时交付纯结构化对象（或正文 + 对象），输入为 `FAKE_JSON_FAIL` 时在普通正文输出 JSON 字符串并以失败结束（验证页面绝不误渲染为终稿）。
2. **五类工具结果展示状态**：通过 `ToolResultRule` 与测试本地工具分别构造 `available`（含空列表 `[]` 与 `JADE` 自定义 `ToolRenderer` 及 `AMBER` 渲染抛错回退）、`hidden`、`truncated`、`too_large`、`conversion_failed` 五种公开展示状态。
3. **知识引用、强制依据等待与原文鉴权**：装配可控的模拟知识库与 `open_original` 解析器——对引用 `[1]` 返回有效同源测试地址，对引用 `[2]` 按开关模拟 `403 PermissionError`（单文档撤权但保留 `alice` 助手准入）、`404` 无入口和 `503` 解析超时；对输入 `STRICT_HOLD` 模拟强制依据核验等待放行。
4. **单次操作确认与写入恢复**：注册带 `@tool_policy(Write(confirm=True, ...))` 的可计数模拟工单工具 `submit_work_order`，支持在浏览器测试同意、拒绝后继续生成只读建议、短超时（如测试配置 `2s`）自动过期锁定、等待期间停止以及双标签页并发提交 `409` 同步。

### 3. 规格验收项（`UI01`～`UI09`）与测试套件映射

| 验收项 | 承接套件 / 检查方法 | 关键外部行为断言 |
| --- | --- | --- |
| **UI01** 原型与构建门禁 | `docs/prototype/*.html` 语法核验 + `npm run build` | 两份静态原型可离线打开无脚本错误；构建成功，`dist/assets/` 中 `katex`、`mermaid` 为独立 chunk，`package.json` 无 `antd` |
| **UI02** 完整页、重试分支与主题 | `chat.spec.ts` | 时间分组标题、折叠窄轨、欢迎页居中输入舱、`< 1 / 2 >` 切换重试前后回答、另发同文新增独立轮次、浅色/深色切换持久化 |
| **UI03** 嵌入式悬浮窗/侧栏/面板与跨入口接续 | `embedded.spec.ts` | 左上 AI 品牌标识顶栏、右上独立「新建对话」与「历史记录」面板（搜索/分组/删除）、输入舱上方 `contextLabel` 展示；右下角圆形 AI 悬浮球点击展开 `ChatWidget`、悬浮窗与侧栏互切、收起至悬浮球还原焦点且待确认角标保活；受控 `ChatDrawer` 与常驻 `ChatPanel` 兼容、宿主主题跟随与跨入口接续同一 `session_id` |
| **UI04** 渐进工具步骤、五类状态与调试模式 | `chat.spec.ts` + `embedded.spec.ts` | 默认无「运行详情」且 DOM 不含 `run_id`/`invocation_id`；工具完成后步骤条自动收起，展开准确显示五类 `output_status` 文案与 `ToolRenderer` 回退；`?debug=1` 下可打开调试浮层复制 ID |
| **UI05** 富媒体管线、懒加载与流式阅读 | `reading.spec.ts` + `streaming.spec.ts` | 跨分片流式渲染表格、语法高亮代码块复制、KaTeX 公式、Mermaid 图表/代码切换；监控网络请求确认无公式/流程图时不请求对应 chunk；上翻停留与返回底部正常 |
| **UI06** 输出类型、结构化终稿与自定义渲染 | `chat.spec.ts` + `embedded.spec.ts` | 格式胶囊显隐与选择、`useChatBinding({ outputType })` 预设、`answer === ""` 纯结构化卡片直出与 JSON 复制、自定义 `OutputRenderer` 生效与抛错回退 |
| **UI07** 知识引用、强制依据等待与原文隔离 | `chat.spec.ts` + `contract.spec.ts` | 正文与结构化字段 `[1]` 角标渲染（代码内 `[0]` 不误链）、悬停预览卡、资料汇总面板、强制依据等待提示；点击打开原文实时请求 `/original`（不预取不缓存），单文档 `403/404/503` 仅弹 Toast 且会话不断 |
| **UI08** 操作确认卡、倒计时与跨入口同步 | `contract.spec.ts` + `embedded.spec.ts` | 内嵌确认卡不遮挡宿主按钮、同意只触发一次下游写入、拒绝后继续只读回答、到期/停止按钮锁定、另一标签页抢先决定后 `409` 自动同步为已处理、重连不重激活旧请求 |
| **UI09** 身份隔离、撤权、预算边界与重连回归 | `chat.spec.ts` + `contract.spec.ts` | Cookie/Bearer 换人清空、`access.closed` 暂停与恢复、`object_denied` 保留会话、预算超限显示通用提示且全程公开数据零 Token/审计泄露 |

---

## 待确认问题

无未决架构分歧。两份静态交互原型（[web-app.html](../../docs/prototype/web-app.html) 与 [chat-entries.html](../../docs/prototype/chat-entries.html)）已按本设计落地；待用户确认嵌入式原型与本技术设计文档后，即可运行 `/to-tickets .scratch/chat-assistant-ui/spec.md` 拆分为可独立交付的实施工单。

---

## 修订记录

| 日期 | 改动 | 原因 |
| --- | --- | --- |
| 2026-12-24 | 初版技术设计，同步完成独立完整页与嵌入式侧栏／内嵌面板两份静态 HTML 原型 | 承接已确认的 `spec.md` 与 `ADR 0028`，确立深模块接口、富媒体懒加载管线与端到端测试方案 |
| 2026-12-24 | 根据嵌入式原型评审补充 `ChatWidget`（右下角圆形悬浮球 + 悬浮窗／侧栏互切）、AI 品牌顶栏、独立 `HistoryOverlay` 历史记录面板及高区分度容器边框光晕 | 强化嵌入式 AI 助手身份辨识度与视觉边界，统一采用标准图标入口管理新建对话、历史记录与悬浮球收起展开 |
