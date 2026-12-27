# 轻量应用芯境接入设计

以[共同设计](../../../app-project-templates/.scratch/foundation-xinjing/design.md)为跨仓接口依据。沿用[第四批单端口与数据库约定](../foundation-light/design.md)和[单账号迁移](../../backend/app/business/light/README.md)。运行和测试只依赖派生服务目录。

## 挂载与分工

- 保留 `AGENT_LIGHT_ENABLED=true`、`AGENT_AUTH_MODE=required`、显式 `AGENT_ID`、`AGENT_BRIDGE_ENABLED=false`、`AGENT_API_PREFIX=/api/agent`。[business/agent.py](../../backend/app/business/agent.py) 的 `_declaration` 在导入时声明 `light.schema`，不读公钥。[bootstrap.create_app](../../backend/app/bootstrap.py) 通过 `bind_application` 把 `light.build_router(settings)` 挂到 `/api`。保留 `LocalClient`、自定义工具与钩子。[RequestAccess](../../backend/app/framework/api/access.py) 只管 `/api/agent`，首跳不走受保护的 `BusinessApp.router`。
- 02 扩展 [light/settings.py](../../backend/app/business/light/settings.py)。`load_settings(environ)` 返回的 `Settings.xinjing` 未接为 `None`，接入为只读配置，字段为 `entry_enabled, public_key, kid, audience, resource_code, first_visit, base_role_key, local_member_ids`。公钥为从只读 PEM 解析的 RSA 公钥对象，关闭首跳时可为空。最后一项是正整数集合。
- 01 保留原五个接口，另从 `app.business.light` 导出 `build_xinjing_router(settings)` 和异步 `verify_xinjing_admin(begin, settings)`。前者只构造三项无前缀操作，供原 `build_router` 在接入时包含，也供 02 单独导出，不在构造时读文件或连库。02 在 `bind_application` 返回的启动回调内先执行原 `verify_admin(begin)`，接入时再调用后者。独立迁移和离线导出不执行首管核验。

## 先验签再换人

[直接依赖](../../backend/pyproject.toml)已有 PyJWT。[当前锁](../../backend/uv.lock)中 PyJWT 2.15.1 经 MCP 的 `pyjwt[crypto]` 使用 cryptography 51.0.1。本机锁环境已确认 `RS256` 可加载。使用现有库和部署绑定的只读 RSA 公钥，不共享 MCP 凭据，不下载密钥。

1. 仅精确 `GET /api/xinjing/entry`（`xinjingEntry`）用独立导航处理，不经普通登录或自动参数 422。拒绝 Authorization、重复应用 Cookie、明确预取或子资源。只允许此 GET 在无需网页标记和 Origin 的情况下办理芯境换人。仅接一个非空 `xj_token`，上限 8192 字符，忽略明文 `user/dept`。固定 `alg=RS256`、`typ=xj-app+jwt`、配置的 `kid`。本地验签并要求 `iss=xinjing`、非空 `sub/jti`、整数秒 `iat ≤ now < exp`，`aud` 和 `resource_code` 各自精确匹配当前应用环境。应用模板对芯境 `sub` 采用 1024 个 UTF-8 字节的存储上限，拒绝空值、NUL 和首尾空白。首跳、预关联及首管初始化保留原值，不截断或修剪。核对已有待授权记录时使用 `expected_sub` 精确比较，不符返回 409。该上限适用于模板，目的是让 PostgreSQL 和 Oracle 都能保存并索引主体。芯境实际发放的主体范围须在接入时核对。
2. 先按已验 `iss + sub` 找成员。已关联者仅复核该成员，停用或失去准入即拒绝，撤空角色不补权。仅未关联者走策略。默认 `pending` 幂等登记，`prelinked` 拒绝且不登记，`base_role` 只给新主体一次性授予已核实的普通角色，缺失、失效、管理或通配权限均拒绝。
3. [service.py](../../backend/app/business/light/service.py) 现有 `_candidate` 和 `_issue` 依赖本地验密。分离各自准入和共同签发。获准前的失败不动旧 Cookie 和登录。获准后独立提交请求实际携带的旧次网页登录撤销和审计，撤销失败不得签发。新事务锁定重查原关联、成员启用与版本，复用独立登录引用、固定期限、成功审计和 HttpOnly Cookie。签发失败不复活旧次。助手仍按成员 ID 和原登录复核，票据、主体不进模型。
4. 用 Cookie Path 去掉末尾 `api` 得到 `<base>`。固定 303 至 `<base>app#xj-entered`，仅成功写 Cookie。其余跳至 `<base>login` 加 `#xj-pending`、`#xj-denied`、`#xj-disabled` 或 `#xj-error`，关闭入口、票据或核验异常走 error。无查询、任意回跳或结果 Cookie。所有跳转与落地页均 `no-store`、`no-referrer`。

