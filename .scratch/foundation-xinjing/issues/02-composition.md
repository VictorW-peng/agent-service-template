# 02 · 轻量装配、预检、导出与代理交接

Status: ready-for-agent

Blocked by: [01](01-light.md) 的真实路由与首管核验只影响合验。可先按[挂载接口](../design.md#挂载与分工)用替身开发。

## 交付与顺序

装配负责人独占 `backend/` 下的 `app/business/light/settings.py`、`app/business/agent.py`、`app/framework/config/environment.py`、`.env.example`、`scripts/export_application.py`、`tests/business/test_xinjing_composition.py`、`tests/framework/fast/test_environment.py` 和本单。仅在挂载、首跳保护确有需要时改 `app/bootstrap.py`、`app/serve.py`。不改宿主、初始化器、第四批记录或 01 路由。

1. 按[配置与交接](../design.md#配置与交接)扩展 `Settings.xinjing`。在 `CONFIG_KEYS` 和样例加入九个扁平键，保留自定义业务可省略整组、默认关闭和进程优先。区分未选、已选且入口关闭、已选但缺配。预检及实际启动验证只读 RSA 公钥和配置，模块导入、迁移和导出不依赖部署密钥。
2. 通过原 `bind_application` 组合启动核验，按实例传入事务工厂。首管无可用通道不报就绪。离线预检不查库，数据条件由启动阶段验证。保持普通项目只导出 `application`、自定义工具与绑定、关闭示例、外部桥接和原聊天路径行为。
3. 给导出脚本增加 `--scope xinjing`。从 01 的真实路由生成，隔离导出配置，不启用线上客户端、不读私有文件。保持默认基础导出。按[平台转发规则](../../../../docs/platform/contracts/application-composition.md#应用与助手的转发路径)向初始化器与 React 交接以下边界。

## 验收

- [x] **X5–X6**　以临时密钥、模拟配置和 `python -m app.serve --check` 验证预检，缺项、错误键值、公钥不可用或类型错误只报配置键，不输出原值。关闭入口仍限制本地登录，未接三环境不读公钥、不新增路由。普通与独立应用组合不接管首跳。
- [x] **导出**　以服务根目录运行 `python scripts/export_application.py --output <基础文件>` 和 `python scripts/export_application.py --scope xinjing --output <选配文件>`。未配、半配及空 ID 环境重复导出一致。基础 12/14 保持四项认证，选配 2/3 含 `xinjingEntry` 的单个 1–8192 字符参数、303 与 Location、成功 Set-Cookie。核对两项管理操作的模型、分页、重复键、渠道、错误体和 409。无聊天、内部路径或自动 422。
- [x] **X1–X4**　用实际 `create_app`、01 路由、内存事务和确定性模型完成登记、开通、再次进入、`me`、台账、本人对话及撤权。换人后原登录、旧 viewer、在途交付和确认不能沿用。助手、工具和日志无首跳参数。
- [ ] **代理交接**　根路径及 `/tools/` 仅去站点前缀，精确 GET 首跳和管理请求送同一 Agent，保留 `/api/agent/*` 和探活。用内存请求验证 8192 加常规头和 Cookie 可达，8193 拒绝。保留 [AgentServer](../../../backend/app/serve.py) 关闭访问日志，防尾斜杠自动重定向携带查询串。代理去来源及服务头，异常只到固定错误片段，不回退 SPA。核对请求行缓冲，必要时至少 16 KiB。逐层排查日志、异常、指标和跟踪，无原始查询、完整 URL、主体或凭据。
- [ ] **平台联验**　[React](../../../../app-project-templates/.scratch/foundation-xinjing/issues/03-react.md) 只接收 `auth.loginMode` 与 `auth.localLoginEnabled` 展示配置，不接收名单、公钥路径或票据。失败标签刷新、聚焦、历史和跨标签通知不调 `me`，不跳裸登录、不广播退出，仅显式开放的本地表单成功后解隔离。成功落地清标记再复核。成员页完整主体只供人工输入，不持久化或回显已存原值。实际代理及跨站新标签另验。

## 验证记录

- [x] 红测先复现模板缺九键、`Settings.xinjing` 缺失和未查首管通道便启动，旧 CLI 拒绝 `--scope xinjing`。现由 `load_settings` 校验模式、策略、名单与只读 RSA PEM，预检只报键名。绑定后用同一实例的事务工厂先核首管、再核可登录通道。未选或显式关首跳不读公钥，后者继续执行本地名单。
- [x] 在 `backend/` 以 `.\service.ps1 test -q -p no:cacheprovider` 运行 `tests/business/test_xinjing_composition.py`。该模块 13 项通过，连同下列关联节点分轮去重共 44 项通过，只有既有 Nacos 依赖的 Pydantic 弃用告警。临时 RSA 签名、隔离 SQLite 替身和确定性模型走实际 01 路由。覆盖缺失及管理基础角色返回 `#xj-denied`、错配 409 无新增成员且仅审计内部目标、本人台账与对话、旧次 401、旧 viewer 409、撤助手权后台账仍可读。服务日志、工具审计与模型请求无票据、主体和登录凭据，测试浏览器自身日志排除在服务外。
- [x] `test_export_scopes` 以两条实际 CLI 在临时目录导出并比对空 ID、半配和未选结果。默认 12 路径 14 操作，芯境 2 路径 3 操作。分页保留 `anyOf` 接受空 rows，身份和目标分别互斥。核对时 React 的 `openapi/xinjing.json` 仍为 `oneOf` 且未逐字段排除混填，需应用侧同步快照。
- [x] 复跑环境样例与缺项、仅 application 两种组合、开关/工具/自定义钩子、预检、基础契约、原登录对话、导入边界。沿用 `tests/framework/test_foundation_runtime.py` 的 `test_confirmation_belongs_to_initiating_login[relogin]` 与 `test_revoke_during_query[source]` 分别复核原登录确认和在途撤权。
- [x] Agent 侧交接。根路径和 `/tools/` 均按剥掉站点前缀后的请求验证，精确 GET 携带常规头和 Cookie，8192 字符有效票据待授权，8193 进入固定错误页。仅在接入的轻量实例关闭自动斜杠重定向，单斜杠与多斜杠均不回送查询串。现有 AgentServer 关闭访问日志，本机锁环境 h11 默认缓冲 16 KiB，未改监听配置。
- [ ] 平台另验实际代理和浏览器。轻量组合仅去站点前缀，`/api/xinjing/entry`、`/api/admin/xinjing/identities`、`/api/agent/*` 与 `/api/agent/health` 同端口。代理需剥离来源及内部服务头、阻止 SPA 回退，检查网关请求行及日志、指标和跟踪。未测跨标签隔离、真实 PostgreSQL、芯境或模型。
