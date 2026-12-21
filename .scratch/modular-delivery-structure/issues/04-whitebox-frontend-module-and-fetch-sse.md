# 04: 白盒前端对话模块抽取、跨鉴权 fetch SSE 与研发测试宿主

Status: done

Blocked by: 02: 后端可配置 API 前缀与静态站托管清理

## What to build

将原独立前端工程拆分为“可白盒挂载到宿主前端的对话模块”与“仅限模板研发期使用的测试宿主”。对话模块在内部以单向边界隔离纯协议状态核心与可自由修改的界面组件，并升级为支持自定义接口基地址、动态鉴权请求头与凭据策略的 `fetch` 流式 SSE，使同一份白盒代码同时兼容 Cookie 登录与 `app-service-platform` 的 Bearer Token 登录；测试宿主通过 `/api/agent` 代理直连真实后端，完整承接原有 5 套契约与浏览器回归并补充双鉴权与前缀代理验收。

## 依据与交付接口

- **规格依据**：[用户故事 6、7、8、9、16](../spec.md#user-stories) · [实现决策 1、5](../spec.md#implementation-decisions) · [验收清单 MS01、MS08、MS09](../spec.md#验收清单)
- **设计依据**：[模块 E：白盒前端对话模块](../design.md#模块-e白盒前端对话模块frontend-module) · [模块 F：研发测试宿主与静态边界检查](../design.md#模块-f研发测试宿主与静态边界检查test-host) · [关键流程 · 2 前端 fetch 流式 SSE 鉴权合并与撤权流程](../design.md#2-前端-fetch-流式-sse-鉴权合并与撤权流程) · [测试设计 · 接缝 4](../design.md#测试设计)
- **向上下游交付**：向 05 交付定型的白盒前端对话模块目录结构（含协议核心、界面组件、受保护业务渲染器入口与作用域化样式表），向 06 交付完整绿灯的研发测试宿主与静态导入边界检查。

## Acceptance criteria

- [x] **MS01（前端单向边界）· 模块分层与导入检查**：白盒前端对话模块分为协议核心层、界面组件层与业务渲染器层；静态导入检查强制协议核心层零 UI 组件、零 CSS、零组件库与零 Markdown 库依赖，组件层与渲染器层仅单向依赖核心层，且禁止引用示例目录。
- [x] **MS08 · 统一传输配置与 `fetch` 流式 SSE**：对话提供器支持配置接口基地址、动态鉴权请求头提供函数（同步/异步）与凭据策略；底层普通请求与实时事件订阅统一改走基于 `fetch` 可读流的传输实现，携带自定义鉴权头与视图身份标记，收到 401/403/409 鉴权失败立即关闭视图而不死循环重连，完整保留实时预览合并、游标恢复、退避重连、身份切换清空与撤权关闭帧语义。
- [x] **MS08 · 测试宿主与 5 套回归全绿**：研发测试宿主配置 `/api/agent` 开发代理，提供 Cookie 与 Bearer Token 双鉴权测试入口，支持子路径完整对话页与嵌入宿主页；原有 5 套契约与 Playwright 浏览器回归测试全部通过，并新增 `/api/agent` 代理与 Bearer Token 鉴权 SSE 验收用例。
- [x] **MS09（样式隔离与主题回退）**：样式表移除对宿主全局 `body` 与 `:root` 的污染，收敛到模块作用域内；颜色、边框、背景与字体变量优先引用宿主 `--app-*` 语义变量并提供默认回退值，在有/无宿主主题变量下均正常展示。

## 验证记录

实现提交 `deaff4b`，合入交付基线后的版本为 `29cd90c`。以下命令在 `test-host/` 运行，使用 Node.js 24、Chromium 和本机已安装的锁定 Python 环境。同步至 `42023f2` 后前端模块、测试宿主与浏览器服务均无变化。

- **MS01**　`npm ci --prefer-offline --no-audit --no-fund` 安装原锁文件依赖，`npm run build` 通过导入检查、TypeScript 检查与 Vite 构建。反例覆盖核心引入 DOM、组件、样式及外部库，跨层类型和运行时引用，以及别名、动态导入、通配符及示例路径。
- **MS08 传输与 MS09 主题**　`BROWSER_PORT=18745 npm run test:contract -- --output test-results/final-contract` 通过 42 项。验证同步与异步请求头、凭据策略、子路径、逐字节 UTF-8 与 CRLF、多行数据、游标继承、断线重连、身份复核、撤权和 SSE 401/403/409 不重试。普通请求的对象级拒绝仍保留已获准的历史。浏览器核对无主题时的默认色、注入宿主变量后的字体与配色，以及宿主同名元素不受影响。
- **MS08 浏览器联调**　`npm run test:e2e` 的 chat、embedded、reading、streaming 四组共 41 项通过。Vite 透传 `/api/agent` 至真实后端测试服务，使用 SQLite 和确定性模型。Cookie 与 Bearer 均覆盖完整页、面板、侧栏、刷新、登录切换、收到和丢失撤权帧。自定义工具卡片限嵌入宿主，异常时回退原始输出。
- **MS08 前缀重写补测**　在分离加载与错误提示组件前，使用 `AGENT_API_PREFIX=/api STREAM_STAGE=candidate STREAM_CASES=pause npx --no-install playwright test -g 'uses the agent proxy|pause history' --output test-results/proxy-rewrite`，4 项通过。验证代理将 `/api/agent` 改写至 `/api`，以及无历史和长历史下的未持久化预览及确认结果。后续组件拆分未改动代理与流式逻辑。
- **警告与范围**　测试宿主构建有单块 JS 大于 500 kB 的提示。端到端复跑出现一次 SQLAlchemy 的 aiosqlite 异步关闭任务未完成警告，断言与会话清理通过。五套默认回归无跳过。未启用 PostgreSQL、真实模型、容器和长时性能矩阵，本单无相关后端或部署改动。宿主副本接入构建由集成验收记录。
