# 07: 单次操作确认卡片、倒计时防重锁定与跨入口撤权恢复回归

Status: done

Blocked by: [02: 嵌入式三态对话入口、右下角 AI 悬浮球与跨入口会话接续](02-embedded-entries-widget-and-host-binding.md), [04: 渐进式工具步骤条、五类结果展示状态、保密边界与可选调试模式](04-progressive-steps-output-status-and-debug.md)

## 交付目标

当助手准备执行需要用户确认的业务操作时，在当前对话流紧贴底部输入舱上方直接呈现大圆角内嵌确认卡片（不使用全屏遮罩，在嵌入式悬浮窗、侧栏或内嵌面板中用户仍可自由滚动和对照旁边的宿主业务数据，收起为右下角 AI 悬浮球时角标实时提示待确认项），清晰展示动作、目标对象、可滚动参数摘要、影响说明与实时倒计时；点击同意或拒绝立即锁定防连点，拒绝后本轮继续流式输出后续只读分析建议，到期、停止或已在另一入口处理时自动锁定并同步最新状态；已结束的确认请求收拢为紧凑只读条目，明确区分「我的决定」与「业务系统执行结果」，且断线重连、历史回看与账号切换撤权全程安全可靠。

## 分工与接口

衔接 `02` 的嵌入式入口／右下角 AI 悬浮球角标与 `04` 的过程步骤轨迹，补齐协议核心确认事件状态机与提交接口、内嵌 `ConfirmCard` 与历史决定／执行事实状态条，并在同源 Cookie 与 Bearer 委托双鉴权模式下完成全入口身份隔离与断线恢复回归。

