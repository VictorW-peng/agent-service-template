# 08 独立首管开通与前台准备

Status: ready-for-agent

Blocked by: 07

依据[规格](../spec.md)和[设计](../design.md) M2、F1、F4，A01、A02、A06、A11。本仓实施与自审由 Agent 模板负责人承担，平台主对话统筹独立评审与跨仓验收。

## 交付与验收

- [ ] service prepare 从实际目标确认到按需开户后才返回成功，随后 start 独立复验。独立 admin-init 可在无 Web 时恢复，已有首管无输入重跑不改授权或口令，桥接和 SQLite 跳过不适用步骤。
- [ ] 真实库覆盖并发开户与芯境首访、预关联和指定本地首管、无终端、异常成员与绑定、首管提交前后中断。未就绪时登录、成员写入和业务均拒绝，普通成员不能抢占保留号。输入和审计无秘密。

## 验证记录

2026-12-29 tests/framework/test_startup_postgres.py 使用独立 PostgreSQL 17.12 空库。先复现缺管理员仍成功、重复确认实例不稳定和非轻量接收开通文件。修正后 test_interactive_approval 模拟终端拒绝、确认和无输入重跑，真实目录与绑定一致。test_first_admin_input_requires_light 通过。test_light_prepare_and_recovery 无终端缺输入保留结构并阻断，单独开通、重复执行不读新秘密，只有一条审计。test_actual_login_and_history_without_model 使用真实 lifespan 和 ASGI，登录、成员、台账、无模型 503 和会话无新增通过。

test_xinjing_only_admin_concurrency 使用本地合成签发夹具，开通前拒绝 Web，审计异常回滚后双并发开通产生唯一首管、审计及关联，芯境可进入而本地拒绝。未访问外部签发方。替换旧手工 SQL 的测试与导入边界等 25 例通过。自审核对短任务进程作用域、普通成员编号与锁内复查。生产分离实机、真实芯境首访并发及异常数据矩阵未完整验证，不勾选。
