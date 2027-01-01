# 现行文档

按变更涉及的模块查阅下表。代码路径相对于 `agent-service-template/`。模块文档记录已接受的需求和实际行为，发现偏差时在对应文档中注明并登记缺陷。

| 模块 | 文档 | 代码范围 | 说明 |
| --- | --- | --- | --- |
| 模板挂载与升级 | [项目结构](../business-agent.md#项目结构与架构设计)、[初始化与补挂](../releases/README.md#创建和升级业务应用)、[本地副本与内网镜像](../releases/README.md#从本地副本或内网镜像拉取)、[升级与完成](../releases/README.md#升级已挂载的子树)、[保护范围](../business-agent.md#代码归属与升级保护)、[旧版迁移](../releases/existing-app.md) | `backend/template.json` `backend/scripts/template.py` `backend/scripts/tests/test_lifecycle.py` | 从正式版标签挂载后端与可选前端。应用清单记录权威仓库、挂载路径和基线，升级只合并已挂载的子树。 |
| 后端环境与启停 | [服务入口与配置](agent-service.md#服务入口与配置)、[开发启停](../../README.md#启动开发服务)、[三环境配置](../releases/README.md#三环境配置)、[脚本命令](../../backend/AGENTS.md#验证与启停) | `backend/.env.example` `backend/app/framework/config/environment.py` `backend/app/serve.py` `backend/service.sh` `backend/service.ps1` `backend/scripts/listener.py` `backend/scripts/service_identity.py` `backend/scripts/linux/` `backend/scripts/windows/` | 单文件配置、监听地址和 API 前缀、停机排空预算与双端进程管理。 |
| 业务 Agent 开发 | [架构与开发指南](../business-agent.md)、[接入已有登录和权限](../business-agent.md#接入已有登录和权限)、[代码归属与升级保护](../business-agent.md#代码归属与升级保护) | `backend/app/business/` `backend/app/extensions.py` `backend/app/framework/extensions.py` `backend/app/bootstrap.py` `backend/tests/business/` `frontend-module/renderers/` | 从默认助手定制 Agent、工具、业务上下文、页面和业务数据，核对升级保护范围。 |
| 后端 API、Agent 运行与工具 | [Agent 服务与运行](agent-service.md)、[身份与会话归属](agent-service.md#身份与会话归属)、[撤权后的历史与追问](agent-service.md#撤权后的历史与追问)、[模型参数与分层提示词](agent-service.md#模型参数与分层提示词)、[工具接入与结果展示](agent-service.md#工具接入与结果展示)、[工具操作确认与写入恢复](agent-service.md#工具操作确认与写入恢复)、[结构化终稿与工具结果状态](agent-service.md#结构化终稿与工具结果状态)、[存储选择与会话历史](agent-service.md#存储选择与会话历史)、[HTTP API](../../README.md#http-api)、[运行与模型超时](../../README.md#运行与模型超时) | `backend/app/` `backend/tests/` `backend/pyproject.toml` `backend/uv.lock` `backend/.env.example` `examples/direct-tools/` | 按用户隔离会话、运行中复核权限，静态 MCP、Nacos 与 HTTP／SDK 直连，输出类型与结构化终稿，工具结果两侧筛选与展示状态，运行数据存储、输入受理、SDK 队列、上下文检查点、正文预览与批量保存、超时、停止、重试和恢复。 |
| 系统集成与受控外部资源 | [系统集成与受控外部资源](agent-service.md#系统集成与受控外部资源)、[接入受控外部资源与系统集成](../business-agent.md#接入受控外部资源与系统集成)、[参考示例](../../examples/equipment-integration/README.md)、[任务 11 规格](../../.scratch/system-integration-runtime/spec.md)、[任务 11 设计](../../.scratch/system-integration-runtime/design.md) | `backend/app/framework/integrations/` `backend/app/bootstrap.py` `backend/app/serve.py` `backend/app/extensions.py` `backend/app/framework/extensions.py` `backend/app/framework/api/app.py` `backend/app/framework/agentscope/direct.py` `examples/equipment-integration/` | 应用级外部资源启停与分级就绪、不可变执行策略、有界并发与阻塞线程隔离、受控 `HttpClient` 与直连守卫协同、`QueryLimits`、`ResultMeta`/`ListResult`、依赖/业务异常审计映射与共享停机排空预算。 |
| 内置 MCP Service 暴露端 | [内置 MCP Service 暴露端](agent-service.md#内置-mcp-service-暴露端)、[按需对外共享工具](../business-agent.md#按需对外共享工具内置-mcp)、[参考示例](../../examples/equipment-integration/README.md)、[任务 12 规格](../../.scratch/embedded-mcp-service/spec.md)、[任务 12 设计](../../.scratch/embedded-mcp-service/design.md)、[评审记录](../../.scratch/embedded-mcp-service/review.md) | `backend/app/framework/mcp_service/` `backend/app/framework/tools/nacos_sdk.py` `backend/app/framework/db/mcp_store.py` `backend/app/framework/db/alembic/versions/0010_embedded_mcp_service.py` `backend/scripts/mcp_contract_snapshot.py` `backend/app/bootstrap.py` `backend/app/serve.py` `backend/app/framework/api/app.py` | 默认关闭的服务间 `/mcp` 精确路径挂载、Bearer 与 Host/Origin 防护、全环境 MCP-05 委托与确认验签、`t_mcp_confirmation_jti` 跨实例防重放、自动 `get_operation_receipt`、15 项错误信封、契约快照与同仓统一 Nacos 发布降级。 |
| 运行观测、用量预算与工具审计 | [计量与执行限制](agent-service.md#运行观测与用量预算)、[工具调用审计](agent-service.md#工具调用审计)、[运行排查](../business-agent.md#按运行号排查耗时和用量)、[MCP 联合验收](../../.scratch/run-observability/issues/08-mcp-joint-verification.md) | `backend/app/framework/runtime/` `backend/app/framework/agentscope/` `backend/app/framework/tools/` `backend/app/framework/db/` `backend/app/framework/mcp_service/` | 逐请求核算用量，按运行限制后续调用，按调用号核对授权、派发与源端回执。 |
| 上下文管理与本地 Skill | [模型窗口与历史回读](agent-service.md#模型窗口与历史回读)、[模型参数与分层提示词](agent-service.md#模型参数与分层提示词)、[本地 Skill](agent-service.md#本地-skill)、[离线制包和部署](../package-skill.md)、[任务 06 规格](../../.scratch/context-and-local-skills/spec.md)、[提示词架构规格](../../.scratch/context-prompt-architecture/spec.md) | `backend/app/framework/prompts/` `backend/app/framework/agentscope/context/` `backend/app/framework/agentscope/skills/` `backend/app/framework/agentscope/capabilities.py` `backend/app/framework/agentscope/discovery.py` `backend/app/framework/config/` | 四层基础提示词与清单快照、输入预算、历史摘要、按权限保留和回读事实、按任务发现能力、Skill 版本和脚本授权。 |
| 外部知识检索与长期记忆 | [检索与引用](agent-service.md#外部知识检索与引用)、[接入配置](../business-agent.md#接入外部知识库)、[记忆中间件](../business-agent.md#注册长期记忆中间件)、[WeKnora 联调清单](../../.scratch/knowledge-retrieval/issues/10-weknora-joint-verification.md) | `backend/app/framework/knowledge/` `backend/app/framework/api/knowledge.py` `backend/app/framework/extensions.py` `backend/app/framework/agentscope/` `backend/app/framework/runtime/` | 检索与记忆分别启用，默认关闭。按当前权限检索外部资料，核验必查库和引用，打开原文时重新鉴权。 |
| Nacos MCP 工具 | [环境绑定配置](../../README.md#为业务-agent-准备-nacos-mcp-配置)、[按本次访问授权](../business-agent.md#按本次访问授权)、[SDK 规格](../../.scratch/nacos-mcp-tools/spec.md)、[集成验收](../../.scratch/nacos-mcp-tools/issues/08-validation.md) | `backend/app/framework/tools/` `backend/app/framework/config/settings.py` `backend/tests/` | 配置监听、精确版本订阅、应用绑定与用户授权、契约校验及断连恢复。 |
| 对话页面与流式响应 | [网页对话](web-chat.md)、[接入宿主](../business-agent.md#开发业务前端)、[身份变化与权限提示](web-chat.md#身份变化与权限提示)、[完整页原型](../prototype/web-app.html)、[嵌入与悬浮原型](../prototype/chat-entries.html)、[思考步骤原型](../prototype/thinking-live-preview.html)、[思考配置与修订范围](agent-service.md#思考与模型配置) | `frontend-module/` | 独立完整页、右下角悬浮窗（含 AI 悬浮球）、右侧栏与内嵌面板的账号切换、会话绑定、富媒体流式回答、重试分支、思考与折叠工具步骤、知识引用、结构化终稿、就地操作确认与断线恢复。普通请求和 SSE 共用鉴权配置。 |
| 研发测试宿主 | [本机启动](../../README.md#本机启动)、[入口与代理](web-chat.md#研发测试宿主)、[浏览器回归](../../README.md#专项验收)、[复测流式输出](../../README.md#复测流式输出) | `service.ps1` `service.sh` `test-host/` `backend/tests/browser_service.py` | 模板仓内的 Vite 代理、导入边界检查、契约和浏览器回归。业务挂载不包含测试宿主。 |
| 本地 Python 测试 | [日常选例](../../README.md#日常验证)、[完整离线测试](../../README.md#完整离线测试)、[专项验收](../../README.md#专项验收)、[PR 验证范围](../contributing.md#验证范围) | `backend/pyproject.toml` `backend/uv.lock` `backend/tests/` `backend/scripts/tests/` `scripts/tests/` | 用 pytest 统一收集并执行 unittest 用例和函数式测试。日常验证关联改动，向 `main` 创建非纯文档 PR 前验证框架、已有业务测试和模板脚本。 |
| 发布与部署 | [选择存储](../../README.md#选择存储)、[首次部署准备](../first-deployment.md)、[登录与历史升级](../first-deployment.md#登录与历史升级)、[Compose 部署与检查](../../README.md#compose-部署与检查)、[流式输出部署与回退](../../README.md#流式输出部署与回退)、[模板与业务应用发布](../releases/README.md) | `scripts/release_template.py` `backend/scripts/` `backend/deploy/` `backend/compose.yaml` `backend/Dockerfile` `backend/app/serve.py` `backend/app/framework/db/` | PostgreSQL 归属、独立迁移与运行权限校验、SQLite 工作区、模板基线、服务源码包、单后端镜像及宿主代理。 |

领域用语见[术语表](../GLOSSARY.md)。新增模块时登记文档相对链接和代码范围，尚无文档时在文档列填“待建”。涉及页面的模块同时链接 `docs/prototype/` 中的现行原型。

## 架构决策记录（ADR）

新增功能特性并沉淀 ADR 时，同步在此表登记相对链接与取代关系。

| 编号 | 决策主题 | 状态说明 |
| --- | --- | --- |
| 0001 | [Agent 服务模板独立发版，由平台通过 Git 子模块引用](../adr/0001-independent-template-releases.md) | 独立发版约定延续，业务挂载和交付见 0021、0022 |
| 0002 | [业务 Agent 在启动时接入明确版本的 MCP 服务](../adr/0002-mcp-service-version-binding.md) | 0003 改为运行时订阅，0010 增加静态绑定。精确版本约束适用于 Nacos 服务 |
| 0003 | [通过 Nacos 官方 Python SDK 接入配置中心与 MCP 注册中心](../adr/0003-nacos-sdk-subscriptions.md) | 现行 |
| 0004 | [业务团队独立维护应用代码和业务数据迁移](../adr/0004-business-code-ownership.md) | 保护范围由 0021 修订。轻量身份与开发专库建域见 0031 |
| 0005 | [业务代码控制业务步骤，模板统一管理运行](../adr/0005-business-agent-execution.md) | 现行 |
| 0006 | [运行中的回答正文可以先展示，再异步批量保存](../adr/0006-stream-before-persistence.md) | 现行 |
| 0007 | [模板提供通用对话能力，业务应用决定页面入口和布局](../adr/0007-chat-entry-points.md) | 页面入口与布局约定现行，应用内共享历史由 0019 取代，常驻运行详情面板由 0028 修订 |
| 0008 | [正文增量只用于短期回放](../adr/0008-answer-replay-window.md) | 已决策，待存储治理阶段启用定时回收 |
| 0009 | [统一启动入口，按 PostgreSQL 配置选择 Agent 存储](../adr/0009-agent-storage-selection.md) | 新项目选库与迁移采用 0032 |
| 0010 | [按服务选择 Nacos 发现或静态 MCP 绑定](../adr/0010-mcp-service-sources.md) | 现行，取代 0002 的单一来源约定 |
| 0011 | [业务函数复用模板的 HTTP／SDK 调用能力](../adr/0011-direct-service-calls.md) | 工具结果的可见范围见 0016；受控外部资源、有界执行与系统集成底座由 0029 修订并向后兼容 |
| 0012 | [模板组合系统提示词，业务团队维护角色和本次要求](../adr/0012-system-prompt-ownership.md) | 归属边界与数据隔离继续沿用，逐轮列出工具由 0020 取代，段落清单与文码组织由 0027 修订 |
| 0013 | [业务推理与历史压缩共用模型，分别确定生成参数](../adr/0013-model-generation-parameters.md) | 现行 |
| 0014 | [同一业务版本交付前后端两份镜像](../adr/0014-frontend-backend-images.md) | 前后端镜像绑定由 0022 取代 |
| 0015 | [业务应用按运行声明结构化终稿](../adr/0015-structured-run-results.md) | 现行 |
| 0016 | [业务应用分别决定模型和用户能看到的工具结果](../adr/0016-tool-result-visibility.md) | 现行，补充 0011 |
| 0017 | [按部署窗口管理模型输入，按对话起点恢复关键事实](../adr/0017-context-window-and-retention.md) | 任务 06，补充 0012、0013、0015 和 0016。发现范围的计量见 0020 |
| 0018 | [在宿主机维护本地 Skill，按运行读取](../adr/0018-local-skills-per-run.md) | 任务 06，补充 0012、0014 和 0016。首次提供完整索引的约定由 0020 取代 |
| 0019 | [会话按用户隔离，已交付的回答可由本人回看](../adr/0019-user-owned-sessions.md) | 现行，取代 0007 的应用内历史共享约定，补充 0015 和 0016 |
| 0020 | [按用户意图向模型提供工具和 Skill](../adr/0020-intent-based-capability-discovery.md) | 已实现。部分取代 0012、0018，补充 0017。见[规格](../../.scratch/capability-discovery/spec.md)与[设计](../../.scratch/capability-discovery/design.md) |
| 0021 | [研发同仓、分轨交付，并通过子树三方合并挂载与升级模板](../adr/0021-split-delivery-and-subtree-mounting.md) | 现行。取代 0001 整仓派生，修订 0004、0007。见[规格](../../.scratch/modular-delivery-structure/spec.md)。轻量身份逐文件例外见 0031 |
| 0022 | [Agent 后端采用单服务双轨交付、三环境规范与可配置路由/鉴权协议](../adr/0022-single-service-delivery-and-runtime-contract.md) | 现行。取代 0014 双镜像绑定，补充 0009、0019。见[规格](../../.scratch/modular-delivery-structure/spec.md)。新项目环境与启动见 0032 |
| 0023 | [Agent 只检索外部知识库，知识片段默认只供本次运行使用](../adr/0023-knowledge-retrieval-and-citations.md) | 任务 07 已实现。强制依据时调整 0005、0006、0015 的正文展示时机。补充 0016、0017，沿用 0019、0020。见[规格](../../.scratch/knowledge-retrieval/spec.md)、[设计](../../.scratch/knowledge-retrieval/design.md)与[评审记录](../../.scratch/knowledge-retrieval/review.md) |
| 0024 | [按运行统计模型用量，独立保留工具调用审计](../adr/0024-run-usage-and-tool-audit.md) | 已实现。见[规格](../../.scratch/run-observability/spec.md)、[设计](../../.scratch/run-observability/design.md)与[评审记录](../../.scratch/run-observability/review.md) |
| 0025 | [逐次确认工具操作，用户拒绝后停止本次运行的后续业务写入](../adr/0025-tool-operation-confirmation.md) | 任务 09 后端已实现。工具默认操作及结果规则就近声明、运行内确认与派发，补充 0016、0019、0024。见[规格](../../.scratch/tool-operation-confirmation/spec.md)、[设计](../../.scratch/tool-operation-confirmation/design.md)和[评审记录](../../.scratch/tool-operation-confirmation/review.md) |
| 0026 | [同一笔业务写入跨重试沿用操作标识，用户同意仅对本次调用有效](../adr/0026-write-operation-identity.md) | 任务 09 后端已实现。补充 0005、0024、0025；源端继续负责实际幂等和回执。 |
| 0027 | [提示词资产归入上下文管理，实现文码分离与声明式业务接入](../adr/0027-context-prompt-architecture.md) | 已实现。修订 0012 的段落清单与组织方式，补充 0020、0021、0023、0024。见[规格](../../.scratch/context-prompt-architecture/spec.md)与[评审记录](../../.scratch/context-prompt-architecture/review.md) |
| 0028 | [前端对话模块采用自包含主题组件，向普通用户隐藏工程调试详情](../adr/0028-self-contained-chat-ui-and-user-focused-disclosure.md) | 无工具时的步骤区显示条件由 0033 修订。修订 0007 的运行详情常驻展示约定，补充 0015、0016、0021、0023、0024、0025。见[规格](../../.scratch/chat-assistant-ui/spec.md)、[设计](../../.scratch/chat-assistant-ui/design.md)与[评审记录](../../.scratch/chat-assistant-ui/review.md) |
| 0029 | [应用内建受控外部资源与系统集成运行时底座](../adr/0029-system-integration-runtime.md) | 任务 11 已实现。修订 0011，补充 0016、0021、0024。见[规格](../../.scratch/system-integration-runtime/spec.md)、[设计](../../.scratch/system-integration-runtime/design.md)与[评审记录](../../.scratch/system-integration-runtime/review.md) |
| 0030 | [Agent 模板内置对内 MCP Service 暴露端与同仓协议统一](../adr/0030-embedded-mcp-service.md) | 任务 12 已实现。补充 0002、0003、0010、0024、0025、0026、0029。见[规格](../../.scratch/embedded-mcp-service/spec.md)、[设计](../../.scratch/embedded-mcp-service/design.md)与[评审记录](../../.scratch/embedded-mcp-service/review.md) |
| 0031 | [Agent 数据库归属、启动迁移与轻量身份升级](../adr/0031-project-startup.md) | 已接受，实施与验收进度见[项目启动规格](../../.scratch/project-startup/spec.md)。部分取代 0004、0009、0021，补充 0022。新项目迁移身份与启动方式由 0032 修订 |
| 0032 | [项目环境与单账号数据库](../adr/0032-project-environment.md) | 已实现。新项目默认 PostgreSQL，按应用和环境共用一个账号，范围见[项目环境规格](../../.scratch/project-environment/spec.md) |
| 0033 | [按公开事件恢复思考步骤，按运行选择模型思考模式](../adr/0033-thinking-stream.md) | 原决策修订 0028 的步骤区显示条件，产品要求已调整，见下一行。 |
| 0034 | [后端控制思考，按调用授权展示和限期恢复](../adr/0034-native-thinking-stream.md) | 待评审。[规格](../../.scratch/thinking-stream/spec.md)与[设计](../../.scratch/thinking-stream/design.md)已在本地实施，见[复验记录](../../.scratch/thinking-stream/review.md)。内网路由未实测。 |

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
