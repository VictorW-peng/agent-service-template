# 固定版本的注册发现

Status: done

> 本工单的完成状态仅适用于首版 HTTP 实现。[官方 SDK 接入规格](../spec.md)单独验收。

Blocked by: 无

负责人：后端注册发现。依据[首版设计](../design.md)。

settings.py、tools/nacos.py 以及 pyproject、uv.lock。NacosRegistry() 为异步上下文，configured 属性指示有 Data ID，await read_bindings() 返回 dict[str, Binding]（单项错误记录且隔离），await resolve(binding) 返回同一固定版本的 Endpoint 候选列表。Binding 具备 name, version, tools, model_tools（None 代表全部，否则 frozenset）, description。Endpoint 具备 url, transport（streamable_http/sse）, headers, schemas（原名到输入 JSON Schema）。

- [x] 离线验证 Nacos 3.3.1 配置内容、服务详情和工具元数据格式，校验同一身份、固定版本、两层授权及凭据来源。后端运行 `uv run --locked --offline python -m unittest discover -s tests`，11 项通过，其中 6 项为注册发现测试；`uv lock --check --offline` 通过。
- [x] 真实响应格式。更新授权后，运行身份 `agent` 成功读取 `public / DEFAULT_GROUP / agent-service-template`，解析 `langchain-docs@1.0.0`，核对到 3 个登记工具和 Streamable HTTP 端点。两条调用路径的现场结果见[集成验收](04-acceptance.md)。
