---
status: accepted
---

# Agent 后端采用单服务双轨交付、三环境规范与可配置路由/鉴权协议

[ADR 0014](0014-frontend-backend-images.md) 要求每个[业务 Agent 应用版本](../GLOSSARY.md)成对交付前端 Nginx 镜像与后端镜像，但当产品改由业务[宿主前端](../GLOSSARY.md)统一承载页面后，Agent 后端不再拥有独立的产品前端容器。同时，业务项目既可能需要对接 `app-deploy-platform` 的原生源码包交付与 `app-service-platform` / `mcp-service-template` 的三环境启停规范，又需要容器镜像交付与离线 Skill 打包能力；且宿主前端（Java/Python 业务模板）广泛使用内存或 `sessionStorage` 令牌鉴权，与原先固定 `/api` 路径和仅靠同源 Cookie 的原生 `EventSource` SSE 存在冲突。

本决策取代 [ADR 0014](0014-frontend-backend-images.md) 中同版本成对交付前后端镜像的约定，补充 [ADR 0009](0009-agent-storage-selection.md) 与 [ADR 0019](0019-user-owned-sessions.md) 的运行边界。

## 单服务双轨交付

Agent 后端按独立服务版本构建与交付，同一套源码目录同时支持两种互不耦合的交付形态：

1. **标准源码部署包**：通过对齐 `mcp-service-template` / `app-service-platform` 的构建入口产出包含校验清单的归档包（排除测试、虚拟环境、运行态与私有环境文件），供原生部署或外部部署平台使用。
2. **单服务容器镜像**：保留单后端镜像构建与单服务镜像发布脚本，仅产出 Agent 后端角色镜像并支持单仓子目录标签与子树打包，不再校验或打包配套前端镜像，继续支持离线 Skill 打包依赖的本地后端镜像。产品级多服务编排与统一网关路由上移至业务项目部署层，后端内仅保留单服务调试参考编排。

## 三环境配置与双端生命周期脚本

后端保留三个运行环境和 Linux、Windows 双端脚本。各环境由部署方维护独立配置，避免将现场凭据写入版本库或交付物。

- 后端只提交带中文注释的 `.env.example`，供本机开发复制。示例不含真实凭据或 `APP_ENV` 赋值，不参与运行时加载。私有文件 `.env.local`、`.env.test`、`.env.production` 均由 Git 忽略，不进入源码部署包或镜像。
- 进程变量 `APP_ENV` 选择 `local`（默认）、`test` 或 `production`。只加载所选环境的一个文件。同名进程变量优先，文件可省略，缺省值由代码提供。参考 Compose 通过可选的 `env_file` 读取 `.env.${APP_ENV:-local}`。
- 仅 `local` 允许使用示例中的固定开发身份。`test` 与 `production` 仅允许 `AGENT_AUTH_MODE=required`（代码默认值），须接入正式认证。原生服务默认监听 `127.0.0.1:15002`，容器内统一监听 `0.0.0.0:8000`。启动入口继续使用单 worker 优雅关闭服务。
- 提供 Linux 与 Windows 同名的安装、验证、构建、启动、停止、重启与清理入口，采用带进程身份核验的后台启停管理，启动命令仅面向 `local` 与 `test`（生产交由外部部署托管），移除旧版混合前后端的开发启动脚本。

## 路由前缀解耦与跨鉴权 SSE

- **可配置 API 前缀**：后端支持通过环境配置指定 API 路由前缀（默认 `/api`，需要直连或透传隔离时可设为 `/api/agent`），全部接口路由与请求访问控制中间件统一遵循该前缀。移除后端直接托管静态前端的站点挂载能力；保留可选的业务扩展路由挂载点供纯助手应用或 Agent 侧辅助接口使用。
- **统一传输与 `fetch` 流式 SSE**：[前端对话模块](../GLOSSARY.md)的协议核心支持注入接口基地址、动态鉴权请求头提供函数与凭据模式，并将实时事件订阅由原生 `EventSource` 升级为基于 `fetch` 流式读取的 SSE 实现（保留断线退避重连与恢复游标语义），使 REST 请求与 SSE 订阅同样兼容同源 Cookie 与 Bearer Token 鉴权，并在 SSE 连接上传递视图身份标记。

## 成本与取舍

双轨交付意味着维护一套源码打包脚本与一套单镜像构建/发布流程，但两者共用同一份后端代码和锁文件，能够无缝覆盖团队现有的原生平台部署和容器化部署两类现场。将 SSE 改为 `fetch` 流式读取增加了前端帧解析与重连维护代码，却彻底消除了 `app-service-platform` 令牌鉴权体系无法接入实时流式回答的硬阻塞。

规格见[模块化分轨交付规格](../../.scratch/modular-delivery-structure/spec.md)。