- **规格依据**：[故事 18、25～31](../spec.md#user-stories) · [决策 7](../spec.md#implementation-decisions) · [验收清单 UI08、UI09](../spec.md#验收清单)
- **设计依据**：[模块与接口 §1、§2 决策 A](../design.md#模块与接口) · [数据结构 §1](../design.md#数据结构) · [关键流程 §1、§3.1、§3.2](../design.md#关键流程) · [测试设计 §2.4、§3](../design.md#测试设计)

### 关键契约与边界约束

- **流式确认事件归并与快照权威校准**：协议核心运行模型接入 `pending_confirmation` 与 `confirmations` 列表；`core/stream.ts` 按事件游标序号处理 `confirmation.requested`（写入活动运行 `pending_confirmation`）与 `confirmation.resolved`（清除同 ID 待确认项并归入 `confirmations`），忽略序号不大于快照游标的补读旧事件；`decideConfirmation(runId, confirmationId, "approve" | "reject")` 请求 `POST {prefix}/runs/{rid}/confirmations/{cid}`，收到 `409`（另一入口已处理或刚过期）或 `503`（结果待核实）时自动重读会话快照校准并以轻提示告知用户。
- **内嵌确认卡防误触与悬浮球联动**：`ConfirmCard` 不使用遮挡宿主页面的全屏模态遮罩；点击任一按钮后立即双按钮锁定进入提交态；当依据 `expires_at` 计算的剩余秒数归零、用户点击「停止本轮」（`stopping`）或运行离开 `running` 状态时，立即禁用按钮并提示已截止或已结束；存在有效 `pending_confirmation` 且 `ChatWidget` 处于最小化悬浮球态时，右下角悬浮球高亮显示待确认角标。
- **用户决定与业务执行事实分层展示**：确认结束后收拢入 `StepTrace` 过程轨迹为紧凑只读条目，并列呈现**用户决定**（已同意／已拒绝／确认超时／请求已失效及公开 `reason`）与**业务执行结果**（执行中／业务已完成／未发出／业务系统拒绝／执行失败／结果待核实请勿重复提交，附公开 `result_summary`）；同一运行多次确认按顺序保留只读历史，同一时刻至多展开一张有效待确认卡片，重试该轮问题必须按新运行的确认请求重新决定。

## 验收

本单完整承接 `UI08`，并收口 `UI09` 的双鉴权身份切换、运行中撤权、单对象拒绝与断线重连回归。

- [x] **UI08 内嵌确认卡片、实时倒计时锁定与非遮挡宿主交互**：扩展浏览器联调测试夹具注册需确认的模拟写操作工具（带实际写入计数与可控超时），在独立完整页与嵌入式窄侧栏／悬浮窗分别验证：触发待确认请求时紧贴输入舱上方展示动作、对象、可滚动参数摘要、影响与递减倒计时，旁侧宿主页面按钮仍可自由点击交互，且 `ChatWidget` 收起至右下角悬浮球时实时显示待确认角标。
- [x] **UI08 同意防连点、拒绝续答、到期／停止失效、双入口 `409` 同步与决定／执行事实区分**：在浏览器逐项验证：点击同意立即锁定按钮且下游模拟写入仅执行一次，解决后准确显示“已同意 + 业务已完成（含回执摘要）”；点击拒绝收拢为“已拒绝 + 未发出”且本轮继续流式输出后续只读排查建议；倒计时归零或派发前点击停止立即禁用按钮且未发生写入；双标签页打开同一会话时一端抢先决定、另一端点击收到 `409` 后自动重读快照同步为已处理并弹出轻提示；断线重连恢复仍有效的待确认卡片、绝不重新激活历史已解决请求，且重试该轮问题重新发起新的确认请求。
- [x] **UI09 双鉴权身份隔离、运行中撤权暂停恢复、单对象拒绝与后台切回复核回归**：在同源 Cookie 与 Bearer 委托双模式下完整回归：调用 `resetChatIdentity()` 切换账号立即清空上一位用户的会话、草稿、格式选择、历史滑出层、悬浮球角标与待确认卡片；运行或等待确认期间触发 `access.closed` 立即停止订阅并切换至准入回退页，恢复权限后可重开继续；单对象权限拒绝保留当前会话；后台标签页切回前台先经 `GET /app` 复核本人身份再恢复刷新；复核全部端到端套件绿灯且公开页面与报文零内部用量／审计字段泄露。

## 验证记录

- **构建与静态边界门禁**（`test-host/`）：执行 `npm run build`（`node scripts/check-imports.mjs && tsc --noEmit && vite build`），通过；`core/stream.ts` 仅导入 `./types`，`katex` 与 `mermaid` 维持独立异步分包。
- **协议契约浏览器测试**（`BROWSER_PORT=18763`）：执行 `npx playwright test -c playwright.contract.config.ts tests/framework/contract.spec.ts`，**56/56 通过**（覆盖流式 `confirmation.requested` / `confirmation.resolved`、游标 `seq <= snapshotCursor` 补读忽略、防连点锁定、倒计时归零与 `run.stopping` 立即锁定、`409` / `503` 自动快照同步与 Toast、七类用户决定与业务执行事实分层展示、多确认顺序只读轨迹、重连恢复与 `access.closed` 切换 `ChatAccess`）。
- **端到端浏览器回归**（`BROWSER_PORT=18763`、`BROWSER_HOST_PORT=18764`，对接真实 `browser_service.py` 可计数写工具 `submit_work_order`）：执行 `npx playwright test tests/framework/embedded.spec.ts tests/framework/chat.spec.ts`，**38/38 通过**（覆盖独立完整页与窄侧栏／悬浮窗内嵌 `ConfirmCard` 非遮挡宿主按钮、参数区内部滚动、`ChatWidget` 悬浮球待确认角标同步、同意单次执行与回执摘要、拒绝续答只读建议、2s 超时与停止前 0 写入、双标签页并发 `409` 自动同步与 Toast、重连恢复有效请求、重试生成新确认请求，以及 Cookie/Bearer 双模式下的 `resetChatIdentity()` 全量清理、待确认期撤权恢复、`403 object_denied` 保留会话、切回前台复核 `GET /app` 与公开页面/报文零内部用量/审计泄露）。