## 成员与关联

[业务迁移](../../backend/app/business/light/db/) 在 `light_0001` 后追加单头同步修订。每应用每环境独立库，`light_app.xinjing_identity` 存 `id, issuer, subject, first_seen_at, member_id?`，唯一约束分别覆盖 `(issuer, subject)` 和非空成员外键。空外键代表待授权。独立建新表，勿污染冻结的 v1 元数据。统一轻量迁移链，不按开关分叉，未接时不登记或查询身份。声明表读、插入、更新及 id 序列权限。

复用 [api.py](../../backend/app/business/light/api.py) 的单渠道、来源、错误体和 [management.py](../../backend/app/business/light/management.py) 的事务内复核。两个操作均在 `/api/admin/xinjing/identities`。

| 操作 | 规则 |
| --- | --- |
| GET `xinjingIdentities` | `system:user:list`。默认按 `pageNum/pageSize` 返回待授权 `{id,subject_hint,first_seen_at}`，UTC ISO 8601。传重复键 `member_ids` 时最多 100 个不重复正整数，仅补可见成员的 `{member_id,source,subject_hint?}`。两种均用 `rows,total`。来源 `local/xinjing/both` 不授予密码登录权。 |
| POST `linkXinjingIdentity` | 读正文前至少具有 add 或 edit，解析后及事务内核准具体动作。身份仅选 `pending_id + expected_sub` 或预关联 `sub`。目标仅选 `display_name + role_ids`（`system:user:add`，至少一个普通角色）或 `member_id`（`system:user:edit`，启用、可管理、未关联的普通本地成员，排除本人和管理身份）。成功返回 200 `data=Member`。 |

管理 POST 沿用单一 Bearer 或 Cookie 加 `X-App-Client: browser` 和精确 Origin。混填、多余字段、密码或外部管理标记返回 400。锁定并精确比较登记主体与手工核实的 `expected_sub`。错配、抢占和重复确认均 409。成员、角色、关联和成功审计同事务，冲突全回滚。仅后台保存完整主体，摘要不用于匹配。拒绝独立记录请求号、时间、应用、动作、操作者、内部目标编号和结果。

纯芯境账号唯一且以 `xj-` 开头，最长 30 字符。非空密码列用不可验密标记，登录与改密均先拒绝。接入后新本地账号禁用此前缀，已有身份按关联与口令状态识别。关联保留编号、口令、权限、数据与本人对话。首管由 DBA 受控预关联指定首管或显式开放指定本地首管，普通管理接口不提供此特权。

## 配置与交接

02 在[配置加载](../../backend/app/framework/config/environment.py)登记扁平键并对齐样例。未选保留 `AUTH_LOGIN_MODE=local`，无需芯境配置。选装清单固定 `xinjing`，显式设置 `XJ_ENTRY_ENABLED`、`XJ_FIRST_VISIT`，基础角色模式另需 `XJ_BASE_ROLE_KEY`。入口启用要求 `XJ_PUBLIC_KEY_FILE`、`XJ_KID`、`XJ_AUDIENCE`、`XJ_RESOURCE_CODE`。缺配拒启，只报键名。入口主动关闭仍执行本地限制。接入后 local 环境保留本地口令，test、production 仅 `XJ_LOCAL_MEMBER_IDS` 指定且有本地口令的成员可网页登录、Bearer 登录和改密，默认空。部署缺模式或无首管通道不能报就绪。

[导出脚本](../../backend/scripts/export_application.py) 默认保持 12 路径 14 操作，`--scope xinjing` 单独输出 2 路径 3 操作。与 [React 管理快照](../../../app-project-templates/react-frontend-template/openapi/xinjing.json) 比对两项管理接口，首跳仅用于导航。入口 303 单独处理，不能套用普通 200 或 Bearer 安全声明。代理、隔离结果和成员弹窗按 [React 工单](../../../app-project-templates/.scratch/foundation-xinjing/issues/03-react.md)交接。
