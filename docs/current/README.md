# 现行文档

按变更涉及的模块查阅下表。代码路径相对于 `agent-service-template/`。模块文档记录已接受的需求和实际行为，发现偏差时在对应文档中注明并登记缺陷。

| 模块 | 文档 | 代码范围 | 说明 |
| --- | --- | --- | --- |
| 后端 API、Agent 运行与本地工具 | [模型配置](../../.scratch/agent-service-template-v1/design.md#模型配置)、[一次提问怎样运行](../../.scratch/agent-service-template-v1/design.md#一次提问怎样运行)、[HTTP API](../../README.md#http-api) | `backend/app/` `backend/tests/` `backend/pyproject.toml` | 模型接入、请求校验、工具调用、JSON 和流式响应。 |
| 对话页面与流式响应 | [一次提问怎样运行](../../.scratch/agent-service-template-v1/design.md#一次提问怎样运行)、[本机启动](../../README.md#本机启动)、[浏览器回归说明](../../README.md#compose-部署与检查) | `frontend/src/` `frontend/index.html` `frontend/vite.config.ts` `frontend/tests/` `frontend/playwright.config.ts` `frontend/package.json` `backend/tests/browser_service.py` | 提问与追问、文本增量、工具结果及错误反馈。 |
| 部署与验收 | [Compose 部署与检查](../../README.md#compose-部署与检查)、[首版怎么验收](../../.scratch/agent-service-template-v1/design.md#首版怎么验收) | `compose.yaml` `.env.example` `backend/Dockerfile` `frontend/Dockerfile` `frontend/nginx.conf` | 服务启动、同源 API 转发、健康检查及部署验收。 |

领域用语见[术语表](../GLOSSARY.md)。新增模块时登记文档相对链接和代码范围，尚无文档时在文档列填“待建”。待首次确认 UI 原型后，在对应模块行补上 `docs/prototype/` 中的页面链接。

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
