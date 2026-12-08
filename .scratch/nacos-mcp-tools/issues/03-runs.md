# 接入生命周期与运行入口

Status: ready-for-agent

Blocked by: 无

负责人：后端运行入口。依据[规格](../spec.md)与[设计](../design.md)。

main.py、agent.py 与运行入口测试。使用 02 的 open_catalog()、for_run(run_id)、toolkit、unavailable、call，测试可注入替身。

- [ ] 验证首次发现、两种响应、部分回答、超时和原有本地能力。
