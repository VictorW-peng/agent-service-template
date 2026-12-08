# 请求级工具与故障恢复

Status: ready-for-agent

Blocked by: 无

负责人：后端工具目录。依据[规格](../spec.md)与[设计](../design.md)。

tools/catalog.py、MCP 传输与目录测试。使用 01 约定的注册接口，可注入测试替身。open_catalog() 异步上下文，await catalog.for_run(run_id) 返回 toolkit、unavailable（list[str]）、await call(service,name,arguments)。模型工具失败经 agent 识别，协调 03。使用 jsonschema、mcp，直接依赖声明交给 01。

- [ ] 验证契约、授权、调用日志、并发刷新、故障隔离和同版本恢复。
