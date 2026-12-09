# 运行入口与同进程回归

Status: ready-for-agent

Blocked by: 无

负责人：运行入口。按[设计](../design.md)测试设计 2–9 和 [05 接口](05-sdk.md)改造 test_mcp_acceptance，按需调整运行入口和 test_runs。使用注册适配器替身独立开发，合入 05、06 后完成验证。

- [ ] 同进程验证配置增删、版本切换和回滚、独立 Data ID 与登记事件。
- [ ] 验证模型实际可见范围、业务调用、撤权、局部故障与脱敏记录。
