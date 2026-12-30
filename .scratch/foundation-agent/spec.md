# 应用基座第二批 · 用原登录从台账询问助手

Status: done

## Problem Statement

首批 [React + Java](../../../app-project-templates/.scratch/foundation-local/spec.md) 已能登录和查看工装。默认助手尚未接入正式访问策略，页面的成员快照也无法判断后台运行所依据的那一次登录是否已注销。

## Solution

按[第二批交接](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/planning/application-foundation.md)、[应用身份](../../../docs/platform/contracts/application-identity.md)和[宿主装配](../../../docs/platform/contracts/application-composition.md)，在新建或追加 Agent 的应用中复用 Java 登录、现有对话模块和只读本地工具。先跑通台账侧栏，再复验其他入口及仅 API 组合。

## User Stories

1. 成员只用账号密码登录一次，从台账打开侧栏，问“目前有哪些工装正在使用”，看到 Java 本次授权返回的在用工装。收起后再打开可继续查看。
2. 同一成员能从不同入口回看本人的已交付回答。退出一台设备、换人或权限变化后，后台任务、订阅和确认遵守原登录与当前授权。
3. 宿主开发者按页面选择入口，沿用业务地址和布局。仅用 API 时无需安装对话前端。

## Implementation Decisions

沿用 [ADR 0007](../../docs/adr/0007-chat-entry-points.md) 的入口分工、[ADR 0019](../../docs/adr/0019-user-owned-sessions.md) 的会话归属和[ADR 0030](../../docs/adr/0030-embedded-mcp-service.md) 的服务间隔离。Java 唯一负责成员、登录与权限。Agent 保留现有会话、运行、确认及审计。分工与接口见[设计](design.md)。

## Testing Decisions

通过[评审与复验](review.md)及[平台组合验收](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/planning/application-foundation.md#第六批提交版联验)。离线验证使用模拟应用后端、受控时钟、可暂停的工具和确定性模型。真实组合分别验证 Java 和 Python 的新建与追加。

- [x] **A1** [01 身份](issues/01-access.md) 同一成员的 Cookie、API Bearer 各自通过认证和两项准入。混用、缺凭据、无权、无法核验和网页写保护失败均无副作用。
- [x] **A2** [02 台账](issues/02-ledger.md) 首问及再次取数随授权结果变化。空集、拒绝、故障有别。拒绝管理代办和业务写入，工具调用能关联审计。
- [x] **A3** [03 运行](issues/03-runtime.md) 双登录单退、换人、到期、停用再启用、助手撤权均按影响范围终止运行与订阅，重新登录不能沿用旧确认。
- [x] **A4** [03 运行](issues/03-runtime.md) 仅撤台账权仍可回看本人已交付内容。拦住迟到结果、重新取数和未交付数据复用，无关任务继续。
- [x] **A5** [04 聊天](issues/04-chat.md) 四种入口统一使用同源请求、断线补读和身份清理。切人后无旧画面、迟到结果或待确认操作。
- [x] **A6** [05 装配](issues/05-composition.md) 正式策略与可替换的示例可在实际挂载入口运行，公共认证操作保持原样。向平台交付新建、追加和仅 API 的组合验收条件。

## Out of Scope

本批不新增登录页、账号库、用户凭据、管理或写工具、独立 MCP 工程及旧项目迁移。第三批 Python 和第四批轻量应用复用相同判定语义，芯境、真实模型和部署环境专项另验。

## Further Notes

平台统一评审和派单。规格就绪不表示实现或组合已通过。真实模型的自然语言泛化、生产代理、已提交版本派生结果单列，离线结果只覆盖明确的测试输入。
