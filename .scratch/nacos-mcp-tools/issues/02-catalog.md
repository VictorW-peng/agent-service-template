# 请求级工具与故障恢复

Status: done

> 本工单的完成状态仅适用于首版 HTTP 实现。[官方 SDK 接入规格](../spec.md)单独验收。

Blocked by: 无

负责人：后端工具目录。依据[首版设计](../design.md)。

tools/catalog.py、MCP 传输与目录测试。使用 01 约定的注册接口，可注入测试替身。open_catalog() 异步上下文，await catalog.for_run(run_id) 返回 toolkit、unavailable（list[str]）、await call(service,name,arguments)。模型工具失败经 agent 识别，协调 03。使用 jsonschema、mcp，直接依赖声明交给 01。

- [x] 验证契约、授权、调用日志、并发刷新、故障隔离和同版本恢复。

在 backend/ 执行 `uv run --locked python -m unittest discover -s tests`，22 项通过。目录测试覆盖模型和业务调用范围、入参校验、服务间名称冲突、调用记录、Schema 漂移、并发刷新与在途失效、发现超时和同版本后台恢复。传输测试通过回环地址分别列举并调用 Streamable HTTP 与 SSE 服务。
