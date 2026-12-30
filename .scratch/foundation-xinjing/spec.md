# 第五批 · 从芯境进入轻量应用

Status: done

## Problem Statement

第四批的 React + Agent 已由服务内应用模块负责账号、授权和对话准入。选装芯境后，员工要从新标签页进入同一应用，未获准时不能看到浏览器中另一名员工的数据。

## Solution

沿用[平台身份契约](../../../docs/platform/contracts/application-identity.md#芯境网页入口)、[共同规格 X1–X6](../../../app-project-templates/.scratch/foundation-xinjing/spec.md)和[已演示原型](../../../app-project-templates/.scratch/foundation-xinjing/prototype.html)。优先跑通韩梅首次登记、管理员在「成员」开通、再次点击进入工装台账的流程。未接入的应用保留原登录、管理、助手行为和公开契约。

## User Stories

1. 韩梅重复点击只登记一次。管理员核对完整主体后，可以免密码开通普通成员，或为已有成员关联身份。同名周琳须人工选定，取消不写入。
2. 获准员工再次点击后使用原成员编号、角色与本人历史。台账、助手和工具按当前权限分别复核。入口票据过期不影响已建立的应用登录。
3. 甲已登录时，乙未获准只看到本次结果。乙可显式使用获准的本地账号换人，成功前不恢复甲的数据。另一设备的登录不受影响。

## Implementation Decisions

沿用[第四批轻量组合](../foundation-light/design.md)与[共同设计](../../../app-project-templates/.scratch/foundation-xinjing/design.md)。[01](issues/01-light.md)负责本地验签、登录、成员与业务迁移。[02](issues/02-composition.md)负责环境、预检、装配、导出和代理交接。按[本仓设计](design.md)并行开发，02 用 01 实现合验。

## Testing Decisions

验证范围见[评审及模拟签发验收](review.md)和[平台组合验收](https://github.com/VictorW-peng/ai-agent-platform/blob/7cc36614600cab2e11c3cccc2d7c35bcd0bd6cb1/docs/planning/application-foundation.md#第六批提交版联验)。首跳使用临时签发材料，真实公司芯境和 Oracle 按用户决定免测。

- [x] **X1–X3**　01 验证唯一登记、人工开通或关联、冲突回滚、再进入、撤权和到期。02 验证同端口登录后访问台账与本人对话。
- [x] **X4**　01 验证获准前保留旧登录、获准后仅撤旧次、签发失败不复活。02 交接根路径和子路径的失败隔离、成功复核与跨标签清理。
- [x] **X5–X6**　01 验证三种首访策略、受限本地登录和异常票据。02 验证未接、入口关闭、错误配置、脱敏及分范围导出。

## Out of Scope

不新增服务、登录会话体系、管理工具或页面。不接 OA 查询、芯境内嵌、全局退出或实时撤权通知。Java、Python 独立应用仍由各自后端处理首跳。

## Further Notes

离线测试使用替身、临时密钥和模拟身份。平台另在 PostgreSQL 和 Nginx 上验证模拟签发流程。
