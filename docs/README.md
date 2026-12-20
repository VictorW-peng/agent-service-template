# Agent 服务模板文档索引

本仓库维护**已实现（As-Built）**的功能、开发指南、部署与架构决策。跨模板路线图与 MVP 开发进度看板统一由平台仓 `docs/planning/` 维护。

## 1. 快速上手与已有功能

- [项目总览与本机启动](../README.md)：环境准备、SQLite / PostgreSQL 选库、超时参数、MCP 配置、HTTP API 与 Compose 部署。
- [已有功能清单](feature-catalog.md)：当前源码已提供的能力与使用边界。

## 2. 业务开发与术语

- [架构与业务 Agent 开发指南](business-agent.md)：目录职责、五个受保护 `business/` 目录、前后端扩展入口与验证命令。
- [术语表](GLOSSARY.md)：会话、运行、正文预览、恢复游标、模板基线等统一领域用语。

## 3. 部署、发布与升级

- [模板与业务应用发布](releases/README.md)：交付与升级全流程导航、模板发版、业务派生与基线升级、镜像打包。
- [首次部署准备](first-deployment.md)覆盖正式登录、旧共享历史隔离、PostgreSQL 单账号建库及权限核对。
- [存量应用升级](releases/existing-app.md)：旧版应用迁移至目录拆分版与独立业务 schema 的操作步骤。
- 发布说明：[v0.1.0](releases/notes/v0.1.0.md) · [发布说明模板](releases/template.md)。

## 4. 现行规格、架构决策与协作

- [现行文档与 ADR 索引](current/README.md)按模块列出已接受的需求、代码范围和架构决策的取代关系。
- [Agent 服务与运行](current/agent-service.md)说明会话归属、工具授权、撤权后的历史与追问、选库规则、SSE 恢复和超时。
- [网页对话](current/web-chat.md)说明完整页、侧栏和内嵌面板的交互、换人清理、权限提示与原型演示。
- [协作说明](contributing.md) · [SDD 开发流程](sdd-workflow.md) · [仓库协作契约](../AGENTS.md)。
