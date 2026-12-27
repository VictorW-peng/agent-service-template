# 轻量应用最小设计

## 复用边界

[PY1](../../../app-project-templates/.scratch/foundation-python/design.md)已完成离线实施。[请求与响应模型](../../../app-project-templates/python-backend-template/src/app/system/schemas.py)只有 Pydantic 和标准库依赖，可在实施时移入业务包并保留来源。[认证](../../../app-project-templates/python-backend-template/src/app/system/service.py)和[管理](../../../app-project-templates/python-backend-template/src/app/system/management.py)依赖应用配置、异常和[同步 Session、外置 SQL](../../../app-project-templates/python-backend-template/src/app/system/repository.py)，授权目录目前仅支持台账。直接挂载会引入第二套启动、事务和数据库约定。

按[首批请求与管理表](../../../app-project-templates/.scratch/foundation-local/design.md)、[认证 v1](../../../app-project-templates/standards/auth-contract.md)及 [PY1 验收](../../../app-project-templates/.scratch/foundation-python/issues/01-python.md)复用行为与测试数据。用[本仓已锁依赖](../../backend/pyproject.toml)的 FastAPI、Pydantic、异步 SQLAlchemy、asyncpg、Alembic 和标准库。运行、测试及打包只读派生的 `backend/` 子树，业务单仓默认挂到 `agent/`。不复制整个 Python 服务，不启动第二个进程或连接池。

## 一个端口两组路由

[RequestAccess](../../backend/app/framework/api/access.py)只检查 Agent 前缀。[BusinessApp.router](../../backend/app/framework/api/app.py)固定挂到此前缀下的 `/business`，先检查应用准入。采用 [ADR 0022](../../docs/adr/0022-single-service-delivery-and-runtime-contract.md) 已支持的嵌套前缀。轻量组合由 [bootstrap.create_app](../../backend/app/bootstrap.py) 在同一 FastAPI 实例额外挂入业务包提供的固定应用路由，启动时核对实际前缀。无须修改公共鉴权中间件。

| 服务收到的路径 | 处理 |
| --- | --- |
| `POST /api/auth/login` | 唯一无需旧登录的应用操作。仅账号密码，先查渠道、来源和输入。 |
| `POST /api/auth/logout` | 必须提供单一凭据并通过渠道和来源检查。仅撤本次，已失效也返回 204，缺凭据 401。 |
| `GET /api/auth/me`、`PUT /api/auth/password`、九项 `/api/admin/*`、`GET /api/business/example` | 专用应用路由在读正文前核验凭据，事务内复核当前登录及所需动作权限。沿用 PY1 的两种错误体、参数 400、存储异常 500、请求号和 no-store。 |
| `/api/agent/*` | 现有助手协议，健康检查为 `/api/agent/health`。保留受保护的 `/api/agent/business/*` 扩展位，不重复挂应用路由。聊天准入、viewer、422 和无法复核 503 不变。 |

应用路由只收上述 14 项，默认拒绝未声明动作，禁止给 `/auth/*` 或 `/business/*` 整段匿名放行。导出时从真实应用路由取 OpenAPI，`servers[0].url=/api`，路径去掉该前缀，不含聊天和探活。复核[宿主快照](../../../app-project-templates/react-frontend-template/openapi/openapi.json)的操作名、引用模型、分页、头、错误及 204。

## 数据与登录

