# Agent 后端采用单服务双轨交付、三环境规范与可配置路由/鉴权协议

> **状态　部分修订**　[0032](0032-project-environment.md) 更新环境与选库，生产支持源码和 Compose，轻量应用另挂 `/api`。见[发布指南](../releases/README.md)。

[ADR 0014](0014-frontend-backend-images.md) 要求每个[业务 Agent 应用版本](../GLOSSARY.md)成对交付前端 Nginx 镜像与后端镜像，但当产品改由业务[宿主前端](../GLOSSARY.md)统一承载页面后，Agent 后端不再拥有独立的产品前端容器。同时，业务项目既可能需要对接 `app-deploy-platform` 的原生源码包交付与 `app-service-platform` / `mcp-service-template` 的三环境启停规范，又需要容器镜像交付与离线 Skill 打包能力；且宿主前端（Java/Python 业务模板）广泛使用内存或 `sessionStorage` 令牌鉴权，与原先固定 `/api` 路径和仅靠同源 Cookie 的原生 `EventSource` SSE 存在冲突。

本决策取代 [ADR 0014](0014-frontend-backend-images.md) 中同版本成对交付前后端镜像的约定，补充 [ADR 0009](0009-agent-storage-selection.md) 与 [ADR 0019](0019-user-owned-sessions.md) 的运行边界。

## 单服务双轨交付

Agent 后端按独立服务版本构建与交付，同一套源码目录同时支持两种互不耦合的交付形态：

1. **标准源码部署包**　归档包含 `release.json` 发布元数据和 `service.sh`，排除测试、虚拟环境、运行记录和私有配置，供原生部署或外部平台使用。
2. **单服务容器镜像**　仅构建后端镜像，附生产 Compose 目录和 `deploy.sh`。前端与统一网关由业务宿主管理。后端镜像还可用于制作离线 Skill 包。

## 三环境配置与双端生命周期脚本

后端保留三个运行环境和 Linux、Windows 双端脚本。各环境由部署方维护独立配置，避免将现场凭据写入版本库或交付物。

- 后端只提交带中文注释的 `.env.example`，供本机开发复制。示例不含真实凭据或 `APP_ENV` 赋值，不参与运行时加载。私有文件 `.env.local`、`.env.test`、`.env.production` 均由 Git 忽略，不进入源码部署包或镜像。
- 参数或进程 `APP_ENV` 选择环境，进程变量优先于私有文件和 `startup.json` 默认值。`local`、`test` 默认各读本环境文件，生产仅显式指定 `APP_ENV_FILE` 才读文件。调试编排只读挂载 `.env.local`。生产 `deploy.sh` 按需叠加 `compose.file.yaml`、`compose.certificates.yaml`，迁移和首管任务分别叠加 `compose.prepare.yaml` 与 `compose.admin.yaml`。
- 仅 `local` 允许使用示例中的固定开发身份。`test` 与 `production` 仅允许 `AGENT_AUTH_MODE=required`（代码默认值），须接入正式认证。原生服务默认监听 `127.0.0.1:15002`，容器内统一监听 `0.0.0.0:8000`。启动入口继续使用单 worker 优雅关闭服务。
- Windows 与 Linux 脚本均支持本机和测试环境的安装、预检、启停与进程身份核验。Linux `service.sh` 另支持 `production` 安装、前台运行、后台管理及 systemd 托管。

## 路由前缀解耦与跨鉴权 SSE

- **路由**　自定义模式按 `AGENT_API_PREFIX` 挂载助手、健康检查、SSE 和业务扩展路由。桥接固定 `/api`，代理将 `/api/agent/` 重写为 `/api/`。轻量固定 `/api/agent`，另在 `/api` 挂载认证、管理和轻量业务路由，保留匿名 `POST /api/auth/login`。浏览器代理不开放独立的 `/mcp`。
- **统一传输与 `fetch` 流式 SSE**：[前端对话模块](../GLOSSARY.md)的协议核心支持注入接口基地址、动态鉴权请求头提供函数与凭据模式，并将实时事件订阅由原生 `EventSource` 升级为基于 `fetch` 流式读取的 SSE 实现（保留断线退避重连与恢复游标语义），使 REST 请求与 SSE 订阅同样兼容同源 Cookie 与 Bearer Token 鉴权，并在 SSE 连接上传递视图身份标记。

## 成本与取舍

双轨交付意味着维护一套源码打包脚本与一套单镜像构建/发布流程，但两者共用同一份后端代码和锁文件，能够无缝覆盖团队现有的原生平台部署和容器化部署两类现场。将 SSE 改为 `fetch` 流式读取增加了前端帧解析与重连维护代码，却彻底消除了 `app-service-platform` 令牌鉴权体系无法接入实时流式回答的硬阻塞。
