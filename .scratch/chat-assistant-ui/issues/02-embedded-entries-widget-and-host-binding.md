# 02: 嵌入式三态对话入口、右下角 AI 悬浮球与跨入口会话接续

Status: done

Blocked by: [01: 自包含主题底座、独立完整对话页与重试分支原地切换](01-standalone-chat-theme-and-retry-branches.md)

## 交付目标

在宿主业务页面工作的用户无需宿主额外编写开关按钮，即可通过页面右下角的圆形 AI 悬浮球随时点击展开大圆角悬浮对话窗，在悬浮窗与右侧悬浮卡槽侧栏（支持左边缘拖拽调宽）之间一键切换停靠形态，或最小化收起回右下角悬浮球（后台运行继续保活并以角标提示），同时兼容宿主受控侧栏与页面常驻内嵌面板。三类嵌入容器均采用干净克制的高区分度悬浮卡片边框与舒展阅读宽度，左上角固定展示 AI 助手品牌标识与名称，右上角提供独立的「新建对话」与滑出式「历史记录」图标入口，消息流与底部胶囊输入舱融为同一底色画布，并在输入框下方工具栏按需开关「携带当前页面对象」，默认自动跟随宿主页面亮暗与品牌主题。

## 分工与接口

在 `01` 的自包含主题与对话骨架之上，交付 `ChatWidget`、`ChatDrawer`、`ChatPanel` 三类嵌入式入口、嵌入态顶栏与历史记录滑出面板，以及宿主绑定上下文标签与跨入口会话接续能力。

- **规格依据**：[故事 4～6、8、10](../spec.md#user-stories) · [决策 1、2](../spec.md#implementation-decisions) · [验收清单 UI03](../spec.md#验收清单)
- **设计依据**：[模块与接口 §1、§3.1](../design.md#模块与接口) · [数据结构 §2](../design.md#数据结构) · [测试设计 §1、§3](../design.md#测试设计) · [嵌入式三态静态原型](../../../docs/prototype/chat-entries.html)

### 向后续工单交付的共享契约

- **嵌入式入口公开签名**：对外导出 `ChatWidget`（支持 `defaultLayout?: "floating" | "drawer"` 与 `defaultOpen?: boolean`），保留并升级 `ChatDrawer` 与 `ChatPanel`；三类嵌入入口均不修改宿主页面 URL 与 `document.title`，并在 `resetChatIdentity()` 触发身份重置时同步清理浮层、角标与绑定草稿状态。
- **宿主绑定与输入舱工具栏槽位**：`useChatBinding` 扩展可选 `contextLabel?: string`（并在绑定条目结构中预留 `outputType?: string` 供 `06` 接入）；输入框文本域下方工具栏左侧并排承载 `06` 的「回答格式」胶囊与本单的「携带页面对象」开关胶囊（用户单次取消勾选时本轮提问不附带宿主 `context`，切换绑定 `key` 时恢复默认开启）。
- **悬浮球状态角标接口**：右下角 `.ag-launcher-fab` 圆形悬浮球暴露活动状态计数衍生通道，收起期间存在活动运行时显示实时运行提示，并向 `07` 预留待确认请求计数高优角标联动。

## 验收

本单完整承接 `UI03`。

- [x] **UI03 嵌入式容器视觉边界、AI 品牌顶栏与历史记录滑出面板**：对照已确认原型在宿主测试页验证悬浮窗（约 `472×688px`）、侧栏（默认 `clamp(460px, 30vw, 528px)` 且支持左边缘拖拽调宽）与常驻内嵌面板采用无顶部彩条的圆角悬浮描边与立体阴影，消息流与输入舱共处同一底色画布；验证顶栏左上展示 AI 助手图标、助手名与当前会话副标题，右上独立「新建对话」与「历史记录」按钮可滑出带搜索、时间分组、切换与活动禁删保护的历史面板，且全程不篡改宿主地址栏与页面标题。
- [x] **UI03 右下角圆形 AI 悬浮球、停靠互切与后台保活**：验证 `ChatWidget` 默认渲染右下角圆形 AI 悬浮球，点击展开悬浮窗、顶栏一键切换为右侧边栏停靠并可切回悬浮窗、点击最小化收起回悬浮球并还原触发焦点；验证运行进行中收起至悬浮球后实时流不中断、悬浮球显示活动提示，再次展开后回答完整接续，同時兼容宿主受控 `ChatDrawer` 与常驻 `ChatPanel`。
- [x] **UI03 页面关联对象胶囊开关、宿主主题跟随与跨入口会话接续**：验证 `useChatBinding` 传入 `context` 与 `contextLabel` 时输入框下方工具栏显示可开关的「携带页面」胶囊，开启与关闭分别决定 `POST /runs` 是否携带 `context`，切换宿主对象 `key` 正确隔离会话；验证嵌入态默认跟随宿主亮暗状态及 `--app-color-*` 品牌变量、支持 `ChatProvider` `theme` 显式覆盖，且同一用户在完整页、悬浮窗、侧栏、内嵌面板与 HTTP API 之间可无缝接续同一 `session_id`。

## 验证记录

- **构建与静态边界检查**：在 `test-host/` 执行 `npm run build`（`node scripts/check-imports.mjs && tsc --noEmit && vite build`），通过（`dist/assets/index-*.js`、`dist/assets/index-*.css` 正常产物，导入方向与 TypeScript 严格检查零错误）。
- **嵌入式入口与 UI03 浏览器回归**：使用保留端口 `BROWSER_PORT=18753`、`BROWSER_HOST_PORT=18754` 执行 `npx playwright test tests/framework/embedded.spec.ts`，20/20 通过，覆盖嵌入式 AI 品牌顶栏、`HistoryOverlay`（搜索/按日分组/切换/活动运行禁删/确认删除）、`ChatDrawer` 左边缘拖拽调宽与关闭还原焦点、`ChatWidget` 圆形 AI 悬浮球、悬浮窗与侧栏一键互切、收起保活与运行/待确认角标通道、`resetChatIdentity()` 清理浮层/角标/草稿、输入舱底部「携带页面对象」胶囊开关及切换 `key` 重置、宿主亮暗与 `--app-color-*` 跟随及 `ChatProvider theme` 覆盖，以及跨 HTTP API / `ChatWidget` / `ChatDrawer` / `ChatPanel` / `ChatPage` 接续同一 `session_id`。
- **关联回归套件**：同端口运行 `tests/framework/reading.spec.ts`（14/14 通过）、`tests/framework/chat.spec.ts`（11/11 通过）与 `playwright.contract.config.ts` 下的 `tests/framework/contract.spec.ts`（48/48 通过）。
