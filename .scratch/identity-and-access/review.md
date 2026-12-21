# 评审记录

## 评审摘要

- **正式评审通过**　MVP 任务 05「身份、用户隔离与权限扩展」，结论适用于 `codex/identity-and-access` 的 `55e5831`。
- **增量复审**　常规轮次 2 / 3，未使用追加轮次。
- **未解决阻塞项 0 项**　R01–R08 均已通过复验，待复验 0 项。非阻塞建议 R09 已采纳。
- **必要验收 37 / 37 项通过**　[规格](spec.md#验收清单) 29 / 29，[设计独立检查](design.md#101-独立检查) 8 / 8。本轮复验通过 15 项，沿用首轮通过的 22 项。失败、证据缺口和明确取消均为 0 项。
- **规格已关闭**　2026-12-20，用户确认[人工验证](spec.md#集成验证记录)完成，按要求在合入前关闭规格。合入 `main` 并验证后执行 `/doc-sync identity-and-access`。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| R01 | P0 | 已通过 | A04、I05，[设计 §7.1](design.md#71-复核的范围和时间) 与 [§7.3](design.md#73-两种-sse-与网页处理)。[SSE 入口](../../backend/app/framework/api/events.py#L75)在准入后等待读取会话版本，稍后才[登记订阅](../../backend/app/framework/runtime/events.py#L238)。此间同一登录被拒绝时，[关闭逻辑](../../backend/app/framework/runtime/events.py#L150)只能找到已经登记的订阅。 | 同一后端已对该登录的 `/api/app` 返回 403，拒绝持续有效。放行尚在建立的连接后，默认流和 `live=1` 均发出含历史正文的 `answer.delta`。首次周期复核前，补读只检查了本地结束状态。 | 在 [`UserRuns.revision` 的调用处](../../backend/app/framework/api/events.py#L77)暂停，分别撤销应用和助手准入并等同登录请求返回 403，再恢复两种流。确认登记与首次发送之间能观察到拒绝，正文、预览和就绪帧均为零，连接被拒或安全结束。对照另一登录正常补读。 |
| R02 | P1 | 已通过 | E02、E03、E05、I05、I06，[设计 §7.1](design.md#71-复核的范围和时间) 与 [§8.1](design.md#81-统一判定顺序)。[发送前](../../backend/app/framework/tools/runtime.py#L176)登记了用户许可，[收到结果后](../../backend/app/framework/agentscope/tool_access.py#L82)才登记应用绑定。[复核回调](../../backend/app/framework/agentscope/tool_access.py#L20)又按名称查当前目录，未保留本次调用的原契约。 | 下游等待期间，测试目录已撤销模型对该工具的授权。5 批周期复核均未终止运行。恢复授权后旧结果进入第二次模型请求，运行 `completed`。另测收到结果后同名同版本工具改变参数契约，原运行已判工具不可用，[在用范围复核](../../backend/app/framework/runtime/run_access.py#L95)仍通过。 | 扩展[目录变更用例](../../backend/tests/framework/test_history_access.py#L447)，在 `call_tool` 已发出时撤销 `model_tools`，等目录刷新及周期复核。应在恢复权限前以 `access_revoked` 停止运行和订阅。恢复后释放返回值，核对只调用一次、无后续推理、无迟到值及成功起点。另将原 `id` 契约从整数改为字符串，确认同名新目标不能替代原目标。 |
| R03 | P1 | 已通过 | B05、I08，[设计 §3.2](design.md#32-网页身份变化)。[恢复焦点或可见性](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/frontend/src/framework/chat/ChatProvider.tsx#L53)异步发起 `verify()`，[绘制队列](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/frontend/src/framework/chat/hooks/paint.ts#L20)同时立即刷新，[旧流回调](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/frontend/src/framework/chat/hooks/useSession.ts#L112)仍可更新页面。 | Chromium 中，后台收到的旧预览最初不可见，恢复可见、身份请求尚未返回时出现在页面上，收到 409 才消失。这里检查网页自行复核的等待期，宿主显式调用 `resetChatIdentity()` 的路径另有覆盖。 | 沿用[契约测试](https://github.com/VictorW-peng/agent-service-template/blob/9286aec0dee329b9a275499f37bd67d52b63fb34/frontend/tests/framework/contract.spec.ts)的受控流。隐藏页面后送入带标记的预览，恢复可见或聚焦时暂停 `/api/app`，期间再放行旧帧和请求。确认复核前不显示旧内容，409 后彻底丢弃，同标记成功后才恢复绘制且不重复。 |
| R04 | P1 | 已通过 | E04、I05，[设计 §2.3](design.md#23-配置与装配) 与 §7.1。[请求准入](../../backend/app/framework/api/access.py#L81)、[单次判定](../../backend/app/framework/runtime/access.py#L52)及[整批复核](../../backend/app/framework/runtime/run_access.py#L76)依赖 `asyncio.timeout` 取消任务，采纳返回值前没有核对实际截止时间。 | 设置 20 ms 时限，助手判定同步耗时 65 ms 后返回许可，`/api/app` 仍为 200。回调在取消清理后返回许可时也是 200。对照普通可取消的等待返回 503。运行侧同样能采纳逾期许可。 | 覆盖身份解析、准入、正在使用的范围与历史复核。用单调时钟核对批次总耗时，分别测试阻塞后迟到、取消后迟到、各步单独未超时但整批超时。受理前应 503 且无新运行，运行中应 `access_unavailable` 并关闭相关订阅。服务关闭和主动停止保留原语义。 |
| R05 | P1 | 已通过 | C05、E04、I05、I06，[设计 §7.1](design.md#71-复核的范围和时间) 与 [§8.3](design.md#83-委托和结果可见性)。HTTP 直连的[发送前复核](../../backend/app/framework/agentscope/direct.py#L40)处在[工具计时器](../../backend/app/framework/agentscope/direct.py#L116)内。外层先取消复核时，访问对象没有失效，异常被转为普通工具超时。 | 工具超时 80 ms、授权时限 5 秒，暂停请求钩子的第二次工具核验。下游发送 0 次，工具记为 `error`，模型仍被请求 2 次，运行 `completed`，无权限错误码。 | 用[直连测试入口](../../backend/tests/framework/test_tool_access.py#L26)对照授权等待和真实网络超时。让核验一直无结果，确认不会作为普通工具失败交回模型，核验到期以 `access_unavailable` 停止，无后续推理、成功终稿或起点推进。另验正常网络超时仍按工具规则处理。 |
| R06 | P1 | 已通过 | F05、I07，[设计 §8.4](design.md#84-日志与错误边界) 与 [ADR 0019](../../docs/adr/0019-user-owned-sessions.md)。[回复流](../../backend/app/framework/agentscope/agent.py#L105)向 AgentScope 重新抛出业务异常。[MCP 传输](../../backend/app/framework/tools/mcp_transport.py#L175)在模板转换错误前已由依赖记录响应解析异常。 | 两条路径返回的公开错误均已收敛，日志仍含测试标记。中间件在 `ReplyEnd` 后抛出的异常原文出现在 `as` 堆栈里。Streamable HTTP 返回格式错误的工具响应时，MCP 日志的 `ValidationError.input_value` 含下游原值。 | 分别用带独立标记的业务异常和模拟 MCP 响应复验。捕获 `as`、`mcp` 及根日志的完整格式化输出，含异常链。两处均不得出现标记，仍能识别失败阶段和类别。同步检查错误响应、公开事件与历史。 |
| R07 | P1 | 已通过 | D02、I04，[设计 §6.2](design.md#62-恢复与发送)。部分来源失权后，[读取成功链](../../backend/app/framework/runtime/runs.py#L195)并[重建全部完整轮次](../../backend/app/framework/agentscope/service.py#L102)，首次压缩前未按窗口保留最近可容纳的轮次。 | 受控窗口下连续 6 轮均成功。撤销首轮对象权限后，首次压缩带上 6 轮大段正文，模拟模型以超窗 400 拒绝。SDK 缩短后压缩和推理都成功，但[首次错误](../../backend/app/framework/agentscope/model.py#L242)仍由[执行收尾](../../backend/app/framework/agentscope/service.py#L226)抛出，解释已交付结论的追问最终 `failed`。 | 扩展[压缩用例](../../backend/tests/framework/test_history_access.py#L187)。控制每轮约占窗口 30%，模型拒绝超过窗口的请求。撤权后检查第一次压缩或推理已受预算限制，优先保留最近完整轮次，排除旧摘要与私有值，合法追问成功。无需等待任务 06。 |
| R08 | P1 | 已通过 | C03、I06，[设计 §8.1](design.md#81-统一判定顺序) 与 [§8.2](design.md#82-各入口的实施位置)。[参数绑定](../../backend/app/framework/agentscope/tool_access.py#L36)执行 `apply_defaults()` 后，将变长参数的空占位也当作具名参数交给[工具调用](../../backend/app/framework/agentscope/results.py#L425)。 | 对注册通过、模型只传 `device` 的普通工具，`fn(device, *values)` 多收到名为 `values` 的关键字，函数未执行且工具报错。`fn(device, **fields)` 实收 `{'fields': {}}`。授权判定也见到了这些额外字段。 | 用[本地工具测试入口](../../backend/tests/framework/test_tool_access.py#L64)覆盖模型与 `run.call_local`。对照具名默认值、`*values` 和 `**fields`，检查授权副本与实际调用语义一致，函数各执行一次，不注入变长参数名，普通默认值仍生效。 |
| R09 | P2 | 已采纳 | [设计 §2.2](design.md#22-公开契约)要求 `reuse` 判定原范围能否完整复用。[接入指南](../../docs/business-agent.md#接入已有登录和权限)未说明这个目标。[采用历史](../../backend/app/framework/runtime/run_access.py#L130)及[后续复核](../../backend/app/framework/runtime/run_access.py#L89)均忽略受限来源返回的新 `scope_ref`。 | 在测试适配器中返回不同引用，原模型专用标记仍进入追问请求。引用的含义由业务方定义，仅凭引用变化无法断定授权收窄，故不据此判 D03 失败。 | 建议说明 `Permit()` 代表完整认可原范围，无法覆盖时须拒绝，返回另一个引用不会裁剪已有快照。例子仅放测试，验证完整认可与明确拒绝两条路径。 |

## 评审历史

### 第 1 轮 · 首次评审

**比较基准与交付版本**　2026-12-20，目标 `main`、`origin/main` 与共同祖先均为 `5318624`。按 `git diff main...HEAD` 检查 `codex/identity-and-access` 至 `704881d` 的完整交付，涉及 122 个文件。最后的实现修订为 `6bfeac0`，测试修订为 `958eded`，之后两次提交仅补充验收文档。评审开始时 `git diff HEAD` 和 `git status --short --untracked-files=all` 均为空。`git diff --check main...HEAD` 通过。

**检查范围**　对照[规格](spec.md)、[设计验收矩阵](design.md#92-故事决定与验收对应)、[ADR 0019](../../docs/adr/0019-user-owned-sessions.md) 及其关联决策，从 HTTP、SSE、网页入口追到运行调度、工具发送、模型请求、终态保存、恢复和错误记录。核对 [01 身份](issues/01-identity-and-admission.md)、[02 归属](issues/02-session-ownership-and-execution.md)、[03 撤权与网页](issues/03-revocation-and-viewer-changes.md)、[04 工具委托](issues/04-data-access-and-tool-delegation.md)、[05 历史与重启](issues/05-history-and-restart.md)。按编号去重，规格行为与设计独立检查分列。已有通过记录与本轮反例冲突的项目，以反例为准。

| 范围 | 通过 | 失败及对应问题 |
|---|---|---|
| A 身份与准入 | A01、A02、A03 | A04（R01） |
| B 会话归属与操作 | B01、B02、B03、B04 | B05（R03） |
| C 工具与数据范围 | C01、C02、C04 | C03（R08）、C05（R05） |
| D 历史与恢复起点 | D01、D03、D04 | D02（R07） |
| E 运行与订阅复核 | E01 | E02、E03、E05（R02），E04（R04、R05） |
| F 开发、存储与记录 | F01、F02、F03、F04、F06 | F05（R06） |
| I 独立检查 | I01、I02、I03 | I04（R07）、I05（R01、R02、R04、R05）、I06（R02、R05、R08）、I07（R06）、I08（R03） |

**本轮执行**　Windows，`704881d`，在 `backend/` 复跑下列命令。60 项、50 个子用例通过，1 条 Nacos 依赖弃用警告。上述反例来自补充场景，原有用例均通过。

```powershell
uv run --locked --no-sync python -B -m pytest -p no:cacheprovider -q --tb=short tests/framework/fast/test_run_access.py tests/framework/fast/test_access_policy.py tests/framework/fast/test_imports.py tests/framework/test_access.py tests/framework/test_session_access.py tests/framework/test_revocation.py tests/framework/test_live_stream.py tests/framework/test_history_access.py tests/framework/test_tool_access.py
```

- **后端补充检查**　使用锁定环境、仓库测试身份、临时 SQLite、受控模型与内存传输。R01 在同一 ASGI 应用暂停连接，R02 以 80 ms 周期复核，撤销应用工具授权约 340 ms 后恢复。R04、R05 分开控制授权与工具时限。R06 使用[中间件异常场景](../../backend/tests/framework/test_extensions.py#L153)及真实 MCP 客户端解析模拟响应。R07 控制令牌计数和模型的超窗响应。R08、R09 检查实际工具参数及下一次模型请求。所有标记均为测试数据。
- **网页补充检查**　用 Vite 在内存中构建当前源码，Playwright 驱动 Chromium，控制 SSE 与 `/api/app` 返回顺序。R03 在复核完成前已读到旧预览，不能只检查 409 后的页面终态。

**沿用的实施证据**　未在本轮重跑下列完整套件及外部专项。

- [集成记录](spec.md#集成验证记录)中，`958eded` 完整离线测试 519 项、376 个子用例通过，4 条依赖警告。跳过的 7 项 PostgreSQL 和 1 项 Docker 已另行补验。Docker 仅核对小型镜像交付，未推送。
- [网页记录](issues/03-revocation-and-viewer-changes.md)中，`1db405e` 配合 `dc3fa87` 的测试目录修正，构建通过，契约 26 项、真实后端配合受控模型 37 项通过。核对后续专项至 `01cfba9`，此后前端目录仅调整 Nginx 日志配置。
- [存储记录](issues/05-history-and-restart.md#验证记录)中，SQLite 覆盖 8 个强制重启窗口。`3e1dc9c` 在 PostgreSQL 15.17 同库独立 schema 核对 `0004_run_results` 至 `0005_session_access`，19 项测试和 8 个重启窗口通过。原 schema 已在任务 06 的迁移头，本次证据不覆盖两条迁移合并。组合迁移与 D03、D04、E03 按[任务 06 交接](design.md#63-与任务-06-的交接)由后合入方联验。
- 正式镜像 Compose、真实企业服务和外部模型未执行，未计为本轮通过证据。当前验收使用已约定的双用户测试身份与受控依赖。

**结论与交接**　`704881d` 评审未通过。R01–R08 需要修复并补齐对应回归证据，R09 供接入文档维护者参考。本轮只更新评审记录，保留原工单与规格中的实施记录。

<!-- 实施方在此追加各编号的修复版本、验证结果及待复验状态。设计方按轮次追加复验结论。 -->

### 第 1 轮修复交接 · 2026-12-20

实施方基于 `704881d` 修复，交付 `codex/identity-and-access` 的 `55e5831`。下列结果为开发自测，保留第 1 轮正式结论和验收判定，不增加评审轮次。

| 编号 | 修复版本 | 状态 | 验证方法与结果 |
|---|---|---|---|
| R01 | `9d21acd`、`af3c863` | 待复验 | `test_revocation.py` 在查询版本时令同登录的准入请求返回 403。订阅登记后先复核再交付。应用和助手分别拒绝，默认流与实时流四种组合原先均泄露，修复后均只发关闭帧。同一用户另一登录在拒绝持续时正常补读。 |
| R02 | `9d21acd` | 待复验 | `test_mcp_acceptance.py` 在调用发出前登记原目标及契约。下游挂起时撤销模型权限，周期复核终止运行与订阅。恢复后迟到值未交付，仅调用一次，无第二次推理和成功起点。收到结果后更换同名同版本参数契约也阻断后续推理。传输超时对照通过。 |
| R03 | `3dea149`、`55e5831` | 待复验 | `contract.spec.ts` 和 `reading.spec.ts` 控制可见性、焦点、身份响应和旧帧顺序。核验期冻结新绘制和请求结果，409 清空，同身份成功后恢复且不重复。断流和重置撤回预览，只保留此前已显示的确认部分。快照持续 503、撤权、删除和连续焦点切换均有覆盖。 |
| R04 | `9d21acd`、`af3c863` | 待复验 | `test_access.py`、`fast/test_run_access.py`、`test_business_context.py`、`test_live_stream.py` 验证同步阻塞、吞取消、各步分别未超时但合计逾期、在用与历史范围、会话可见性迟到。提交和重试共用准入截止时间，逾期返回 503，无新运行。运行失效或订阅返回 access_unavailable，停止与关闭回归通过。 |
| R05 | `9d21acd`、`af3c863` | 待复验 | `test_tool_access.py` 对照 80 ms 工具时限、250 ms 授权时限。直连与 MCP 在复核期间暂停传输计时。发送核验无结果时下游零请求，运行以 access_unavailable 失败，无终稿，模型仅调用一次。正常网络超时仍按工具错误处理。 |
| R06 | `9d21acd` | 待复验 | `test_extensions.py`、`test_mcp_transport.py` 复现回复结束后业务异常和 MCP 非法响应的日志标记。修复后 SDK 只收到安全异常，传输日志按调用范围保留阶段和分类。格式化日志、公开错误与历史均无原值。 |
| R07 | `9d21acd` | 待复验 | `test_history_access.py` 六轮长历史撤销首轮对象后，按 SDK 输入计数在首次压缩前裁剪完整旧轮次。原先超窗 400 后追问失败，修复后首个请求已符合预算，最近两轮保留，旧摘要和私有值未带入，追问成功。 |
| R08 | `9d21acd` | 待复验 | `test_tool_access.py` 通过模型及 run.call_local 对照具名默认值、`*args` 与 `**kwargs`。只补具名默认值，无变长参数占位，判定和实际调用一致，各调用一次。 |
| R09 | `9d21acd` | 已采纳 | [接入指南](../../docs/business-agent.md#接入已有登录和权限) 已说明 reuse 认可原范围、缩权须拒绝、改引用不会裁剪快照。沿用 `test_history_access.py` 完整认可和撤权后重建的两条验证路径。 |

**组合验证**　Windows，Python 3.13，Chromium，使用受控模型与测试身份。

- 后端版本 `af3c863`，在 `backend/` 运行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15 --tb=short`。530 项、386 个子用例通过，4 条 Nacos 弃用警告。离线组跳过 7 项 PostgreSQL 和 1 项 Docker。本次未修改迁移、存储结构或镜像交付流程，沿用首轮专项证据，未重跑实库、镜像、外部模型或真实企业依赖。
- 前端版本 `55e5831`，在 `frontend/` 运行 `npm run test:contract`，构建和 34 项契约通过。设置本地端口 19953、19954，执行 `npm run test:e2e -- -g "same viewer|changed login|revoked streaming|hidden tab|shows the first text|pending frame|pending text|old frames"`，真实后端配合 SQLite，12 项通过。仅选关联浏览器场景。构建有大包提示。
- `git diff --check 704881d...55e5831` 通过。开发自审补充了跨步骤核验时限、同用户不同登录、核验期断流回退和共用工具计时逻辑。正式复验由设计方执行。

### 第 2 轮 · 增量复审 · 2026-12-20

**比较基准与交付版本**　目标 `main` 与共同祖先仍为 `5318624`。按 `git diff 704881d 55e5831` 核对 `9d21acd`、`3dea149`、`af3c863`、`55e5831` 四次提交，共 32 个文件。`git diff HEAD` 为空，`git status --short --untracked-files=all` 仅列出本地 `review.md`，已核对上方修复交接。规格、设计、ADR 和工单未变。`git diff --check 704881d HEAD` 通过。

**复验结论**　R01–R08 已通过。按用户要求，测试限于这些问题已有的定向回归用例。下表记录本轮观察，保留首轮问题及实施方交接时的原始状态供追溯。

| 编号 | 关联检查 | 复验结果 |
|---|---|---|
| R01 | A04、I05 | 订阅登记后先查准入再补读。应用与助手准入分别撤销，默认流和实时流四种组合都只返回 `access.closed`，无历史正文、预览或就绪帧。同一用户的另一有效登录可补读。 |
| R02 | E02、E03、E05、I05、I06 | 调用发出前登记原目标和契约。在途撤销模型授权后订阅关闭，运行以 `access_revoked` 结束。恢复授权后放行的旧响应未进入模型或历史，下游只执行一次。主动追问未采用失败起点。同名同版本变更契约也阻止了后续推理。 |
| R03 | B05、I08 | Chromium 中，核验等待期内旧预览和列表响应均未显示。409 清空，同身份成功后仅显示一次。连续聚焦和网络中断时只由最新复核释放结果。断流、重置、撤权和删除均未显示暂缓的内容。 |
| R04 | E04、I05 | 按单调时钟核对整个核验批次。阻塞、取消后返回许可和合计逾期均被拒绝。提交与重试返回 503，未增加运行。在用范围、历史复核及订阅可见性检查迟到时分别终止，不采用旧许可。 |
| R05 | C05、E04、I06 | 发送前核验期间暂停工具计时。80 ms 工具时限与 250 ms 核验时限下，核验超时为 `access_unavailable`，下游零请求、模型一次、无终稿。正常网络超时仍作为工具错误处理。 |
| R06 | F05、I07 | 回复结束后业务异常与 MCP 非法响应的标记均未进入格式化日志、公开结果、事件或历史。日志保留失败阶段及分类。 |
| R07 | D02、I04 | 六轮长历史撤销首轮对象权限后，首次模型请求已满足窗口预算，最近两轮问答完整保留。旧摘要、私有标记和首轮内容未进入新请求或成功状态，追问成功。 |
| R08 | C03、I06 | 模型调用与 `run.call_local` 均只补具名默认值，变长参数保持空元组或空字典。授权参数与实际调用一致，四次调用均按预期执行。 |

**本轮执行**　Windows，`55e5831`。后端在 `backend/` 以 `uv run --locked --no-sync python -B -m pytest -p no:cacheprovider -q --tb=short` 指定下列 12 个节点。12 项、10 个子用例通过，1 条 Nacos 依赖弃用警告。

```text
tests/framework/test_revocation.py::RevocationTests::test_same_login_denial_during_stream_opening_blocks_both_replay_modes
tests/framework/test_mcp_acceptance.py::AcceptanceTests::test_revoked_model_binding_closes_stream_while_mcp_call_is_pending
tests/framework/test_mcp_acceptance.py::AcceptanceTests::test_recheck_after_mcp_result_rejects_same_version_with_changed_contract
tests/framework/fast/test_run_access.py::RunPermissions::test_late_scope_and_reuse_decisions_are_terminal
tests/framework/test_access.py::AccessTests::test_late_login_and_admission_cannot_create_a_run
tests/framework/test_business_context.py::ContextTests::test_admission_and_object_checks_share_the_same_budget
tests/framework/test_live_stream.py::LiveStreamTests::test_late_visibility_check_discards_the_ready_frame
tests/framework/test_tool_access.py::ToolAccessTests::test_http_deadline_distinguishes_authorization_from_network_wait
tests/framework/test_extensions.py::ExtensionTests::test_exception_after_reply_end_keeps_answer_but_fails_the_run
tests/framework/test_mcp_transport.py::test_malformed_tool_response_stays_out_of_logs_and_public_history
tests/framework/test_history_access.py::test_rebuild_fits_complete_recent_turns_before_the_first_request
tests/framework/test_tool_access.py::ToolAccessTests::test_local_tool_variadics_do_not_become_keyword_arguments
```

前端在 `frontend/` 以 Chromium 执行下列命令，R03 的 7 项契约测试全部通过。已清理本轮输出目录。

```powershell
$env:BROWSER_PORT='19865'
& .\node_modules\.bin\playwright.cmd test --config playwright.contract.config.ts tests/framework/contract.spec.ts --grep "viewer verification|only the latest focus check" --output ../.codex-temp/ia05-r2-55e5831 --reporter=list
```

**沿用证据**　首轮 22 项通过结论继续有效。核对实施方在 `af3c863` 的后端离线记录及 `55e5831` 的网页记录，`af3c863` 之后后端没有变更。本轮未扩大测试范围，未重跑全量、真实后端网页、双库重启或镜像专项。任务 06 组合联验仍按[设计 §6.3](design.md#63-与任务-06-的交接)由后合入方负责。

**结论与交接**　首轮未通过的 A04、B05、C03、C05、D02、E02–E05、F05 和 I04–I08 已全部通过。R09 的 `reuse` 返回语义已写入[接入指南](../../docs/business-agent.md#接入已有登录和权限)。`55e5831` 正式评审通过，无待补证据或待复验项。
