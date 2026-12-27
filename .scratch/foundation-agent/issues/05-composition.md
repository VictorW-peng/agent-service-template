# 05 正式策略装配与平台交接

Status: done

Blocked by: [01](01-access.md)、[02](02-ledger.md) 已完成。[03](03-runtime.md)、[04](04-chat.md) 已交回。

## 交付目标

把[规格 A6](../spec.md#testing-decisions)落实到[实际服务入口](../design.md#模块与接口)，用一条离线链路串起原登录、准入、提问、受权取数和事件补读。交接组合证据，不修改相邻仓。

## 分工与接口

集成负责人独占 `backend/app/business/agent.py`、`backend/tests/business/test_foundation_composition.py`，按需补 `backend/.env.example` 的空值和说明。选择组合时显式装配 01 的策略与 02 的只读示例。按[应用仓绑定](../../../../app-project-templates/.scratch/foundation-agent/design.md#传输与共用样例)交初始化器启用条件、`AGENT_ID` 映射、环境、服务地址、Cookie 名和鉴别配置名，禁止填真实值。所有运行依赖从挂载的 `backend/` 内取得。

## 验收

- [x] 通过 `app.bootstrap.create_app` 加载业务入口，只替换外部 HTTP 和模型。组合缺失信任配置或使用开发身份时拒绝。仅 API 或移除示例后仍要求正式准入。未选组合保持原助手行为。
- [x] 使用共用样例，按 `GET /api/app`、`POST /api/runs`、`GET /api/sessions/{sid}/events?live=1`、`GET /api/runs/{rid}` 核对首问，重复提问后撤权再试。比较工具请求、答案和审计，确认公开路由无内部复核或新增登录。另用独立 Bearer 完成同一链路。
- [x] 汇总 A1–A5 的通过与缺口。交平台记录生成项目的新建及追加、根路径及 `/tools/`、四种入口及仅 API、代理优先级与内部路径隔离、依赖锁及业务页保留的检查表。区分仓内模拟、工作树联验与已提交版本结果。

## 验证记录

2026-12-27，Windows，Agent 子模块 main 工作树。以[应用仓 v1 共用样例](../../../../app-project-templates/standards/agent-access-v1.json)为依据，在 [05 测试](../../../backend/tests/business/test_foundation_composition.py)内构造等价数据。通过服务自身的 `create_app`、SDK 发现、授权和工具调度，使用内存 HTTP、模型替身与 `support.runs.with_model` 的隔离临时 SQLite。未连接外部服务。

在 `backend/` 复跑本单用 `.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no tests/business/test_foundation_composition.py`。仅验两条提问链路可追加 `-k composed_ledger`。

- 首次 4 项失败。原入口不拒绝桥接缺配、没有独立移除示例的装配函数，正式模式两种渠道均因缺少访问策略而无法启动。
- 接线后，开关和缺配、移除示例两项通过。另选 `tests/framework/fast/test_imports.py::ImportPolicy::test_default_business_application_registers_no_example_assets` 与 `tests/framework/test_access.py::AccessTests::test_local_example_selects_a_fixed_identity_independent_of_storage`，两项通过。示例配置保持开发默认值。
- 两项链路测试首次复跑在读取 FastAPI 内部路由对象时失败。改查公开 OpenAPI 和实际 POST，并让模型异步等候 SSE 握手。仅重跑 `-k composed_ledger`，网页和独立 Bearer 两项均通过。累计 4 项组合、2 项关联回归通过。仅有 Nacos 依赖的 Pydantic 弃用警告。
- 每条链路均得到当次授权的名称，按游标补读只再收到终态。替换数据后重问返回新名称，撤台账权后第三问拒绝，未再次查询。三条审计分别允许、允许、拒绝，前两条按运行号和调用号关联查询。公开契约无新增认证或内部操作，登录、内部三项与 `/mcp` 在该 Agent 组合下均不可达。未将模型虚构名单或登录凭据交付用户。

## 给初始化器

采用**启动进程注入**。保留 [模板示例](../../../backend/.env.example) 的 `AGENT_AUTH_MODE=development` 和 `AGENT_BRIDGE_ENABLED=false`。只在选择有独立应用后端的 Agent 组合时，由生成项目的启动入口给 Agent 子进程设置下列非敏感变量，随后调用该服务原本的 `service.ps1 run local` 或对应环境入口。进程值优先，无需写私有环境文件。仅 API 也使用同样的服务配置。

| Agent 子进程 | 值的来源 |
| --- | --- |
| `AGENT_BRIDGE_ENABLED=true`、`AGENT_AUTH_MODE=required` | 同时启用应用端桥接，两端环境一致。启动命令选择 `APP_ENV`。 |
| `AGENT_ID` | 显式的外部应用编号，如 `tools-agent`。应用端 `AGENT_BRIDGE_APP_ID` 逐字相同。运行域继续使用派生编号。 |
| `AGENT_BRIDGE_BASE_URL` | 指向本应用后端的固定源，例如本机 `http://127.0.0.1:15011`，按实际端口生成。无网页子路径和 `/api`，生产使用内网 HTTPS。 |
| `AGENT_BRIDGE_COOKIE_NAME` | `app_session_<Java 应用名>_<环境>`，来自 Java `SessionProperties.cookieName()`。 |

部署环境独立注入两端相同的 `AGENT_BRIDGE_TOKEN`，不写入生成物或日志。缺失时拒绝启动。业务团队删除台账时将[业务入口](../../../backend/app/business/agent.py)末行改为 `application = build_application(include_tooling=False)` 即可保留正式策略，移除工具与台账中间件。未选 Agent 时不注入上述配置。

## 交平台联验

R07 待复验。2026-12-27 Windows main 工作树，启动进程预置模拟桥接、轻量开关和四项 `AUTH__` 配置时，05 的 `--collect-only` 首跑在导入业务入口时报 `Explicit AGENT_ID required`。[测试初始化](../../../backend/tests/conftest.py) 改为在导入前精确移除这九个模板键，保留其他业务变量。正式配置加载顺序不变，专项绑定仍在测试夹具内注入。

- [x] 在 `backend/` 预置 `test_collection_isolates_only_template_settings` 的模拟值，执行 `.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no tests/business/test_foundation_composition.py tests/business/test_foundation_access.py`，收集和执行 27 项通过。新增节点验证同名前缀下的业务变量仍保留，既有缺配、开发身份及开关测试仍通过。

真实 Java 联调获准后，可复用测试文件的 `deterministic_model(request)`。在后端测试环境按上表注入实际配置后构建 `business = agent.build_application()`，用 `with_model(deterministic_model, business=business, AGENT_AUTH_MODE="required")` 提供进程内 Agent。保留真实 Java HTTP 传输，勿安装该测试的 `ApplicationPeer` 或使用其模拟凭据。复用 `test_composed_ledger` 的提交、订阅和审计检查，以 Java 的当次结果作断言。模型替身只做发现、无参调用并返回故意错误的候选正文，便于验证最终名单来自查询。真实模型改述、连续追问和拒绝表现另验。

| 本仓工作树证据 | 平台后续检查，均未在 05 实测 |
| --- | --- |
| A1 [身份](01-access.md) 22 项及 13 个子用例，A2 [台账](02-ledger.md) 12 项。 | 新建与追加均核对应用名、环境、服务鉴别和两权独立授予。保留原业务首屏、选择和管理往返。 |
| A3、A4 [运行](03-runtime.md) 19 项及 10 项回归。 | 用真实 Java 双登录测试单退、停用、撤权、旧确认和到期。对照运行与审计，检查两端日志。 |
| A5 [聊天](04-chat.md) 21 项及 7 项回归。 | 根路径和 `/tools/` 下验侧栏、内嵌、悬浮及独立页，按 04 的 `onIdentityInvalidated` 和 `resetChatIdentity()` 接线。核对 11 个运行依赖、2 个类型依赖与组合锁，实际安装构建。仅 API 不生成聊天入口及依赖。 |
| A6 本单两种凭据和 SSE 通过。 | 开发与生产代理优先匹配助手，保留认证和游标，关闭缓冲缓存，隔离内部路径、服务头与 MCP。分别记录生成工作树和受审提交组合的版本、系统、命令与结果。 |
