# 第四批 · React + Agent 轻量应用

Status: done

## Problem Statement

没有独立业务后端时，现有助手没有应用登录入口。第二批的访问策略依赖外部应用，默认开发身份无法区分成员。第四批要让同一登录直接用于业务、管理和对话。

## Solution

只部署现有 React 宿主和一个 Agent 服务。Agent 服务内的应用模块负责账号密码、成员、角色授权、台账和应用审计。沿用[用户确认的业务原型](../../../app-project-templates/.scratch/foundation-local/prototype.html)、[应用身份](../../../docs/platform/contracts/application-identity.md)和[宿主装配](../../../docs/platform/contracts/application-composition.md)。按[六批计划](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/planning/application-foundation.md)实施，复用第二批助手与同一套宿主。

## User Stories

1. 部署方指定首管。首管从用户菜单进入管理区，开通成员、授权和停用后可返回原业务位置。
2. 成员登录后从[台账打开侧栏](../../../app-project-templates/.scratch/foundation-agent/prototype.html)，问“目前有哪些工装正在使用”，只看到本次获准的在用工装。管理员也不能委托助手改权。
3. 纯对话项目可用独立对话页作为首屏，仍有登录和按权显示的管理入口。仅 API 组合不装聊天界面。

## Implementation Decisions

[设计](design.md)沿用 PY1 的应用契约与测试样例、第二批的对话和运行逻辑。应用表归业务模块，一次登录由同一服务内的正式策略复核。新组合关闭时保持原助手及外部应用对接行为。

## Testing Decisions

离线验证见[评审与复验](review.md)。[平台实测](platform-verification.md)记录了三域迁移、重启和 R06 复验，入口及代理组合见[平台组合验收](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/planning/application-foundation.md#第六批提交版联验)。专项明细按工单标注的环境区分。

- [x] **L1** [01](issues/01-application.md) 在独立业务域初始化指定首管。对照 React 的 12 条路径、14 项应用操作验证登录、成员与角色分权、台账、审计回滚和两种凭据。
- [x] **L2** [02](issues/02-composition.md) 同端口访问应用与助手，匿名仅能办理登录，失效凭据可幂等退出。两权分授，受权查询与台账同源，原登录失效或撤权后阻止相应交付。
- [x] **L3** [02 交接平台](issues/02-composition.md) 在脱离模板仓的派生项目验根路径和子路径、业务与纯对话首屏、仅 API、代理隔离及重启恢复。分别记录离线与真实环境结果。

## Out of Scope

不接芯境，不迁移旧项目，不增注册、验证码、续期、管理代办、工装写入、独立鉴权工程、通用框架或其他服务。

## Further Notes

平台已确认[两个装配接口](design.md#平台装配约定)。[应用模块](issues/01-application.md)和[服务装配](issues/02-composition.md)按公开接口分别实现。联验使用同一套服务和网页。
