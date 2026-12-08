# 集成与真实环境验收

Status: needs-info

Blocked by: 同一 Data ID 的单工具绑定中，模型名单超出业务授权范围，等待发布有效绑定。

负责人：集成验收。依据[规格](../spec.md)与[设计](../design.md)。

- [x] 已将前十项离线验收逐项记录到[规格验收清单](../spec.md#验收清单)。
- [x] 已记录实际命令、环境、运行 ID、脱敏结果及未验项。
- [x] 真实发现和调用。运行身份 `agent` 读取 `public / DEFAULT_GROUP / agent-service-template`，解析 `langchain-docs@1.0.0`。登记与端点均列出 3 个工具，传输为 Streamable HTTP。
- [x] 实际授权隔离。业务可调用 `search_docs_by_lang_chain` 和 `submit_feedback`，模型可见的远程工具只有搜索。业务请求未授权的 `query_docs_filesystem_docs_by_lang_chain` 收到本地 `ToolCallError`。
- [x] 业务运行 `58e90dc20cf84c32bd5a56a9d40dd015` 实际搜索 LangGraph 的 thread_id，返回文档标题、链接和段落。通过 FastAPI TestClient 调用真实 `POST /api/runs`，运行 `390d789102b247699ce3e635b0bcf3b6` 调用远程搜索和本地时钟，回答说明 thread_id 如何关联检查点，并给出 Python 和 JavaScript 的持久化文档链接。
- [ ] 单工具授权复验。再次读取同一 Data ID，`tools` 只含 `submit_feedback`，`modelTools` 只含 `search_docs_by_lang_chain`。注册适配器读取成功并记录 `modelTools exceeds approved tools`，跳过该服务。本次未取得有效的单工具调用结果。

## 验证记录

更新授权后的首轮连接曾触发 5 秒发现超时，服务按设计返回工具不可用提示。随后以相同代码和绑定启动，完成上述真实调用。

对照此前设计联调的原始请求，运行身份 `agent` 用密码登录后，通过 `accessToken` 请求头成功读取同一 Data ID（HTTP 200、业务码 0），并查询到 `langchain-docs@1.0.0` 的 3 个登记工具。该次测试止于服务发现。更新角色与权限前，用相同身份、组和 Data ID 复测，HTTPX 直连和使用环境网络设置均返回 HTTP 403、业务码 10001。现有记录无法确定有效权限发生变化的原因。

评审修复和可配置组名集成后，在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，38 项通过。新增验证包括同一运行 ID 的业务与模型分派、调用超时、同版实例恢复、默认审计输出和显式名单的登记差异。

2026-12-08，在 Windows 工作树运行，后端复用项目现有虚拟环境。七个跨模块用例通过 FastAPI 生命周期与运行 API，使用真实的注册解析、工具目录、MCP 分派和 AgentScope 工具循环；Nacos HTTP、MCP 会话及模型 HTTP 边界使用测试替身。独立的传输测试另起本机 MCP 端点，验证 streamable HTTP 与 SSE 的列举和调用。

| 目录 | 实际命令 | 结果 |
|---|---|---|
| backend | `uv run --locked --offline python -m unittest discover -s tests` | 32/32 通过，覆盖 7 个跨模块场景。 |
| frontend | `npm run test:e2e` | 集成分支 TypeScript 检查、Vite 构建成功，Playwright 5/5 通过。 |

可控模型在运行中请求设备状态和工单。设备端点返回错误，工单返回记录 7，两种响应均保留工单并指出设备结果无法核实。普通响应运行 ID 为 `0c9183c074744f4fb79b3edfe52c0a2e`，流式响应为 `c9bb9294b56d4b96865853efb8b17436`。随后单独查询工单成功，运行 ID 为 `0fd7d8c6a41142cc9f24d49f698e8867`。以上均为离线测试运行。
