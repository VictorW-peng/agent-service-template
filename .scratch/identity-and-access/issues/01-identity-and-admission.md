# 01: 身份接入与两项准入

Status: done

Blocked by: None (can start immediately)

## 交付目标

员工沿用已有登录使用助手，业务系统可以代表同一员工调用 API。应用负责人可以单独授予业务页面访问权，也可以让应用准入和 Agent 准入共用判断逻辑。本机开发者仍可只配置模型试用默认助手。

## 分工与接口

01 实施者先集中请求身份解析与错误映射，再接入各受保护入口。通过 `BusinessApp.access` 提供 `resolve` 和 `decide` 两个异步函数。业务方可使用本地规则或已有系统。模板不引入新的登录页面、账号库或独立权限服务。

向 02 交付请求级访问对象、只读用户身份、统一目标与许可契约、准入错误分类和测试适配器。应用服务主体、当前用户与工具调用发起方分开表达。正式模式的双用户验收仅在测试中装配同一后端和同一存储。后续工单完成隔离和授权前，不将中间版本用于多人服务。

**规格依据**　[故事 1–6、32、33、35、36](../spec.md#user-stories) · [决策 1](../spec.md#1-从已认证请求取得用户身份) · [决策 2](../spec.md#2-按应用和用户限定会话运行及事件) · [决策 7](../spec.md#7-开发模式升级与测试隔离) · [验收清单](../spec.md#验收清单)

**设计依据**　[1.2 模块归属与依赖](../design.md#12-模块归属与依赖) · [2 身份解析和权限接口](../design.md#2-身份解析和权限接口) · [3.1 路由准入](../design.md#31-路由准入) · [8.4 日志与错误](../design.md#84-日志与错误边界) · [9.1 测试接缝](../design.md#91-测试接缝)

## 验收

本单汇总规格 A03、A04、F01、F06 及设计 I01 的验证记录。跨工单检查按下列范围留证。

- [x] **A01、A02 · 身份入口**　同一员工的网页登录和可验证的用户委托解析到同一稳定标识。无凭据、失效凭据或仅有应用凭据时返回 401。正文、对象和未验证的请求头不能替换身份。失败时未受理运行、未调用模型或取数。
- [x] **A03 · 两项准入**　分别验证应用拒绝、仅应用允许、两者允许及共用规则。业务路由要求应用准入。助手入口和历史还要求 Agent 准入。明确拒绝返回 403，仅助手被拒不影响已获准的业务功能。
- [x] **A04 · 撤销准入**　本人已有历史后分别撤销两项资格。通过旧链接、列表、详情、订阅重连、继续和操作请求复测，均不能再取得助手内容或触发执行。已建立的流由 03 验证。
- [x] **E04、F05 · 入口故障**　解析或判断超时、异常时返回安全的 503 提示，和明确拒绝可区分。请求体校验、日志和公开错误均不回显凭据、原始输入或异常原文。
- [x] **F01 · 启动与接入说明**　本机示例显式使用固定开发身份。未指定模式时要求正式认证，策略缺失、声明无效或模式不合法时拒绝启动。正式认证失败不切回开发身份。验证身份与存储选择独立，记录正式配置及接入步骤。
- [x] **F06 · 测试隔离**　核对默认助手启动、派生项目初始化和交付包范围。测试账号、设备数据、模拟认证与权限规则只存在于测试中。不得在通用代码或部署配置中注册示例或测试入口。
- [x] **I01 · 依赖与装配**　从业务公开入口装配策略，验证函数签名和返回契约。导入规则检查通过，运行层只依赖标准库及同层模块，框架无新增业务或测试依赖。

## 验证记录

在 Windows、Python 3.13 和 SQLite 上离线验证。工作树的 `UV_PROJECT_ENVIRONMENT` 指向主树 `backend/.venv`，在 `backend/` 执行，设置 `PYTHONDONTWRITEBYTECODE=1`。模型端点由测试替代，沿用真实 AgentScope 和模板运行流程。

- `4c9147e`，95 项通过，97 个子测试通过。跳过 PostgreSQL 启动与真实镜像交付两项，前者需要已获准的专用库，后者需要 Docker 专项环境。本单核对交付包文件范围，未执行真实镜像和线上认证联调。
- `92220e8`，补充请求结束释放身份后复验，38 项通过，56 个子测试通过。

```powershell
uv run --locked --no-sync python -m pytest -p no:cacheprovider -q --tb=short --disable-warnings tests/framework/test_access.py tests/framework/fast/test_access_policy.py tests/framework/test_runs.py tests/framework/test_business_context.py tests/framework/test_business_routes.py tests/framework/fast/test_imports.py tests/framework/test_sqlite_storage.py tests/framework/test_storage_startup.py tests/framework/test_live_stream.py tests/framework/test_committed_stream.py tests/framework/test_store_purge.py ../scripts/tests/test_lifecycle.py -x
uv run --locked --no-sync python -m pytest -p no:cacheprovider -q --tb=short --disable-warnings tests/framework/test_access.py tests/framework/fast/test_access_policy.py tests/framework/fast/test_imports.py tests/framework/test_business_routes.py tests/framework/test_live_stream.py tests/framework/test_committed_stream.py -x
```

| 验收项 | 方法与结果 |
| --- | --- |
| A01、A02 入口 | `test_access.py` 同一后端验证网页登录与用户委托均读到同一用户。无效凭据返回 401，伪造头、正文和对象不能替换身份，拒绝前无取数、无运行和模型调用。 |
| A03 | 同一策略处理两类目标，分别测试拒绝和放行。业务路由只要求应用准入，含 `APIRouter.add_route`。该注册方式不执行 FastAPI 依赖，回归测试复现绕过后，改在 `build_app` 注册统一的 HTTP 中间件，在解析正文之前核验。 |
| A04 | 先完成一轮对话，分别撤销应用和 Agent 资格，列表、两种详情、两种 SSE 重连、继续、重试、停止、删除均返回 403。恢复后历史仍为一轮，调用数未增长。另验换人后旧标记返回 409，禁止缓存。 |
| E04、F05 入口 | 登录或授权超时、异常及无效返回值响应 503。对照 401、403、503 的日志分类，错误与日志未含凭据、用户编号和异常标记。422 仅保留允许的字段位置和通用提示。 |
| F01 | 加载本机示例模式并完成默认助手提问。对照空与非空数据库配置，缺少正式策略在打开存储前失败，开发身份固定为 local，仍执行已配置的授权。验证模式、超时和正式调试限制。见[业务接入](../../../docs/business-agent.md#接入已有登录和权限)。 |
| F06 | 运行默认助手和 `test_lifecycle.py` 的初始化及升级流程，核对 `scripts/template.py` 初始化仅写应用元数据。检查 `.dockerignore` 和 `Dockerfile` 仅复制后端应用与运行依赖，测试凭据和双用户适配器在测试范围内。 |
| I01 | `test_imports.py` 依赖规则通过。公开入口验证异步签名、返回类型、只读身份和作用域。快速组 `test_access_policy.py` 验证目标副本、范围与委托约束。 |

本单仅确认请求入口。归属隔离、运行期间复核及实际取数授权由后续工单验收，在这些能力通过前不得将中间版本开放给多人。
