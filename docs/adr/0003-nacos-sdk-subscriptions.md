# 通过 Nacos 官方 Python SDK 接入配置中心与 MCP 注册中心

> **状态　现行**　Nacos 监听配置并订阅精确版本，更新 [0002](0002-mcp-service-version-binding.md) 的刷新方式。见[工具指南](../current/agent-service.md#工具接入与结果展示)。

本决策取代 [ADR 0002](0002-mcp-service-version-binding.md) 中关于绑定变更在重启后生效的约定。业务方在 Nacos 页面发布配置后，运行中的 Agent 通过订阅更新可用工具。

重新设计采用官方包 `nacos-sdk-python`。`NacosConfigService` 负责读取并监听该 Agent 在指定命名空间和分组中的 Data ID。`NacosAIService` 负责查询、订阅和取消订阅绑定指定的精确版本。真实环境验收须覆盖从页面发布到同一 Agent 进程刷新工具的完整过程。[官方 SDK 接口](https://pypi.org/project/nacos-sdk-python/3.2.0/)

每个业务 Agent 独立决定何时采用 MCP 新版本。注册中心发布 `1.0.1` 后，绑定 `1.0.0` 的 Agent 继续按 `1.0.0` 发现服务和核对工具，前提是该版本在线且端点可用。业务方在该 Agent 自己的 Data ID 中把绑定改为 `1.0.1` 并发布后，由配置监听触发版本切换。若绑定的旧版本下线，该服务按指定版本不可用处理。

项目负责解释 `tools` 与 `modelTools`，核对登记定义与 MCP 端点实际列出的工具，并分别向业务代码和模型提供获准工具。调用端点使用 MCP 客户端。

Agent 应用撤权变更后，按新授权检查所有尚未发往 MCP 端点的调用，包括已向模型展示的工具。从 `modelTools` 移除工具会撤销模型调用权限，从 `tools` 移除会同时撤销业务代码和模型的调用权限。已发往端点的调用允许完成。

运行中的 Agent 与 Nacos 暂时断连时，可继续使用该进程最近一次验证通过的绑定和工具范围。重连后立即核对最新配置和服务登记。断连期间发布的撤权，在该实例收到并应用授权变更后生效。
