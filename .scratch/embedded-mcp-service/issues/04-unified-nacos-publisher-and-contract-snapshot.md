# 04: 共享 Nacos SDK 加固、同仓统一暴露注册降级与契约快照脚本

Status: ready-for-agent

Blocked by: 02: 工具编译、`/mcp` 安全隔离与只读七阶段调用管线

## What to build

在单仓内彻底统一出站 Nacos 消费端与入站 `/mcp` 暴露端的配置体系、传输协议元数据与完整 Schema 比对逻辑，并提供发布前契约快照检查工具：

1. **前置重构：共享 Nacos SDK 3.2.0 加固模块**：从既有出站 Nacos 模块中抽离共享的 SDK 3.2.0 建连配置校验（复用 `NACOS_BASE_URL`、gRPC 端口范围校验、密码认证）、脱敏日志过滤、非空令牌登录保护与完整退出清理（含 `redo_service.close_client()`）模块，使出站订阅端与入站发布端共用同一份加固实现且既有出站测试行为零变化。
2. **同仓统一 `MCPNacosPublisher` 与默认降级**：当开启 `AGENT_MCP_SERVICE_ENABLED=true` 且 `AGENT_MCP_NACOS_ENABLED=true` 时，使用独立解耦的 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION`（不随 `application.json` 业务版本变动）查询远端精确版本——不存在则发布定义并登记端点（写入 `protocol="mcp-streamable"`、`frontProtocol="mcp-streamable"`、`exportPath="/mcp"` 与含 `protocol`/`address`/`port`/`path="/mcp"` 的端点元数据），已存在则复用既有同源 `contracts_match` 核对协议、路径与完整规范化 JSON Schema，一致时仅登记端点、冲突时**绝不静默覆盖**；默认 `AGENT_MCP_NACOS_REQUIRED=false` 时故障或冲突不阻断主应用启动（`/api/health` 保持 200 并标记 `mcp_service.nacos_status="error"|"conflict"`，`/mcp` 仍可静态直连），设为 `true` 时直接阻断启动；停机时先撤销就绪并尽力下线端点与关闭 Nacos 客户端。
3. **开发期契约快照检查工具**：提供独立的契约快照脚本 `scripts/mcp_contract_snapshot.py`，基于 `compile_exposed_tools` 输出规范化对外工具清单并与快照文件比对（默认只输出差异并以非零码退出，`--write` 显式更新），仅用于开发/CI，不进入运行时镜像。

## 规格与设计依据

- **规格依据**：[用户故事 8、9、22、23](../spec.md#user-stories) · [实现决策 7 契约版本解耦、Nacos 统一协议与健康降级](../spec.md#implementation-decisions) · [验收清单 EM07](../spec.md#验收清单)
- **设计依据**：[§2.4 Nacos SDK 复用接缝](../design.md#24-nacos-sdk-320-客户端复用接缝) · [§3.1–3.2 模块落点](../design.md#3-目标目录改动落点与单向依赖矩阵) · [§5.1–5.2 Nacos 配置与健康状态](../design.md#5-配置项与-apihealth-契约) · [数据结构 §4 统一 Nacos 登记载荷](../design.md#4-同仓统一-nacos-登记载荷) · [关键流程 3 启动降级与停机顺序](../design.md#3-启动nacos-注册降级与优雅停机时序)

### 对后续工单的交接契约

- 向 `05` 提供完整的 Nacos 暴露注册启停接入与 `scripts/mcp_contract_snapshot.py` 交付排除校验基础。

## 验收

本单承接 `EM07`。

- [ ] **共享 Nacos SDK 重构零回归（EM07）**：出站消费端复用新抽离的共享 SDK 加固模块后，既有全部 Nacos 出站测试与静态依赖矩阵测试全部通过。
- [ ] **同仓发布→消费协议往返闭环（EM07）**：验证 `MCPNacosPublisher` 复用 `NACOS_BASE_URL` 配置体系、写入 `mcp-streamable` 及 `protocol`/`address`/`port`/`path="/mcp"` 端点元数据，且其发布的定义与端点可直接被本仓消费端 `NacosRegistry.resolve()` 解析并通过完整规范化 Schema 比对；验证 `AGENT_MCP_SERVICE_NAME` 与 `AGENT_MCP_CONTRACT_VERSION` 完全解耦于 `application.json` 版本。
- [ ] **同版本冲突保护与降级策略（EM07）**：验证远端同版本定义一致时幂等登记端点；验证协议不符、路径不符或嵌套 Schema/枚举变更时绝不覆盖远端，且在 `AGENT_MCP_NACOS_REQUIRED=false` 下主应用正常启动、`/api/health` 返回 200 并报告 `mcp_service.nacos_status="conflict"`（Nacos 不可达时为 `"error"`）且 `/mcp` 仍支持静态直连；验证 `AGENT_MCP_NACOS_REQUIRED=true` 时冲突或注册失败直接阻断启动；验证停机时先下线/关闭 Nacos 客户端且异常不阻断主进程收尾。
- [ ] **契约快照脚本校验（EM07）**：验证 `scripts/mcp_contract_snapshot.py` 能发现新增/删减工具或参数/输出 Schema 变更并以非零退出码报错，`--write` 可显式写入规范快照且再次检查返回 0。
