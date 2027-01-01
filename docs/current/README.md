# 现行文档

按变更涉及的模块查阅下表。代码路径均相对于 `agent-service-template/`。模块文档记录已接受的需求与实际实现；若发现实现偏离文档，应在对应文档注明并登记缺陷。

| 模块 | 文档 | 代码范围 | 说明 |
| --- | --- | --- | --- |
| 模板挂载与升级 | [项目结构](../business-agent.md#项目结构与架构设计)、[初始化与补挂](../releases/README.md#创建和升级业务应用)、[本地副本与内网镜像](../releases/README.md#从本地副本或内网镜像拉取)、[升级已挂载的子树](../releases/README.md#升级已挂载的子树)、[保护范围](../business-agent.md#代码归属与升级保护) | `backend/template.json` `backend/scripts/template.py` `backend/scripts/tests/test_lifecycle.py` | 从正式版标签挂载后端与可选前端；应用清单记录权威仓库、挂载路径与基线，升级仅对已挂载子树做三方合并。 |
| 后端环境与启停 | [服务入口与配置](agent-service.md#服务入口与配置)、[开发启停](../../README.md#启动开发服务)、[三环境配置](../releases/README.md#三环境配置)、[脚本命令](../../backend/AGENTS.md#验证与启停) | `backend/.env.example` `backend/app/framework/config/environment.py` `backend/app/serve.py` `backend/service.sh` `backend/service.ps1` `backend/scripts/listener.py` `backend/scripts/service_identity.py` `backend/scripts/linux/` `backend/scripts/windows/` | 单文件三环境配置、监听地址与 API 前缀、停机排空预算及 Windows/Linux 双端进程管理。 |
| 业务 Agent 开发 | [架构与开发指南](../business-agent.md)、[接入已有登录和权限](../business-agent.md#接入已有登录和权限)、[代码归属与升级保护](../business-agent.md#代码归属与升级保护) | `backend/app/business/` `backend/app/extensions.py` `backend/app/framework/extensions.py` `backend/app/bootstrap.py` `backend/tests/business/` `frontend-module/renderers/` | 从默认助手定制 Agent、提示词、工具、业务上下文、前端渲染器与业务数据，并明确升级保护边界。 |
| 后端 API、Agent 运行与工具 | [Agent 服务与运行](agent-service.md)、[身份与会话归属](agent-service.md#身份与会话归属)、[撤权后的历史与追问](agent-service.md#撤权后的历史与追问)、[模型参数与分层提示词](agent-service.md#模型参数与分层提示词)、[工具接入与结果展示](agent-service.md#工具接入与结果展示)、[工具操作确认与写入恢复](agent-service.md#工具操作确认与写入恢复)、[结构化终稿与工具结果状态](agent-service.md#结构化终稿与工具结果状态)、[存储选择与会话历史](agent-service.md#存储选择与会话历史)、[HTTP API](../../README.md#http-api)、[运行与模型超时](../../README.md#运行与模型超时) | `backend/app/` `backend/tests/` `backend/pyproject.toml` `backend/uv.lock` `backend/.env.example` `examples/direct-tools/` | 按用户隔离会话、运行中复核权限，支持静态 MCP、Nacos 与 HTTP／SDK 直连、结构化终稿、工具结果两侧筛选、流式预览与恢复、超时、停止与重试。 |
| 系统集成与受控外部资源 | [系统集成与受控外部资源](agent-service.md#系统集成与受控外部资源)、[接入受控外部资源与系统集成](../business-agent.md#接入受控外部资源与系统集成)、[参考示例](../../examples/equipment-integration/README.md) | `backend/app/framework/integrations/` `backend/app/bootstrap.py` `backend/app/serve.py` `backend/app/extensions.py` `backend/app/framework/extensions.py` `backend/app/framework/api/app.py` `backend/app/framework/agentscope/direct.py` `examples/equipment-integration/` | 应用级受控外部资源启停与分级就绪、不可变执行策略、有界并发与阻塞线程隔离、受控 `HttpClient`、`QueryLimits`、`ResultMeta`/`ListResult`、规范异常映射与共享停机排空。 |
| 内置 MCP Service 暴露端 | [内置 MCP Service 暴露端](agent-service.md#内置-mcp-service-暴露端)、[按需对外共享工具](../business-agent.md#按需对外共享工具内置-mcp)、[参考示例](../../examples/equipment-integration/README.md) | `backend/app/framework/mcp_service/` `backend/app/framework/tools/nacos_sdk.py` `backend/app/framework/db/mcp_store.py` `backend/app/framework/db/alembic/versions/0010_embedded_mcp_service.py` `backend/scripts/mcp_contract_snapshot.py` `backend/app/bootstrap.py` `backend/app/serve.py` `backend/app/framework/api/app.py` | 默认关闭的服务间 `/mcp` 精确挂载、Bearer 与 Host/Origin 防护、所有工具调用校验委托、需确认写入另验确认凭证、`t_mcp_confirmation_jti` 跨实例防重放、自动 `get_operation_receipt`、15 项错误信封、契约快照与同仓统一 Nacos 发布。 |
| 运行观测、用量预算与工具审计 | [计量与执行限制](agent-service.md#运行观测与用量预算)、[工具调用审计](agent-service.md#工具调用审计)、[运行排查](../business-agent.md#按运行号排查耗时和用量) | `backend/app/framework/runtime/` `backend/app/framework/agentscope/` `backend/app/framework/tools/` `backend/app/framework/db/` `backend/app/framework/mcp_service/` | 逐请求计量 Token 与分阶段耗时，按运行限制后续调用，按调用号核对授权、派发与源端回执。 |
| 上下文管理与本地 Skill | [模型窗口与历史回读](agent-service.md#模型窗口与历史回读)、[模型参数与分层提示词](agent-service.md#模型参数与分层提示词)、[本地 Skill](agent-service.md#本地-skill)、[离线制包和部署](../package-skill.md) | `backend/app/framework/prompts/`（`bundle.py`、`manager.py`、`task_context.py`） `backend/app/framework/agentscope/context/` `backend/app/framework/agentscope/skills/` `backend/app/framework/agentscope/capabilities.py` `backend/app/framework/agentscope/discovery.py` `backend/app/framework/config/` | 四层基础正文与运行快照、动态段组装、输入预算与自动摘要、受控历史回读、按意图发现能力及离线 Skill 托管。 |
| 外部知识检索与长期记忆 | [检索与引用](agent-service.md#外部知识检索与引用)、[接入配置](../business-agent.md#接入外部知识库)、[记忆中间件](../business-agent.md#注册长期记忆中间件) | `backend/app/framework/knowledge/` `backend/app/framework/api/knowledge.py` `backend/app/framework/extensions.py` `backend/app/framework/agentscope/` `backend/app/framework/runtime/` | 检索与长期记忆默认关闭、独立启用；按当前权限检索外部知识库并核验必查库与引用角标，打开原文时实时重新鉴权。 |
| Nacos MCP 工具 | [Nacos MCP 配置](../../README.md#为业务-agent-准备-nacos-mcp-配置)、[工具接入与结果展示](agent-service.md#工具接入与结果展示)、[按本次访问授权](../business-agent.md#按本次访问授权) | `backend/app/framework/tools/` `backend/app/framework/config/settings.py` `backend/tests/` | 配置监听、精确版本订阅、复读核验、应用绑定与用户授权、契约校验及断连恢复。 |
| 原生思考流 | [思考与模型配置](agent-service.md#思考与模型配置)、[步骤时间线](../prototype/thinking-stream.html)、[本地实时预览](../prototype/thinking-live-preview.html) | `backend/app/framework/agentscope/reasoning.py` `backend/app/framework/db/thinking.py` `frontend-module/core/thinking.ts` `frontend-module/components/ThinkingTrace.tsx` | 后端按调用授权，按会话游标恢复多轮思考、工具与确认。私有推理不进入通用历史和窗口估算。 |
| 对话页面与流式响应 | [网页对话](web-chat.md)、[接入宿主](../business-agent.md#开发业务前端)、[身份变化与权限提示](web-chat.md#身份变化与权限提示)、[完整页原型](../prototype/web-app.html)、[嵌入与悬浮原型](../prototype/chat-entries.html) | `frontend-module/` | 独立完整页、右下角悬浮窗（含 AI 悬浮球）、右侧栏与内嵌面板，涵盖富媒体流式回答、重试分支、步骤折叠、知识引用、结构化终稿、就地确认与断线恢复。 |
| 研发测试宿主 | [本机启动](../../README.md#本机启动)、[入口与代理](web-chat.md#研发测试宿主)、[浏览器回归](../../README.md#专项验收)、[复测流式输出](../../README.md#复测流式输出) | `dev.ps1` `dev.sh` `scripts/template_dev.py` `test-host/` `backend/tests/browser_service.py` | 模板仓内的 Vite 代理、静态导入边界检查、契约测试与 Playwright 浏览器回归；不随业务挂载交付。 |
| 本地 Python 测试 | [日常验证](../../README.md#日常验证)、[完整离线测试](../../README.md#完整离线测试)、[专项验收](../../README.md#专项验收)、[PR 验证范围](../contributing.md#验证范围) | `backend/pyproject.toml` `backend/uv.lock` `backend/tests/` `backend/scripts/tests/` `scripts/tests/` | 通过 pytest 统一收集并执行 unittest 与函数式用例，按改动规模分级验证。 |
| 发布与部署 | [选择存储](../../README.md#选择存储)、[首次部署准备](../first-deployment.md)、[上线前提与认证接入](../first-deployment.md#上线前提与认证接入)、[Compose 部署与检查](../../README.md#compose-部署与检查)、[流式输出部署与回退](../../README.md#流式输出部署与回退)、[模板与业务应用发布](../releases/README.md) | `scripts/release_template.py` `backend/scripts/` `backend/deploy/` `backend/compose.yaml` `backend/Dockerfile` `backend/app/serve.py` `backend/app/framework/db/` | 单账号 PostgreSQL 归属、显式迁移与权限校验、SQLite 工作区、模板基线、源码部署包与单服务镜像。 |

领域用语见[术语表](../GLOSSARY.md)。新增模块时同步在此表补充文档链接与代码范围；涉及页面改动时同步更新 `docs/prototype/` 中的原型。

## 现行有效架构决策（Active ADRs）

下表按有效范围分组。部分修订的决策保留未被替代的条款，具体操作见各篇页头的指南。

### 现行

| 编号 | 决策主题 | 状态 | 适用范围 |
| --- | --- | --- | --- |
| 0003 | [通过 Nacos 官方 Python SDK 接入配置中心与 MCP 注册中心](../adr/0003-nacos-sdk-subscriptions.md) | 现行 | Nacos 监听配置并订阅精确版本，更新 0002 的刷新方式 |
| 0006 | [运行中的回答正文可以先展示，再异步批量保存](../adr/0006-stream-before-persistence.md) | 现行 | 普通正文可以先预览，0023 要求先核验受保护回答，0033、0034 限定前序思考的交付顺序 |
| 0010 | [按服务选择 Nacos 发现或静态 MCP 绑定](../adr/0010-mcp-service-sources.md) | 现行 | 每个服务选择一种来源，静态与 Nacos 同名时停用冲突服务 |
| 0015 | [业务应用按运行声明结构化终稿](../adr/0015-structured-run-results.md) | 现行 | 按运行选择并校验结构化终稿，保存后回调按输出类型适配 |
| 0016 | [业务应用分别决定模型和用户能看到的工具结果](../adr/0016-tool-result-visibility.md) | 现行 | 模型与用户结果分别筛选，历史保留调用时的公开内容 |
| 0017 | [按部署窗口管理模型输入，按对话起点恢复关键事实](../adr/0017-context-window-and-retention.md) | 现行 | 按窗口压缩并授权回读，0020 补充发现成本，0033、0034 排除私有推理 |
| 0023 | [Agent 只检索外部知识库，知识片段默认只供本次运行使用](../adr/0023-knowledge-retrieval-and-citations.md) | 现行 | 按权限检索并核验引用，检索片段与长期记忆分开 |
| 0025 | [逐次确认工具操作，用户拒绝后停止本次运行的后续业务写入](../adr/0025-tool-operation-confirmation.md) | 现行 | 确认仅对本次调用生效，拒绝后阻止本轮后续写入 |
| 0026 | [同一笔业务写入跨重试沿用操作标识，用户同意仅对本次调用有效](../adr/0026-write-operation-identity.md) | 现行 | 同一业务写入跨重试沿用操作号，重新执行前须核对回执 |
| 0028 | [前端对话模块采用自包含主题组件，向普通用户隐藏工程调试详情](../adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md) | 现行 | 四种入口共用主题和展示规则，0033、0034 补充思考与工具步骤时间线 |
| 0029 | [应用内建受控外部资源与系统集成运行时底座](../adr/0029-system-integration-runtime.md) | 现行 | 受控资源按生命周期报告就绪，队列参数非负，公开枚举为 `UpstreamExecutionState` |
| 0030 | [Agent 模板内置对内 MCP Service 暴露端与同仓协议统一](../adr/0030-embedded-mcp-service.md) | 现行 | 中间件与传输层分别防护，仅需确认的写入校验 `app/confirmation` |
| 0032 | [项目环境与单账号数据库](../adr/0032-project-environment.md) | 现行 | v2 环境声明、分字段单登录和目标核准，部分修订 0009、0022、0031 |
| 0034 | [后端控制思考，按调用授权展示和限期恢复](../adr/0034-native-thinking-stream.md) | 现行 | 后端按运行选择策略，按调用授权、分段保存与限期恢复 |
| 0035 | [四层基础系统提示词、PromptBundle 清单与运行快照](../adr/0035-four-layer-prompt-bundle.md) | 现行 | 清单声明四层基础正文，校验版本、摘要与预算，按运行绑定不可变快照 |

### 部分修订

| 编号 | 决策主题 | 状态 | 适用范围 |
| --- | --- | --- | --- |
| 0001 | [Agent 服务模板独立发版，由平台通过 Git 子模块引用](../adr/0001-independent-template-releases.md) | 部分修订 | 研发可用子模块跟踪提交，业务挂载与交付按 0021、0022 执行 |
| 0002 | [业务 Agent 在启动时接入明确版本的 MCP 服务](../adr/0002-mcp-service-version-binding.md) | 部分修订 | Nacos 精确版本和授权保留，0003 引入运行时订阅，0010 允许静态来源 |
| 0004 | [业务团队独立维护应用代码和业务数据迁移](../adr/0004-business-code-ownership.md) | 部分修订 | 0021、0031 界定轻量托管例外，0032 允许获授权后建域 |
| 0005 | [业务代码控制业务步骤，模板统一管理运行](../adr/0005-business-agent-execution.md) | 部分修订 | 保留业务编排，0026 补充跨重试操作号和回执核对 |
| 0007 | [模板提供通用对话能力，业务应用决定页面入口和布局](../adr/0007-chat-entry-points.md) | 部分修订 | 0019 按用户隔离历史，0021、0028 更新入口和详情展示 |
| 0009 | [统一启动入口，按 PostgreSQL 配置选择 Agent 存储](../adr/0009-agent-storage-selection.md) | 部分修订 | 0032 禁止 `POSTGRESQL_DATABASE_URL` 和隐式 SQLite 回退，保留单登录和故障停止 |
| 0011 | [业务函数复用模板的 HTTP／SDK 调用能力](../adr/0011-direct-service-calls.md) | 部分修订 | 0016 区分两侧结果，0029 补充受控客户端与阻塞隔离 |
| 0012 | [模板统一组合系统提示词，业务团队维护角色和本次要求](../adr/0012-system-prompt-ownership.md) | 部分修订 | 保留业务角色归属，0020 改为按需发现，0035 更新基础正文 |
| 0013 | [业务推理与历史压缩共用模型，分别确定生成参数](../adr/0013-model-generation-parameters.md) | 部分修订 | 0022、0032 限定缺模型时的访问，0034 增加运行级思考策略与调试脱敏 |
| 0018 | [在宿主机维护本地 Skill，按运行读取](../adr/0018-local-skills-per-run.md) | 部分修订 | 保留按运行定版，0020 改为按需发现，0022 改用单后端镜像 |
| 0019 | [会话按用户隔离，已交付的回答可由本人回看](../adr/0019-user-owned-sessions.md) | 部分修订 | 本人归属继续有效，0022、0032 更新开发身份与模型预检条件 |
| 0020 | [按用户意图向模型提供工具和 Skill](../adr/0020-intent-based-capability-discovery.md) | 部分修订 | 按意图发现工具和 Skill，0035 保留可用能力动态段 |
| 0021 | [研发同仓、分轨交付，并通过子树三方合并挂载与升级模板](../adr/0021-split-delivery-and-subtree-mounting.md) | 部分修订 | 保留子树合并，现有四种入口，0031 增加轻量文件例外 |
| 0022 | [Agent 后端采用单服务双轨交付、三环境规范与可配置路由/鉴权协议](../adr/0022-single-service-delivery-and-runtime-contract.md) | 部分修订 | 0032 更新环境与选库，生产支持源码和 Compose，轻量应用另挂 `/api` |
| 0024 | [按运行统计模型用量，独立保留工具调用审计](../adr/0024-run-usage-and-tool-audit.md) | 部分修订 | 0030 补充入站调用结束时写审计，0032 更新选库方式 |
| 0027 | [提示词资产归入上下文管理，实现文码分离与声明式业务接入](../adr/0027-context-prompt-architecture.md) | 部分修订 | 0035 替代静态基础段，保留动态段、运行期包装和占位符约定 |
| 0031 | [Agent 数据库归属、启动迁移与轻量身份升级](../adr/0031-project-startup.md) | 部分修订 | 0032 更新为单登录，保留轻量首管与 `light_managed` 升级边界 |
| 0033 | [按公开事件恢复思考步骤，按运行选择模型思考模式](../adr/0033-thinking-stream.md) | 部分修订 | 保留按公开序号恢复步骤，0034 取代网页偏好与原文保存规则 |

### 待实施

| 编号 | 决策主题 | 状态 | 适用范围 |
| --- | --- | --- | --- |
| 0008 | [正文增量只用于短期回放](../adr/0008-answer-replay-window.md) | 已决策待实施 | 一小时回放窗口尚未启用定时清理，不能作为留存保证 |

## 已被取代的历史决策（Superseded ADRs）

仅下列决策整体失效。其他历史条款见上方[部分修订](#部分修订)。

| 编号 | 决策主题 | 状态 | 适用范围 |
| --- | --- | --- | --- |
| 0014 | [同一业务版本交付前后端两份镜像](../adr/0014-frontend-backend-images.md) | 已取代 | 0021、0022 以宿主前端和独立后端交付取代双镜像绑定 |

## 模块文档模板

```markdown
# 模块名称

## 职责
说明使用者及模块解决的问题。

## 业务规则
使用项目术语描述已接受的规则。

## 页面与接口行为
描述用户或调用方可观察的状态和结果。已有 UI 原型时链接到对应页面。

## 关键数据流
说明数据来源、主要处理步骤和去向。
```
