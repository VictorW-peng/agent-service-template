# 固定版本的注册发现

Status: ready-for-agent

Blocked by: 无

负责人：后端注册发现。依据[规格](../spec.md)与[设计](../design.md)。

settings.py、tools/nacos.py 以及 pyproject、uv.lock。NacosRegistry() 为异步上下文，configured 属性指示有 Data ID，await read_bindings() 返回 dict[str, Binding]（单项错误记录且隔离），await resolve(binding) 返回 Endpoint。Binding 具备 name, version, tools, model_tools（None 代表全部，否则 frozenset）, description。Endpoint 具备 url, transport（streamable_http/sse）, headers, schemas（原名到输入 JSON Schema）。

- [ ] 验证真实响应格式、身份、固定版本、两层授权解析和凭据来源。
