# 01 应用登录解析与授权适配

Status: done

Blocked by: 无仓内前置。按[应用仓共用样例](../../../../app-project-templates/.scratch/foundation-agent/design.md#传输与共用样例)并行，平台已确认应用标识映射。

## 交付目标

交付[规格 A1](../spec.md#testing-decisions)和[设计中的访问映射](../design.md#访问映射)。正式请求与后台复核使用同一 Java 登录，权限不缓存。

## 分工与接口

身份负责人独占 `backend/app/business/access.py`、`backend/app/business/foundation_client.py`、`backend/tests/business/test_foundation_access.py`。仅为安全区分请求错误按需改 `backend/app/framework/api/{access,errors}.py` 及对应 `test_access.py`。resolve 只额外识别 400 invalid_request 和 403 origin_denied，框架重建公开错误，不透传下游正文和响应头。

向 05 提供策略工厂及服务配置校验，向 02 提供只接受内部操作白名单的异步 JSON 客户端，02 可先注入等价替身。按[最小输入](../design.md#给应用仓的最小输入)限制出站地址，禁重定向、共享用户头和 Cookie 持久化。应用服务凭据从部署环境取得，不能复用 MCP 密钥或转发浏览器提供的服务头。原请求判重后才提取凭据，不转发整个头集合。

## 验收

- [x] 浏览器 A 与独立 API B 同一成员不同引用。连续 GET、提交、订阅得到同一成员，A、B 的 `viewer_key` 不同。伪造用户头、正文和单独引用不能替换身份。
- [x] 混用或重复凭据 400，Cookie 提交、重试、停止、确认、删除缺少有效原 Origin 或 `X-App-Client: browser` 均为 403。合法 GET/SSE 不要求写请求的 Origin。纯 Bearer 不混网页标记。核对请求计数，无副作用。
- [x] 缺失或失效登录 401，准入拒绝 403，超时、异常响应或缺少必要引用 503。旧网页标记 409。测试应用通过而助手拒绝，以及助手通过而台账拒绝。未知目标不放行，服务故障不沿用旧许可。
- [x] 对照共用样例核对 resolve、decide 和[应用标识映射](../design.md#应用标识映射)。内部运行域与外部应用名不相等时合法配置可用，错绑或服务鉴别失败关闭访问。复核无用户令牌、权限快照或到期续期。日志、异常和公开数据不含敏感字段。

## 验证记录

2026-12-27，Windows 原生 PowerShell，当前 main 工作树。首跑因缺少 `app.business.access` 收集失败。配置自审追加越界端口及复用 MCP 鉴别值的拒绝测试，先观察到未拒绝，再修复并复验。

在 `backend/` 执行 `.\service.ps1 test -q -p no:cacheprovider tests/business/test_foundation_access.py tests/framework/test_access.py::AccessTests::test_auth_failures_are_classified_without_leaking_secrets --tb=short`，22 个用例、13 个子用例通过。仅有 Nacos 依赖的 Pydantic 弃用警告。

- 前两项由 `test_two_logins_and_wire_examples`、`test_invalid_credentials_and_web_writes_never_reach_routes` 覆盖。TestClient 使用实际 API 与模拟运行，带旧标记的提交、非法来源及混合凭据均未派发。
- 后两项由上述请求断言、`test_fail_closed`、`test_target_and_data_are_rechecked`、`test_configuration_is_explicit_and_fixed` 和既有错误脱敏节点覆盖。对照应用仓 [v1 JSON](../../../../app-project-templates/standards/agent-access-v1.json) 核对三组样例、四种目标和六种错误。独立测试只用仓内数据和内存 HTTP，不加载相邻仓代码或文件。
- 按本仓依赖边界与 A1 分别自审，运行域从受信请求状态绑定到本次登录，后续先比对目标再用部署配置的外部应用名。未接真实服务、数据库或模型。生产代理、派生组合和跨仓实测由平台另验。

### 2026-12-27 首请求 503 联调回归

- 平台报告首个 `GET /api/app` 未走完两次 decide。原实现每次交换都同步加载默认 CA，消耗共用的 5 秒预算。启用时改用 `httpx.create_ssl_context(trust_env=False)` 预加载一次，每次仍独立创建并关闭传输，超时、证书和主机名校验不变。服务凭据按 Java 规则拒绝逗号。
- [x] 在 `backend/` 先运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no tests/business/test_foundation_access.py -k "tls or configuration"`，两项失败，分别为未预加载和未拒绝含逗号的凭据。修复后运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no tests/business/test_foundation_access.py tests/business/test_foundation_composition.py`，26 项通过，仅有既有 Nacos 依赖弃用警告。
- [x] `test_tls_context_is_loaded_once_before_isolated_exchanges` 核对关闭开关或注入替身时零次加载，正式工厂在请求前加载一次。resolve、两次 decide 与台账请求使用同一个验证上下文，四个传输各自关闭，后续请求无 Cookie。仅模拟 HTTP 收发，未连接真实服务、数据库或模型。首次请求计时及 503 是否消失由平台另验。

## 交给 05

服务环境加载后调用 `app.business.foundation_client.build_client()`。开关缺省或 `AGENT_BRIDGE_ENABLED=false` 返回 `None`，保留原助手。启用时使用 `AGENT_AUTH_MODE=required`、显式 `AGENT_ID`、`AGENT_BRIDGE_BASE_URL`（固定源，非生产允许回环 HTTP）、`AGENT_BRIDGE_COOKIE_NAME=app_session_<应用>_<APP_ENV>` 及独立的 `AGENT_BRIDGE_TOKEN`。配置错误抛 `ValueError`，不得回退。把 `app.business.access.build_access(client)` 赋给 `BusinessApp.access`，同一个 client 交 02 调用 `await client.in_use(user_id=..., session_ref=..., run_id=..., invocation_id=...)`。每次交换单独关闭，无需另建资源池。测试可用 `build_client(env, transport=httpx.MockTransport(handler))`。

原始 Cookie 或 Bearer 仅进入 resolve。Java 按原方法与 Origin 精确校验网页来源，Agent 先拦缺失和重复头。decide 明确拒绝或原登录失效返回无许可，核验故障向框架报告异常。in_use 固定范围，只返回校验后的 id、name 列表，明确拒绝抛 `PermissionError`，服务或协议异常抛 `RuntimeError`。
