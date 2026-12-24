# 03: 语法树富媒体流式渲染与公式／流程图按需懒加载

Status: done

Blocked by: [01: 自包含主题底座、独立完整对话页与重试分支原地切换](01-standalone-chat-theme-and-retry-branches.md)

## 交付目标

对话用户在阅读流式生成的长篇分析报告时，回答中的 GFM 表格、多级任务列表、带语言标题与一键复制的按需语法高亮代码块、行内与块级数学公式以及 `mermaid` 流程图都能稳定排版、不闪烁跳动；流程图支持在「图表」与「代码」视图间一键切换并复制源码；数学公式与流程图引擎拆分为独立异步分包，普通对话首屏完全不下载重型渲染分包，确保宿主前端集成保持轻量流畅。

## 分工与接口

在 `01` 的消息回答视图之上，落地基于 `micromark` 与 `mdast` 的帧节流语法树富媒体深模块，打通代码按需高亮以及 KaTeX、Mermaid 的动态导入与安全容错渲染。

- **规格依据**：[故事 11～14、17、42](../spec.md#user-stories) · [决策 1、4](../spec.md#implementation-decisions) · [验收清单 UI01（分包部分）、UI05](../spec.md#验收清单)
- **设计依据**：[模块与接口 §1、§2 决策 C](../design.md#模块与接口) · [关键流程 §3.5](../design.md#关键流程) · [测试设计 §1、§3](../design.md#测试设计)

### 向后续工单交付的共享契约

- **单一富媒体组件接口与语法树文本扩展点**：对外统一收敛为 `<RichMarkdown text streaming ... />`，流式期间按帧节流合并语法树解析、终态立即精确解析，同时保持历史未变轮次 `memo` 复用与「复制回答」始终复制后端原始 Markdown 文本；在语法树转换阶段预留仅针对普通 `text` 节点的后处理切缝，供 `05` 注入 `[n]` 引用角标节点（天然跳过 `code`、`inlineCode`、`math`、`inlineMath`）。
- **富媒体安全与按需分包不变量**：
  - `prismjs` 按实际出现的围栏代码语言异步加载高亮语法，未加载完或未知语言平滑呈现等宽纯文本；表格外包横向滚动容器，保证在窄嵌入式面板中不撑破布局。
  - `katex`（含其样式）仅在语法树首次出现数学节点时动态 `import()`，默认禁用危险指令（`trust: false`），流式未闭合解析报错时优先保留该节点上一帧有效渲染结果，尚无成功记录时回退显示源码。
  - `mermaid` 仅在语法树首次出现 `mermaid` 代码块时动态 `import()`，强制 `securityLevel: "strict"`、关闭自动扫描并转义危险内嵌标签，经模块内串行队列同步当前亮暗主题绘制；流式末行未完成时回退绘制完整前缀行并保留上一帧有效 SVG，仅在终态仍无法解析时展示渲染失败提示并允许切回代码视图。

## 验收

本单完成 `UI01` 的异步分包构建门禁与 `UI05` 全部富媒体流式阅读验收。

- [x] **UI01 富媒体独立异步分包构建门禁**：执行研发测试宿主生产构建，核验构建产物 `dist/assets/` 中 `katex` 与 `mermaid` 均已拆分为独立异步 chunk 而非打入首屏入口主包；在浏览器监控网络请求，确认仅包含普通文本、表格或常规代码的对话全程零 `katex`／`mermaid` 分包下载。
- [x] **UI05 跨分片流式表格与按需语法高亮代码块**：在浏览器模拟跨分片流式输出包含 GFM 宽表格、任务列表、安全外链与多语言围栏代码块的回答，验证窄容器内表格可横向滚动不破版、代码块顶栏正确展示语言名称且按需高亮生效、点击代码复制与整段回答复制分别准确写入源码与原始 Markdown。
- [x] **UI05 数学公式与 Mermaid 流程图懒加载、安全约束及流式容错**：在浏览器触发含行内／块级公式与 `mermaid` 流程图的流式回答，验证首次出现对应语法时按需加载分包并正确排版；覆盖流式半截未闭合公式与未完成流程图末行的平滑保持／回退、终态非法 Mermaid 语法的友好提示、「图表／代码」分段切换与源码复制、亮暗主题切换同步重绘，以及恶意标签／脚本链接在 `strict` 与 `trust: false` 下被安全阻断；确认长文富媒体流式生成期间上翻阅读不被强制拉回底部。

## 验证记录

- **静态导入检查、TypeScript 类型检查与生产分包构建**（`test-host` 目录执行 `npm run build`）：
  - `node scripts/check-imports.mjs && tsc --noEmit && vite build` 全部通过（退出码 `0`）。
  - 构建产物 `test-host/dist/assets/` 核验：首屏入口 `index-DLRWAg_F.js`（337.0 kB，不含 `katex-mathml` 或 `suppressErrorRendering`），独立异步分包包含 `katex-DhON-x74.js`（259.1 kB）、`katex-DEcVZfaU.css`（28.8 kB）、`micromark-extension-llm-math-BJdwtWcg.js`（6.6 kB）、`mdast-util-math-BNLrhU4n.js`（2.6 kB）、`MermaidView-DRAtk38W.js`（3.3 kB）、`mermaid.core-B3C_k8EF.js`（94.1 kB）、`mermaid-parser.core-BwkwbTMw.js`（16.6 kB）及各图型与 `prism-*.js` 按需语言分包。
- **浏览器端到端与流式阅读回归**（`BROWSER_PORT=18755 BROWSER_HOST_PORT=18756 npx playwright test tests/framework/reading.spec.ts tests/framework/streaming.spec.ts tests/framework/chat.spec.ts`）：
  - **36/36 全部通过**（耗时 49.4s）：
    - `reading.spec.ts`（19 项通过）：覆盖既有首帧立即展示、隐藏标签页补齐、20ms/75ms 慢渲染自适应节流、跨分片 Markdown 保持上翻位置，以及新增的窄面板 GFM 宽表格横向滚动不破版、任务列表、安全外链与 `javascript:` 阻断、代码块顶栏语言名 + Prism 按需高亮 + 独立代码复制与原始 Markdown 整段复制、普通问答零 `katex`/`mermaid` 分包网络请求、KaTeX 懒加载与流式未闭合保留上一有效帧/源码回退 + `trust: false` 阻断 `\href{javascript:...}`、Mermaid 懒加载与流式未完成末行前缀容错、终态非法语法错误提示与「查看代码」切换、「图表／代码」分段切换与源码复制、亮暗主题切换同步重绘、`securityLevel: "strict"` + 危险标签转义阻断 XSS，以及长文富媒体流式生成期间上翻阅读锚定与返回底部。
    - `streaming.spec.ts`（6 项通过）：覆盖 `dist/assets/` 异步分包门禁断言、真实后端 SSE 端到端流式富媒体渲染（`RICH_MEDIA_STREAM`）及 Cookie/Bearer 撤权回归。
    - `chat.spec.ts`（11 项通过）：验证独立对话页完整回归无退化。
