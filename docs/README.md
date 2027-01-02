# Agent 服务模板文档索引

本仓库维护**已实现（As-Built）**的功能、开发指南、部署手册与架构决策。跨模板路线图与演进看板由平台主仓 `docs/` 维护。

## 1. 快速上手与功能清单

- [项目总览与本机启动](../README.md)：目录分工、快速启动、模型与存储配置、超时参数、MCP 接入、HTTP API 与 Compose 调试。
- [开发启停与常用命令](../README.md#启动开发服务)：Windows / Linux 依赖安装、前后台启停、状态与日志查看。另见 [Windows 操作示例](../backend/scripts/windows/README.md)。
- [已有功能清单](feature-catalog.md)：当前模板源码已提供的能力与使用边界速查。

## 2. 业务二开与领域术语

- [架构与业务 Agent 开发指南](business-agent.md)：[项目初始化与默认助手](business-agent.md#初始化并跑通默认助手)、[宿主前端接入](business-agent.md#开发业务前端)、[代码归属与升级保护](business-agent.md#代码归属与升级保护)、后端扩展与验证命令。
- [术语表](GLOSSARY.md)：会话、运行、正文预览、恢复游标、模板基线等统一领域用语。

## 3. 部署、发布与运维

- [模板与业务应用发布](releases/README.md)：模板发版、子树挂载与升级、三环境配置、源码部署包与单后端镜像交付。
- [首次部署准备](first-deployment.md)：正式认证接入、PostgreSQL 专库与运行身份、显式迁移及双员工隔离上线核验。
- [离线 Skill 打包与部署](package-skill.md)：使用目标后端镜像制作 Skill 离线包、生产挂载与整包回退。
- 版本记录：[v1.0.0（首版基线草案）](releases/notes/v1.0.0.md) · [发布说明模板](releases/template.md)。

## 4. 现行架构规格与协作

- [现行文档与 ADR 索引](current/README.md)：按模块检索现行规格、源码范围，以及有效与已取代的架构决策（ADR）。
- [Agent 服务与运行](current/agent-service.md)：配置加载、会话归属与撤权、分层提示词与上下文压缩、知识检索、系统集成底座、内置 `/mcp`、操作确认、审计与存储规则。
- [网页对话](current/web-chat.md)：独立页、悬浮窗、侧栏和内嵌面板的交互、换人清理、权限提示与离线原型。
- [模板协作说明](contributing.md) · [SDD 开发流程](sdd-workflow.md) · [仓库协作契约](../AGENTS.md)。