- 按 [ADR 0004](../../docs/adr/0004-business-code-ownership.md)、[ADR 0009](../../docs/adr/0009-agent-storage-selection.md) 和[首次部署](../../docs/first-deployment.md)使用每应用每环境独立 PostgreSQL 库。DBA 预建 `light_app` 并授权，走已有 `POSTGRESQL_DATABASE_URL`、迁移锁和 [BusinessSchema](../../backend/app/framework/db/declarations.py)。独立单头和逐表、序列授权检查。仅在此域建 `member`、`role`、`member_role`、`role_permission`、`login_session`、`application_audit`，不占 PY1 的 `app.sys_*`、`agent_app` 或 `agentscope`。业务域后续修订沿用同一头。声明业务表后各环境都要求 PG。
- 迁移只建结构与固定角色权限。部署方先运行 `python -m app.migrate`，DBA 按随包说明在受控事务注入指定首管账号、显示名、PY1 格式的 scrypt 散列并绑定 admin，校正序列。首管与 admin 各为 id 1。缺失、占位、冲突或重复初始化不得开放访问或覆盖账号。服务启动核验，迁移及离线导出不要求已有首管。
- 沿用 PY1 的密码限制、错密锁定与换号顺序。每次签发独立随机凭据，仅存摘要，另生成唯一非凭据引用。记录应用、环境、渠道、成员、签发版本、固定截止与撤销。每次按原登录查启用状态、版本、未撤销、当前权限且 `now < expires_at`。默认 72 小时，访问、订阅和 me 均不续期。停用时原子增加成员版本，再启用不复活。授权变更不改版本。
- 仅首管有 `*:*:*`。两种只读管理角色及七个动作码沿用首批。普通角色只可授 `business:example:query`、`business:agent:use`。变更与成功审计同事务，失败和拒绝独立脱敏记录。记录请求号、时间、应用、操作者、目标、实际增减与结果。工具沿用框架审计和运行号、调用号，不留凭据、引用、正文、完整 URL 或台账原文。

## 进程内对接

在 `app/business/light/` 实现本地适配器。由组合入口为每个 ASGI 实例注入本实例的短事务工厂，沿用 bootstrap 设置的 `engine.begin`，路由使用 `business_transaction(request)`。在服务生命周期内使用，不能把 Request、用户凭据、连接或权限快照留给后台。业务包仅通过 [app.extensions](../../backend/app/extensions.py) 使用框架能力。

复用 [01](../foundation-agent/issues/01-access.md) 的 `build_access(client)` 和[客户端签名](../../backend/app/business/foundation_client.py)，本地实现 `cookie_name/resolve/decide/in_use`。仅 resolve 接触用户凭据，按实际方法校验网页来源，返回十进制成员 ID 及原登录引用。沿用 400 `invalid_request` 和 403 `origin_denied` 异常。失效或明确拒绝抛 `PermissionError`，核验故障抛脱敏的 `RuntimeError`。

按 [v1 向量](../../../app-project-templates/standards/agent-access-v1.json)验判定语义，无 HTTP 自调用、服务令牌或内部路由。先核内部运行域，再按固定应用、环境、成员和原引用复核。助手需助手权，工具与 reuse 还需台账权，限原范围、来源、发起方和对应运行。

[02](../foundation-agent/issues/02-ledger.md) 的无参只读工具与网页台账共用一份结构化工装记录。查询再核两权，只返回在用项 id 和 name。复用 [03](../foundation-agent/issues/03-runtime.md) 及 [ADR 0019](../../docs/adr/0019-user-owned-sessions.md) 的派发、交付、历史与原登录复核。沿用 [04](../foundation-agent/issues/04-chat.md) 的同源请求、身份重置与补读。与 [05](../foundation-agent/issues/05-composition.md) 的外部适配互斥。

## 平台装配约定

2026-12-27 按[代理与登录归属](../../../docs/platform/contracts/application-composition.md#应用与助手的转发路径)确认。

1. **服务选择与配置**　初始化器记录 `wiring.application` 的 `session_owner=agent`、`api_target=agent`、`entry=business|chat`，独立记录聊天入口集合。下发 `AGENT_LIGHT_ENABLED=true`、显式 `AGENT_ID`、`AGENT_AUTH_MODE=required`、`AGENT_BRIDGE_ENABLED=false`。沿用 PY1 的 `AUTH__WEB_ORIGINS`、`AUTH__COOKIE_PATH`、`AUTH__COOKIE_PERSISTENT`、`AUTH__EXPIRE_MINUTES`，Cookie 名用 `app_session_<AGENT_ID>_<APP_ENV>`。原模板示例保持关闭。纯对话优先只换首屏，保留应用契约。
2. **同端口路径**　轻量组合固定 `AGENT_API_PREFIX=/api/agent`，开发与部署代理只去站点前缀。先精确分段匹配 `<base>api/agent/`，再匹配应用契约路径，均到同一 Agent，不沿用[第二批](../../../project-initializer/.scratch/foundation-agent/design.md)去掉 agent 段的规则。同步调整健康探测。拒绝跨组别名、内部接口、MCP 和服务认证头透传。仅此组合改变转发规则。
