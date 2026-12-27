# 02 · 把应用与助手装到同一服务

Status: ready-for-agent

依赖 [01](01-application.md) 的应用模块和第二批 [05](../../foundation-agent/issues/05-composition.md) 的实际入口。两者已在工作树合验。平台联验待办。

## 交付

承接[规格 L2、L3](../spec.md#testing-decisions)。装配负责人独占 `backend/app/bootstrap.py`、`backend/app/business/{__init__,agent,access}.py`、`backend/.env.example`、`backend/scripts/export_application.py`、`backend/tests/business/test_light_composition.py` 和本单记录。宿主、代理、初始化器由平台另派。

按[路由表](../design.md#一个端口两组路由)实现显式组合。导入时仅构造声明并提供业务迁移元数据。创建应用时给本实例的本地客户端传入延迟取用 `app.state.business_transaction()` 的工厂，数据库就绪后核验首管再接流量。复用 `build_access(client)`、`local_tools=(list_in_use_tooling,)` 和 `bind_tooling(client)`，按需把外部客户端注解换为结构化接口。保持生产预检、独立迁移和现有业务注入入口可用。应用 API 的导出命令为 `python scripts/export_application.py --output <路径>`。

## 仓内验收

在 `backend/` 用 `.\service.ps1 test -q tests/business/test_light_composition.py` 先红后绿。用真实 `app.bootstrap.create_app`、隔离事务和确定性模型，不启动 HTTP 服务。

- [x] 验证轻量与外部适配互斥，开发固定身份、缺失配置、前缀冲突和实际运行缺 PG 时拒启。关闭时无新增应用路由。复核第二批受影响的入口用例。离线导出两次一致，12 路径 14 操作与请求响应对应，聊天无重复入口。
- [x] 匿名登录可达，失效退出 204。签发前验证来源和渠道，管理及台账不要求助手权，受保护的 `BusinessApp.router` 仍查应用准入。错组路径和错误方法不能绕过。Cookie 与 Bearer 分别完成同端口 me、台账、提问、SSE 补读及详情。无自调用、桥接令牌、额外登录或管理工具。
- [x] 对照 [A2–A5](../../foundation-agent/spec.md#testing-decisions) 测授权名单、空集与拒绝、同人单退、到期、换人、停用再启用、撤助手权及仅撤台账权。迟到结果不得发布，旧确认不可接管。已交付历史按本人及准入回看，重新取数和上下文复用重验。关联应用与工具审计。

## 平台联验

- [ ] 平台在脱离相邻仓的派生项目上执行 `biz-init` 和 `biz-doctor`，确认只有 React 和 Agent，未配外部后端也能登录、管理往返和提问。对照应用导出显式设置 `OPENAPI_SOURCE` 同步宿主类型，按锁安装、检查、生产构建，核对健康探测和 PG 重启恢复。缺唯一会话负责方或代理错配时不得报就绪。
- [ ] 在 `/`、`/tools/` 下核对 Vite 与部署代理，保留路径分段、查询串、Cookie/Set-Cookie、Bearer、Origin、网页标记、请求号、viewer 与续读游标。SSE 禁缓存和缓冲。拒绝内部路径、MCP、重复前缀及跨组别名，不得落到未部署的外部地址。
- [ ] 台账默认侧栏，纯对话以独立页为首屏，内嵌和悬浮复用已有接线。管理返回及切人先复核，清理跨标签旧输出。仅 API 保留受保护服务，宿主无聊天路由、模块或依赖。追加和升级保护原型、私有配置与业务目录。

## 验证记录

2026-12-27，Windows 内嵌 main 工作树。在 `backend/` 用 `.\service.ps1 test -q -p no:cacheprovider --tb=short --show-capture=no` 追加以下节点。首轮 3 项失败，原入口未拒绝错误开关且两渠道启动均缺策略。导出首跑缺脚本。平台追加配置核对时有 5 项失败，未注册配置组且示例允许默认启用或缺键。

- `tests/business/test_light_composition.py` 的实例替身验证迁移声明、独立事务、缺 PG 与首管拒启、普通模式无业务库、路由分组和聊天 422/503。生产 `python -m app.serve --check` 使用模拟配置，预检不建立连接。实际应用路由与 01 本地客户端使用同一隔离 SQLite 测试引擎、01 业务建表函数与确定性模型，验证两渠道登录、提问、补读、分权、单退、停启、到期、切人和两侧审计编号。追加无助手权的成员管理员仍能访问管理与台账后单跑 `::test_same_service_login_to_ledger` 通过。
- 与 `tests/business/test_foundation_composition.py`、`tests/business/test_foundation_access.py` 一起预置 [R07](../../foundation-agent/issues/05-composition.md#交平台联验) 的模拟环境。另选 `tests/framework/fast/test_environment.py` 的 `test_application_example_groups_are_optional_for_custom_business`、`test_example_is_safe_to_copy_for_local_development`、`test_example_rejects_contract_drift`、`test_only_selected_file_is_loaded_and_process_wins` 以及 `tests/framework/test_foundation_runtime.py` 的 `test_confirmation_belongs_to_initiating_login[relogin]`、`test_revoke_during_query[source]`、`test_revoked_answers_are_readable_but_never_sent_back_to_model`。合计 56 项通过，仅有 Nacos 依赖弃用警告。后 3 项复用第二批运行层替身。另验导入边界和默认业务声明通过。
- 平台授权补充 `app/framework/config/environment.py` 与 `tests/framework/fast/test_environment.py`。注册桥接和轻量两组键，供生产诊断、pytest 收集及源码包 `read_example` 校验。自定义业务可整组省略，提供开关时示例须关闭且键齐全。未实际打包。按仓库边界与本单验收项自审。
- `python scripts/export_application.py --output openapi/application.json` 不需要开关、数据库或首管。仅离线模板导出缺省用 `agent` 和 `local`，派生项目注入实际 `AGENT_ID` 与 `APP_ENV` 以匹配 Cookie 名。对照实际路由检查两次输出相同、12 路径 14 操作、头、分页、模型与错误响应。宿主显式指定该文件为 `OPENAPI_SOURCE`。未测受审提交、真实 PG、真实模型、浏览器和部署代理。

### 第一轮修复，待复验

2026-12-27，Windows 内嵌 main 工作树。按[评审](../review.md)编号复现。R01、R02 新增 4 个用例，首跑全部失败，修复后 4 项通过。

- [x] R01 关闭轻量时仅要求 `app.business.application`。`test_application_only_entry` 在独立进程只提供该声明，原先导入 `bind_application` 失败。改为按需导入后，普通 ASGI 装配、生产 `--check` 及使用数据库替身的 `app.migrate` 通过。
- [x] R02 原先在实例绑定时覆盖业务工具和钩子，并重新挂入已移除的示例。以声明的 `local_tools` 为准，只有保留台账时才组合其中间件，保留业务钩子的其他返回字段。`test_light_preserves_custom_tools_and_hooks` 核对用户替换工具后的原钩子，`test_light_example_keeps_custom_run_hooks` 核对保留示例时每轮执行自定义钩子。关闭示例后 `test_light_without_example_still_checks_access` 验证匿名 401、有权用户工具列表为空、撤助手权 403。
- [x] R05 新增 4 个用例，首跑前缀错误未报键名，3 组离线导出均失败。模块导入仅声明轻量业务，显式构建及实例装配复用 01 的 `load_settings`。生产 `--check` 对 `AGENT_API_PREFIX`、`AGENT_AUTH_MODE`、`AGENT_ID` 和 4 个 `AUTH__` 键逐个验证，仅报错误键名。导出命令在独立进程中关闭部署开关，空 ID、仅开轻量、仅开桥接三组均导出 12 路径 14 操作。空 ID 仅导出时取 `agent`，显式标识与生产环境保留 `app_session_site-2_production`。运行遇到错误选择仍拒绝。

在 `backend/` 复跑 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_composition.py tests/business/test_foundation_composition.py tests/framework/fast/test_imports.py::ImportPolicy::test_repository tests/framework/fast/test_imports.py::ImportPolicy::test_default_business_application_registers_no_example_assets`，22 项通过，只有既有 Nacos 依赖弃用警告。使用当前 01 工作树、隔离测试存储和确定性模型。未连接真实服务、数据库或模型。未改 01 与评审记录。

### R01 增量修复，待复验

2026-12-27，Windows 内嵌 main 工作树。首轮替换了整个业务包，跳过了随附的 `__init__.py`。新增 `test_application_only_entry[app.business.agent]` 只替换普通业务模块，首跑在随附包入口第 1 行复现 `ImportError: cannot import name 'bind_application'`。按[业务指南](../../../docs/business-agent.md#开发业务-agent)恢复包入口仅导出 `application`，轻量装配分支按需从 `app.business.agent` 读取绑定函数。

- [x] 在 `backend/` 运行 `.\service.ps1 test -q -p no:cacheprovider --tb=short tests/business/test_light_composition.py::test_application_only_entry tests/business/test_light_composition.py::test_production_preflight_binds_before_checks tests/business/test_light_composition.py::test_selection_and_startup tests/business/test_light_composition.py::test_same_service_login_to_ledger tests/framework/fast/test_imports.py::ImportPolicy::test_repository`，6 项通过，仅有既有 Nacos 依赖弃用警告。两个普通入口均验证 `app.main` 导入、无轻量路由、生产预检及模拟迁移。轻量组合验证生产预检、启动检查、隔离存储下的登录与提问，并通过仓库导入边界检查。未连接真实服务、数据库或模型。
