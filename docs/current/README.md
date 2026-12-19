# 现行文档

按变更涉及的模块查阅下表。代码路径相对于 `agent-service-template/`。模块文档记录已接受的需求和实际行为，发现偏差时在对应文档中注明并登记缺陷。

| 模块 | 文档 | 代码范围 | 说明 |
| --- | --- | --- | --- |
| 业务 Agent 开发 | [架构与开发指南](../business-agent.md)、[代码归属](../adr/0004-business-code-ownership.md) | `backend/app/business/` `backend/app/extensions.py` `backend/app/framework/extensions.py` `backend/app/bootstrap.py` `frontend/src/business/` `frontend/public/business/` `backend/tests/business/` `frontend/tests/business/` | 从默认助手定制 Agent、工具、业务上下文、页面和业务数据，核对升级保护范围。 |
| 后端 API、Agent 运行与工具 | [Agent 服务与运行](agent-service.md)、[模型参数与分层提示词](agent-service.md#模型参数与分层提示词)、[工具接入与结果展示](agent-service.md#工具接入与结果展示)、[存储选择与会话历史](agent-service.md#存储选择与会话历史)、[HTTP API](../../README.md#http-api)、[运行与模型超时](../../README.md#运行与模型超时) | `backend/app/` `backend/tests/` `backend/pyproject.toml` `backend/uv.lock` `.env.example` `examples/direct-tools/` | 静态 MCP、Nacos 与 HTTP／SDK 直连，运行数据存储、输入受理、SDK 队列、上下文检查点、正文预览与批量保存、超时、停止、重试和恢复。 |
| Nacos MCP 工具 | [环境绑定配置](../../README.md#为业务-agent-准备-nacos-mcp-配置)、[SDK 规格](../../.scratch/nacos-mcp-tools/spec.md)、[集成验收](../../.scratch/nacos-mcp-tools/issues/08-validation.md) | `backend/app/framework/tools/` `backend/app/framework/config/settings.py` `backend/tests/` | 配置监听、精确版本订阅、业务与模型授权、契约校验及断连恢复。 |
| 对话页面与流式响应 | [网页对话](web-chat.md)、[完整页原型](../prototype/web-app.html)、[嵌入与侧栏原型](../prototype/chat-entries.html)、[浏览器回归](../../README.md#定制与验证)、[复测流式输出](../../README.md#复测流式输出) | `frontend/src/` `frontend/tests/` `frontend/scripts/check-imports.mjs` `frontend/playwright*.config.ts` `backend/tests/browser_service.py` | 完整页、侧栏、面板的会话绑定、流式回答、详情与恢复。 |
| 发布与部署 | [选择存储](../../README.md#选择存储)、[首次部署准备](../first-deployment.md)、[Compose 部署与检查](../../README.md#compose-部署与检查)、[流式输出部署与回退](../../README.md#流式输出部署与回退)、[模板与业务应用发布](../releases/README.md) | `scripts/` `compose.yaml` `Dockerfile` `.dockerignore` `.gitignore` `frontend/nginx.conf` `backend/app/serve.py` `backend/app/framework/db/` | PostgreSQL 单账号迁移与权限校验、SQLite 工作区、模板基线、同版本双镜像交付及同源访问。 |

领域用语见[术语表](../GLOSSARY.md)。新增模块时登记文档相对链接和代码范围，尚无文档时在文档列填“待建”。涉及页面的模块同时链接 `docs/prototype/` 中的现行原型。

## 模块文档模板

```markdown
# 模块名称

## 职责
说明使用者及模块解决的问题。

## 业务规则
使用项目术语描述已接受的规则。

## 页面与接口行为
描述用户或调用方可观察的状态和结果。已有 UI 原型时链接到对应页面。

## 关键数据流
说明数据来源、主要处理步骤和去向。
```
