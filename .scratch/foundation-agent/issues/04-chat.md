# 04 四种对话入口的同源请求与身份清理

Status: done

Blocked by: 无。使用研发测试宿主和模拟响应。

## 交付目标

按[规格 A5](../spec.md#testing-decisions)和[对话挂载](../design.md#对话挂载)验证公开接口。复用现有[对话页面](../../../docs/current/web-chat.md)，不新增视觉方案、登录页或宿主路由。

## 分工与接口

聊天负责人独占 `test-host/src/{Host,main}.tsx`、`test-host/tests/framework/contract.spec.ts`。用例证明有缺口后修 `frontend-module/core/` 对应行为。平台补充授权 `frontend-module/components/ChatPage.tsx` 透传身份回调。业务宿主经 `frontend-module/index.ts` 接入，禁止导入内部实现。React 注册、跨页登录通知和代理由应用仓负责，初始化器负责按选项装配。

第一轮评审 [R06](../review.md#第一轮) 追加授权修复 `frontend-module/components/` 的侧栏和悬浮组件、测试宿主接线与模拟合约。复验以直接挂载的组件行为为准。

## 验收

- [x] 以 `/api/agent`、`/tools/api/agent` 为基址拦截普通请求与 fetch SSE。浏览器自动带测试 HttpOnly Cookie，网页写请求具备浏览器标记和正确 Origin，无 Bearer、脚本读 Cookie 或转存令牌。首个 `/app` 后使用 `X-Chat-Viewer`。
- [x] 用 Playwright 模拟侧栏、内嵌、悬浮及独立页。收起、最小化不停止任务，业务页地址与选择保留，独立页按 `home` 恢复地址。断流先核验身份，再用 `Last-Event-ID` 补读已提交事件，不重复提交或拼接预览。
- [x] 两个标签同一登录，在草稿、待确认、流式输出和延迟响应时通知重置。测试换人、同人重登和焦点恢复，核验完成前不显示积压内容。旧订阅和请求关闭，选择、草稿、预览及确认清空，旧回调无效。
- [x] 模拟 401、助手拒绝、409 `viewer_changed`、核验不可用和 `access.closed`，核对[提示与重连](../../../docs/current/web-chat.md#身份变化与权限提示)。准入失效停止自动重连，单个业务对象被拒不清除其他获准会话。
- [x] 比对静态与动态导入、类型包、`test-host/package.json` 及宿主现有依赖，把差集交 05。仅 API 不导入聊天包，由初始化器在生成项目复验。

## 验证记录

2026-12-27，Windows，`main` 工作树。仅用本机研发测试宿主、Chromium 和模拟路由。首次加载与 SSE 握手先复现 401 已提示但宿主未收到通知，两例均失败。补齐回调和取消检查后，[契约用例](../../../test-host/tests/framework/contract.spec.ts) 21 个 `foundation` 加 7 个关联回归全部通过。

| 验收 | 已验证结果 |
| --- | --- |
| 同源请求与四种入口 | 两个前缀各跑侧栏、内嵌、悬浮、独立页，8 组通过。首次展开前侧栏和悬浮不取数。拦截普通请求与真实浏览器 fetch SSE，检查 Cookie、Origin、网页标记、无 Authorization、无脚本读取和凭据转存、首次后带 viewer。收起保留选择和后台任务，焦点归还。独立页直达、刷新及新会话地址正确。断流后按核验、快照、订阅顺序从新游标续读，重复增量只显示一次。 |
| 身份变化 | 两个标签用同一浏览器上下文。模拟换人后取消请求与订阅，清空选择、草稿、预览、待确认和角标。相同登录聚焦核验成功后保留草稿，核验期间不发布积压内容。同成员更换登录后，携新 Cookie 和旧 viewer 的核验收到 409，清空后手动重开。已取消快照、过期焦点检查、旧提交与迟到 SSE 握手均不能影响新状态。 |
| 拒绝与通知 | 首次装载、提交、重连核验、SSE 握手分别模拟 401 和 409 `viewer_changed`，当前身份只通知一次。对象拒绝和普通 409 保留获准历史。撤权控制帧退回快照，助手拒绝、核验不可用停止自动重连，均不误报登录变化。 |
| 依赖 | 用 TypeScript 解析模块静态与动态导入，对比测试宿主清单、锁及应用宿主清单，差集见下表。 |

在 `test-host/` 拆开执行 `npm run test:contract -- --grep foundation` 所含步骤，隔离已有 `dist/` 与 `test-results/`。依次检查 `node scripts/check-imports.mjs`、`tsc --noEmit`、`vite build --outDir <本次临时目录>/build`，并以 `playwright test --config playwright.contract.config.ts tests/framework/contract.spec.ts --output <本次临时目录>/playwright` 运行关联范围。筛选表达式为 `foundation|only the latest focus check|viewer verification holds previews|viewer changes discard queued|object denial preserves|a pending reconnect and late snapshot|Bearer SSE resumes`。构建通过，Vite 提示存在超过 500 kB 的分块，测试宿主最大 JS 分块约 662 kB。组合体积按业务宿主验收。

## R06 修复记录 · 待复验

2026-12-27，Windows，`main` 工作树。首轮的零请求结论仅覆盖宿主包装。移除测试宿主的模拟悬浮按钮、条件挂载和外部 Escape 处理后，两个直挂反例都在打开前捕获了 `/api/agent/app`。现由 [useChatOverlay](../../../frontend-module/components/useChatOverlay.ts) 在组件内延迟首次挂载，管理还焦和关闭，历史浮层只处理自身的按键。

- [x] [直挂契约](../../../test-host/tests/framework/contract.spec.ts) 用已选会话验证首次打开前零请求、悬浮球可用、默认打开与手动首开、加载前后聚焦，收起再开保留草稿和正在接收的预览。已主动移到宿主的焦点不被迟到响应抢回。
- [x] 分层验证删除对话框、历史浮层和助手依次处理 Escape。宿主控件、已消费的编辑框按键和输入法合成不会触发收起。Escape 和按钮在同一轮请求关闭只调用一次 `onClose`，再开后可继续关闭。
- [x] [待确认角标](../../../test-host/tests/framework/embedded.spec.ts) 首次取数后收起显示，重置身份后清空。双前缀收起续读、双标签切换和同人重登关联用例通过。

在 `test-host/` 用 `playwright test --config playwright.contract.config.ts tests/framework/contract.spec.ts tests/framework/embedded.spec.ts --grep 'R06|foundation.*(widget uses|drawer uses|switching users|focus preserves)|ChatWidget FAB surfaces' --output <本次临时目录>/playwright` 验证，5 个 R06 用例和 7 个关联用例共 12 个通过。仅用 Chromium、本机回环 Vite 和模拟路由。导入边界、TypeScript、隔离输出的 Vite 构建通过，仍有超过 500 kB 的分块提示。未改依赖或锁。真实宿主和生成项目联验留给平台。

## 给 R2、初始化器与 05

- 仅从模块根导入。共用 `ChatProvider`，设 `baseUrl={paths.apiBaseUrl + "/agent"}`、`theme="light"`、`getAuthHeaders={() => ({"X-App-Client": "browser"})}`，使用默认同源凭据。宿主通过 `onIdentityInvalidated?: (reason: "unauthenticated" | "viewer_changed") => void` 复核当前登录，不直接退出。独立页也可在 `ChatPage` 传入同名回调，挂载期间优先使用页级回调。登录过渡先遮断内容，通知本页和同登录标签调用 `resetChatIdentity()`，同时清空宿主保存的会话选择，通过复核后再按需重开。
- 用 `useChatBinding({ key: "ledger" })`。侧栏开关初值 `false`，直接挂 `<ChatDrawer binding={binding} open={open} onClose={() => setOpen(false)} />`。打开前让触发按钮持有焦点并保留按钮。组件收起时还焦。避免宿主重复监听侧栏和悬浮窗的 Escape，宿主菜单或编辑器处理 Escape 时调用 `preventDefault()`。宿主局部样式如 `#ledger .agent-chat-root.chat-drawer { top: 64px; }` 避开顶栏。
- 直接挂 `<ChatWidget binding={binding} />` 即有悬浮球，首开前不会取数和展示待确认角标。若宿主已有首次触发按钮，点击后挂 `<ChatWidget binding={binding} defaultOpen />` 可立即展开。两种入口第一次打开后都应保持挂载，收起期间继续收流，切换登录仍走身份清理。内嵌按需挂 `ChatPanel`，独立页才传 `ChatPage home`。仅 API 组合不导入对话模块。
- 复用宿主 `react`、`react-dom` 19.2.5，`@types/react` 19.2.7，`@types/react-dom` 19.2.3。无需 `react-markdown`。下表版本取自[研发测试宿主清单](../../../test-host/package.json)和[对应锁](../../../test-host/package-lock.json)。

| 新增包 | 用途 | 声明 | 锁定 |
| --- | --- | --- | --- |
| clsx | 静态 | ^2.1.1 | 2.1.1 |
| lucide-react | 静态 | ^0.511.0 | 0.511.0 |
| mdast-util-find-and-replace | 静态 | ^3.0.2 | 3.0.5 |
| mdast-util-from-markdown | 静态 | ^2.0.2 | 2.1.0 |
| mdast-util-gfm | 静态 | ^3.1.0 | 3.1.0 |
| micromark-extension-gfm | 静态 | ^3.0.0 | 3.0.0 |
| mdast-util-math | 动态 | ^3.0.0 | 3.0.0 |
| micromark-extension-llm-math | 动态 | ^3.1.0 | 3.1.0 |
| prismjs | 动态 | ^1.30.0 | 1.30.0 |
| katex | 动态 | ^0.16.21 | 0.16.47 |
| mermaid | 动态 | ^11.6.0 | 11.17.2 |
| @types/katex | 开发类型 | ^0.16.7 | 0.16.8 |
| @types/prismjs | 开发类型 | ^1.26.5 | 1.26.6 |

未测项由对应仓或平台验收，包括真实宿主注册与跨页认证、生产代理、组合锁与预算、仅 API 派生、Java、数据库、真实 Agent 和模型。本单未改动这些项目。
