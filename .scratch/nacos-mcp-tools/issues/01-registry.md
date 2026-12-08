# 固定版本的注册发现

Status: needs-info

Blocked by: 无

负责人：后端注册发现。依据[规格](../spec.md)与[设计](../design.md)。

settings.py、tools/nacos.py 以及 pyproject、uv.lock。NacosRegistry() 为异步上下文，configured 属性指示有 Data ID，await read_bindings() 返回 dict[str, Binding]（单项错误记录且隔离），await resolve(binding) 返回 Endpoint。Binding 具备 name, version, tools, model_tools（None 代表全部，否则 frozenset）, description。Endpoint 具备 url, transport（streamable_http/sse）, headers, schemas（原名到输入 JSON Schema）。

- [x] 离线验证 Nacos 3.3.1 配置内容、服务详情和工具元数据格式，校验同一身份、固定版本、两层授权及凭据来源。后端运行 `uv run --locked --offline python -m unittest discover -s tests`，11 项通过，其中 6 项为注册发现测试；`uv lock --check --offline` 通过。
- [ ] 真实响应格式：现场密码登录 HTTP 200，返回 accessToken、tokenTtl。按现场确认的组名重新读取 `public / DEFAULT_GROUP / agent-service-template`，返回 HTTP 403、业务码 10001（authorization failed）。同一位置用 `nacos` 对照读取成功，配置包含 `langchain-docs` 版本 `1.0.0`。其中 `modelTools` 声明的 `query_docs_filesystem_docs_by_lang_chain` 未列入 `tools`，后端跳过该绑定。业务账号读取和完整服务发现仍待验。
