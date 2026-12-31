# PR #43 思考流评审交接

## 评审暂停，待人工决策

2026-12-30 · 已核对下方交接的工作区指纹，匹配 `6875a11` 上的未提交交付。相对 main 的共同祖先为 `4e9e579`。第 4 轮对应的代码差异指纹与 `6d013a2..fd203ca` 一致。R16、R17 保留原结论，A29 后置。新交付涉及官方直连、历史字段回传和运行级策略，不能沿用第 4 轮结论。

常规 3 轮和单独授权的第 4 轮均已用完。待用户明确是否追加第 5 轮，建议仅复核 A30–A33、其依赖及受影响回归。实施方已有模拟与实测记录，尚未独立复核。本次仅核对交付与轮次，未审代码、不计轮、不新增问题编号。

## 本轮直连修复待复验

2026-12-30 · [第三次 GitHub 复审](https://github.com/VictorW-peng/agent-service-template/pull/43#pullrequestreview-6556555546)后按[规格](spec.md#验收清单)和[设计](design.md#官方直连与运行级策略)实施。基线 `6875a11`，修复在未提交工作区。运行代码及配置示例差异指纹 `git diff 6875a11 --binary --no-ext-diff -- backend/app backend/.env.example | LC_ALL=C shasum -a 256` 为 `7b85f1fbd9a8e89517688ec73de05f642a95c4de342c3a4a17152a80407e6637`。未改前端、数据库结构或本机配置。上轮 R16、R17 沿用已有结论，A29 按最新复审后置。

### 本地模拟验证

- [x] A30。[配置解析](../../backend/app/framework/agentscope/generation.py)只对精确官方直连推导开关。显式 none 保留旧行为并提示升级。覆盖 fixed、禁用、其他地址、相似主机、重定向和运行时跨协议切换。[原生流测试](../../backend/tests/framework/test_native_stream.py)在上游暂不发送答案时验证获准正文已可读，受限输入无正文。
- [x] A31。[轻量和桥接严格模拟](../../backend/tests/business/test_light_composition.py)按每条消息核对分片拼接、连续追问、重试分支与工具续接。故意删字段、乱序或截断均触发模拟上游 400。覆盖撤权、缓存失效、旧轮压缩、缺字段、预算不足及日志、SDK、摘要、历史隔离。公开工具可展示，受限工具只显示状态。跨轮[协议副本](../../backend/app/framework/agentscope/reasoning.py)仅在成功提交后对同一授权分支可用。
- [x] A32。[业务接口](../../backend/app/extensions.py)支持继承、auto、on、off 和四个档位。核对部署覆盖、并发隔离、工具续接、重新生成、非法回调、客户端注入与独立摘要。见[接入说明](../../docs/business-agent.md)。

### A33 官方直连实测

使用非敏感测试数据。应用通过 TestClient 调用，业务鉴权、台账、桥接对端为本地测试替身，模型为真实 `https://api.deepseek.com` 的 `deepseek-flash`。测试进程不设 `MODEL_THINKING_PARAM`，发送 `thinking.type=enabled`，省略强度，每次请求均携带工具。未改本机显式 none。先用简单问题探查，8 次普通问答中 6 次有正文，另外 2 次没有思考步骤。随后使用需推理的题目实时订阅，以下为后一次数据。

| 入口 | 运行完成 | 模型 HTTP 200 | 历史 assistant 有字段 / 总数 | 首问、两次追问、重新生成的 SSE 正文批次 | 重新读取正文成功 | 受限台账续接 |
|---|---|---|---|---|---|---|
| 轻量 | 5/5 | 7/7 | 16/16 | 3、3、3、2 | 4/4 | 1 次工具，3 段仅状态 |
| 桥接 | 5/5 | 8/8 | 21/21 | 4、3、4、4 | 4/4 | 2 次工具，4 段仅状态 |

- [x] 两个入口的 8 次普通问答均在答案前观察到 `thinking.delta`，完成后重取快照并分页读回。受限查询均完成且无正文增量。字段计数仅代表存在性，精确值由严格模拟检查。原始分块计数未可靠解析传输编码，未用作证据。未做浏览器交互验收。实测后补强了授权时限、出站核对及每轮绑定地址，最终差异用离线测试复验，未重复付费调用。
- [ ] A33 交付尚缺新提交号、PR 回复和复审请求。按用户要求不提交、不推送，不代发评审消息。
- [ ] A29 内网 LiteLLM → vLLM → DeepSeek 的模板、档位和逐跳证据待目标环境验证。官方直连结果不能替代。

### 自审及回归

**Standards**　已调整成功提交至通知订阅之间的缓存发布顺序，限制主机名为 ASCII 精确匹配，复用部署和业务策略的强度映射函数。

**Spec**　已补强协议副本的来源、授权时限和实际出站检查，旧历史按完整轮次分批压缩。补测相似主机、撤权、工具及历史失效场景。缓存预算是本地初值，仍待设计复核。

- [x] 最终关联集包含 `test_native_stream`、`test_light_composition`、`test_context_window`、`fast/test_environment`、`test_timeouts`、`test_thinking`，228 通过，另 20 个子用例通过。模板发布测试 7 通过。测试宿主 `tsc --noEmit` 通过。
- [ ] 全量离线首跑 2022 通过、51 跳过、15 失败、7 错误。两个回环超时用例暴露了过早固定地址的问题，修复后在最终关联集通过。另 4 个 `test_local_skills.py` 失败在未改的 `6875a11` 临时副本复现。`test_service.py` 的 9 个失败、7 个错误涉及 Linux 生命周期脚本及 flock，当前 macOS 未通过。未将局部复验记作全量通过。

## 第 4 轮 · 代码评审通过，验收待完成

2026-12-30，用户授权追加第 4 轮（常规 3/3 轮已用完）。[上轮复审意见](https://github.com/VictorW-peng/agent-service-template/pull/43#pullrequestreview-6552979073) 只要求修复 R16、R17；本轮只复核这两项、修复差异和受影响回归；上轮复审已说明前轮其他讨论项暂不作为本 PR 的合入条件。比较基准为 `6d013a2` 加已合入的 `main@4e9e579`（共同祖先 `4fe19e5`），合并与修复均未提交。按上轮同一算法重算 `git diff --binary --no-ext-diff 6d013a2 -- backend frontend-module test-host | LC_ALL=C shasum -a 256` 为 `ad8b9321eaf43ad1cd9581e7792b2fbb1c2ae1d03f1043547cff41fcaf8191c4`，与实施方记录一致；`git diff HEAD --check` 通过，未解决冲突为零。无未解决阻塞项。代码评审通过，验收待完成：仅 A29 缺目标链路证据。下一步在目标 LiteLLM → vLLM → DeepSeek 链路补齐该证据后请求最终确认，无需再改代码。尚未向 GitHub 发起复审。

### R16、R17 本地修复待复验

### R16 · P0 · 已通过

- [x] A27。冲突涉及 API 的 app、runs，前端 core/api.ts 和两份现行文档。已逐项合并，Git 未解决项为零。先复现 `Unapproved migration head`，按 [protocol_v1](../../backend/app/framework/db/protocol_v1/README.md) 在一次性 PostgreSQL 17.12 空库事务内重放并回滚。0010 的 126 个对象保留，0011 实测 147 个对象。同步结构、[启动路径](../../backend/startup.json)和[审阅 SQL](../../backend/app/framework/db/protocol_v1/review.sql)。[清单测试](../../backend/tests/framework/test_store_migrations.py)覆盖框架、轻量组合和未审批头拒绝。
- [x] 实库共 10 个不同用例通过。[启动测试](../../backend/tests/framework/test_startup_postgres.py)对空库、已登记 0009 和 0010 分别执行迁移、重复迁移、运行身份校验、两次应用启动和探活。两个升级起点均复核历史问题。另测未登记对象、只读复核、角色分离、生产运行准入、并发恢复与结构漂移、扩展兼容。[存储测试](../../backend/tests/framework/test_store_postgres.py)在从 0010 升级的库验证思考段写入、重连分页、过期与清理。缺序列权限或多授正文 UPDATE 均拒绝。

本轮复验：复核 0011 的结构清单、`startup.json` 的 empty／0009／0010 → 0011 路径和 `review.sql` 增量授权，并重跑 `test_store_migrations` 的清单与未审批头拒绝用例。另用一次性 PostgreSQL 16.15（127.0.0.1 独占库）：在逐例重建的空库上重跑 9 项——`test_thinking_startup_paths` 的 empty、0009、0010 三个起点，未登记对象、只读复核、角色分离、生产运行准入、并发恢复、扩展兼容；再从 0010 升级到 0011 的库上重跑 `test_store_postgres` 的思考段写入／分页／过期清理和迁移后约束两项。合计 11 项通过。记录中 PostgreSQL 17.12 的 10 项仍属实施方证据；两个环境分开列。

### R17 · P1 · 已通过（模拟验证）

- [x] A28 模拟上游。修复前普通问答在两种台账组合下均失败。修复后[三组对照](../../backend/tests/business/test_light_composition.py)均通过首问、两次追问和重新生成。每次等待 SSE 首片到达后才放行上游后续内容，核对会话快照与正文分页，无额外台账查询。模拟服务端声明开关路径并配置 `reasoning_effort=medium`，请求端无调参。
- [x] [工具续接](../../backend/tests/framework/test_public_outline.py)在无绑定及挂载台账分派器时，分别验证两次公开工具前后的三段首片、进度顺序、恢复及追问。工具实参被改写后仅保留已获准的前段。台账专用要求、模型投影、隐藏结果、私有知识、未知绑定、系统提示或工具定义改写、最终请求不符时不交付相应正文。
- [x] [授权与历史](../../backend/tests/framework/test_native_stream.py)覆盖跨调用证明失效、关思考时生成的私有历史、相关材料与派生内容退出后重新核验、跨用户拒读、策略收紧与过期。浏览器用例覆盖旧缓存和分页跨期。
- [ ] 目标 LiteLLM → vLLM → DeepSeek 未实测。本机配置指向直连，本轮也未调用直连模型。默认开启、均衡档位实际生效和独立推理字段仍缺目标链路证据。此项是 R17 的验收范围（A29）。

本轮复验：重跑上列 5 个文件 119 项、27 个子用例，通过；`cd test-host && npm run build`（含类型检查）通过；`npx playwright test --config playwright.contract.config.ts tests/framework/contract.spec.ts --grep thinking` 19 项通过。复核 `reviewed_dispatch` 的源码版本绑定、`public_messages` 的系统提示／工具定义／工具实参比对、每次模型调用证明的替换与回收，以及 `native_withheld` 与 `private_sources_in_input` 的受限材料判断；未发现新的阻塞问题。仅 A29（目标 LiteLLM → vLLM → DeepSeek 的默认开启、均衡强度和独立推理字段实测）仍待补证据。前轮已通过项不重开。

### 实施方本轮回归范围

- 后端关联测试通过 119 项、27 个子用例。覆盖 test_store_migrations、test_native_stream、test_public_outline、test_light_composition、test_committed_stream。仓库模板测试 7 项通过。
- 前端类型检查及构建通过。浏览器合同首轮 112 项通过，2 项因模拟应用信息缺少 #44 要求的 `model_configured` 而禁用按钮。补齐测试数据后，定向复测这 2 项均通过。
- macOS 完整离线后端测试首轮 1964 项通过、51 项跳过、10 项失败、7 个错误。并发预算用例的 hang 分支首轮未读到 token 数，单独重跑该组 3 项通过。其余 9 项失败和 7 个错误来自 test_service.py，脚本要求 Linux 和 flock。未在支持平台验证全套通过。

## 前轮评审记录

[GitHub 评审原文](https://github.com/VictorW-peng/agent-service-template/pull/43#pullrequestreview-6539031388) · VictorW-peng · 2026-12-29T02:07:49Z · `bfd8faf9c147eb2ef2ca190c32f243035c4e9486` · CHANGES_REQUESTED

## 第 3 轮 · 代码评审通过，验收待完成

2026-12-29，常规第 3/3 轮。目标 origin/main（4e9e579），共同祖先 4fe19e5，HEAD 仍为 bfd8faf。按第 2 轮算法复算工作区 SHA-256 为 `efec9bb89e581c3516deef6c4ff4c0ef82b256bde270303428edd4375b675bdb`，与[修复证据](#第-2-轮修复证据)一致。两版均未提交，按上轮记录和本地文件增量复核。git diff HEAD --check 通过。复用实施方同版本的 109 项后端、12 个子用例及 19 项浏览器用例结果，本轮未重跑。

- [x] R03 已通过。核对 bootstrap 注入、policy_stamp、读取证明及重启测试。显式规则与工具声明都按编译后的本地规则计算，旧证明失效，未改对照保留。详情、快照、分页、补读和预取发前均有断言。应用级失效可能同时隐藏无关旧段。
- [x] R15 已通过。核对分页跨期后原段清空及后续运行检查、remaining_ms 传递、单调时钟与定时清理。4 个 thinking expiry 用例覆盖原反例、慢时钟、已发布缓存、摘录及展开历史。旧服务缺少剩余时间时仍依赖客户端时钟，SSE 从收帧开始计时，传输延迟未在目标环境量测。

无未解决阻塞项，R14 保留为 P2。代码评审结束。仅 A04、A06、A12 已勾选。A01–A03、A05、A07–A11、A13–A26 按[工单 08](issues/08-gateway-and-upgrade-verification.md#验证记录)补齐真实网关与直连、权限与多页故障、工具及恢复、目标宿主、双库容量与清理、备份和升级回退、支持平台完整离线等证据。ADR 0032 仍为提案。仅补证据不计轮，正式评审尚未通过。

## 第 2 轮 · 评审未通过

2026-12-29。第 1 轮为下附 PR #43 正式评审，开发自审不计轮。目标 origin/main（4e9e579），共同祖先 4fe19e5。交付为 bfd8faf 加本地修改和未跟踪文件。backend、frontend-module、test-host 改动按路径排序，逐项拼接路径、NUL 和文件内容（删除为空），SHA-256 为 `58b33b90b34ffc02e1b4746bfa906f378110f0fc26ea0b812305627efb041877`。未验证与目标分支新增提交的合并结果。

因规格替换及主路径重写，按完整范围复审。下表“已通过”仅指原缺陷在本版代码及现有受控证据中已解决。复核了出站请求与工具许可、历史重建、写队列与补读、双库迁移、前端恢复与折叠。复用下列关联测试记录，本轮另做策略和分页反例，git diff HEAD --check 通过。

### R03 · P0 · 待复验 · 09、11 · A02、A22

[设计 §1](design.md#撤权和异常的交付边界)要求读取时按当前策略重验。原跨轮 error_code 路径已有修复，但 [policy_stamp](../../backend/app/framework/agentscope/outline.py#L25) 未纳入工具结果公开规则。固定应用、模板和工具版本，保留 read_marker 的审核声明，从无规则改为 ToolResultRule(model=双参数选择器, public=None)。本轮调用 compile_tool_results 和 approved_tool 得到 True → False，两次策略摘要仍为同一个 81cc8ff1…，用旧 bind 证明调用 [status](../../backend/app/framework/db/thinking.py#L38) 仍返回 available。涉及该工具的旧段可经分页和 SSE 补读继续披露。已有测试直接替换策略字符串，未覆盖真实配置生成。

- [x] 保持版本不变，先用公开工具落段，改为隐藏后重启，验证旧段快照、分页、补读和预取发前检查均拒读。覆盖显式配置与工具声明默认规则，保留未改策略的可读对照。

### R15 · P1 · 待复验 · 12 · A22、A25

[设计 §5](design.md#期限与删除)要求按服务端剩余期限清缓存。[restoreThinking](../../frontend-module/core/thinking.ts#L53) 在分页中到期时返回临时对象，[调用方](../../frontend-module/core/hooks/useSession.ts#L75) 忽略返回值并发布原快照。本轮用 TypeScript 转译实际模块，模拟 through=2、到期 200、两页分别在 100 和 201 返回。函数返回 expired，原段仍为 available、through=2、text=第一页。组件的本地时间判断能遮挡文字，未同步清除缓存。另见 [ThinkingStep](../../frontend-module/components/ThinkingTrace.tsx#L77) 和 useSession 均直接比较客户端 Date.now()，客户端时钟落后时已打开的静态历史可超过服务端期限继续显示。

- [x] 分页跨期时在发布前清掉该段文字和批数、标过期并继续检查剩余运行。用可控时间验证第二页跨期、浏览器慢五分钟和已展开历史无后续事件三种情况，核对页面、摘录和内存状态。

### 第 2 轮修复证据

2026-12-29，实施方本地回归，待设计方复验。修复基于 `bfd8faf`，未暂存、未提交、未推送。按本轮同一算法计算 backend、frontend-module、test-host 共 59 个差异路径，SHA-256 为 `efec9bb89e581c3516deef6c4ff4c0ef82b256bde270303428edd4375b675bdb`。上方复现描述保留第 2 轮发现，勾选仅表示对应本地验证已完成。

- **R03**　[重启回归](../../backend/tests/framework/test_native_stream.py) `test_restart_rechecks_effective_tool_visibility` 修复前两种隐藏配置均读到旧段，对照组通过。启动后策略摘要和实时许可共用编译后的工具结果规则。显式映射和工具声明均会使应用级旧证明失效，规则未变且仍公开的对照组可读。重启后检查运行详情、会话快照、正文分页、SSE 补读及已预取批次发前复核，三组通过。该策略按应用收紧，可能一并隐藏未使用该工具的旧段。
- **R15**　[浏览器回归](../../test-host/tests/framework/contract.spec.ts) 的 4 个 `thinking expiry` 用例修复前均失败，修复后通过。100、201 两次取页面对期限 200，原段正文清空、批数归零、标为过期，后续运行继续检查。慢五分钟时按服务端 `remaining_ms` 换算为本地单调时钟期限，快照和分页从发请求时计时，流式帧从收到时计时。无新事件时，验证已发布及当前缓存、折叠摘录、展开历史和翻页不续期。旧服务仅有 `expires_at` 时仍依赖客户端时钟。
- **本机受控验证**　macOS，SQLite 临时库和模拟上游。在 `backend/` 运行 `.venv/bin/python -m pytest -q -n 2 tests/framework/test_native_stream.py tests/framework/test_public_outline.py tests/framework/test_thinking.py tests/framework/test_committed_stream.py`，109 项、12 个子用例通过。覆盖 1 天和 30 天期限，核对剩余 1 毫秒和到期边界。在 `test-host/` 运行 `npm run test:contract -- --grep thinking`，导入边界、TypeScript、构建及 19 项 Playwright 用例通过。未在真实网关或目标宿主复测。

### 后续交接

仅剩 1 轮常规代码复审。R03、R15 已补修复版本和关联回归，待设计方复验。R14 不阻塞。规格目前仅 A04、A06、A12 勾选，其余 A01–A03、A05、A07–A11、A13–A26 仍缺部分证据，详见[工单 08](issues/08-gateway-and-upgrade-verification.md#验证记录)。真实双路由、两页撤权、故障恢复、目标宿主、双库容量、备份与升级回退、支持平台全量离线仍待补齐。ADR 0032 仍为提案。

## 复验记录

2026-12-29 根据修订[规格](spec.md)与[设计](design.md)在 `bfd8faf` 上本地实施。无新提交、未推送。以下证据由实施方提供，状态已按第 3 轮复验更新。R14 是文档建议。下表为本地交接记录，原文附后。实施方按行补提交、环境、用例和结果后标“待复验”，设计方复验后标“已通过”或“重新打开”。模拟、实机、未执行分列，缺环境写入[工单 08](issues/08-gateway-and-upgrade-verification.md)。

| 编号 | 工单 | 验收 | 状态 | 修复提交与证据 |
| --- | --- | --- | --- | --- |
| R01 | 09 | A01、A17 | 已通过 | 实际许可、同值工具结果、历史追问的公共和限权对照见 test_native_stream、test_public_outline |
| R02 | 09 | A01 | 已通过 | 调试计数与私有注入标记检查通过。部署后台日志待实机检查 |
| R03 | 09、11、12 | A02、A22 | 已通过 | 见[第 2 轮修复证据](#第-2-轮修复证据)，新增两种有效规则重启拒读和未变对照。两页故障矩阵待补 |
| R04 | 09、11 | A07 | 已通过 | 首批受阻时异常、取消、超时、撤权和停止均未迟发。另测已提交前缀新旧订阅隔离 |
| R05 | 10 | A05 | 已通过 | 独立清单有效时保留末轮问题、回答、终稿，无效清单剔除。真实窗口未测 |
| R06 | 10 | A14、A15 | 已通过 | 省略 kind 的唯一发现及移除新版证明后的工具历史重证。公共与受限对照通过 |
| R07 | 11、12 | A04、A12 | 已通过 | 两种推理字段分别暂停至 HTTP 收到增量。覆盖两段、过渡正文、空白与同帧 |
| R08 | 11 | A07、A23 | 已通过 | 延迟高水位期间并发通知，思考起止与回答的已提交序号连续且无重复 |
| R09 | 11 | A06、A23 | 已通过 | 1 MiB 中文堵写后跨块、批次分页重建、丢回执幂等和双预算通过 |
| R10 | 12 | A23 | 已通过 | 四轮 1 MiB 元数据模拟，第五轮首片先到，展开历史按页取回。真实长会话待验 |
| R11 | 12 | A09 | 已通过 | 独立页、面板、抽屉、悬浮窗开合历史列表均未替换订阅 |
| R12 | 10、12 | A03、A10 | 已通过 | 移除三模式与客户端控制。缺省、固定模板、强度、422、重试、旧偏好模拟通过。真实网关待验 |
| R13 | 12 | A08、A21 | 已通过 | 手动折叠、续段、确认、键盘、回看和过期的浏览器用例通过，目标宿主待验 |
| R14 | 08 | A26 | P2 保留 | 同步配置、迁移、原型和文档。ADR 0032 仍为提案，部署及回退待验 |
| R15 | 12 | A22、A25 | 已通过 | 见[第 2 轮修复证据](#第-2-轮修复证据)，分页跨期、慢时钟、无事件清缓存通过 |

### 本地验证范围

- 修复版本为当前未提交工作区。测试使用合成输入和受控 HTTP 上游，未访问真实模型。部署缺口与[手动测试步骤](issues/08-gateway-and-upgrade-verification.md#本机手动复验)单列。
- 在 `backend/` 用 pytest 运行 `test_native_stream`、`test_thinking`、`test_public_outline`、`test_local_preview`、`test_committed_stream`、`test_sqlite_storage`，116 项和 27 个子测试通过。
- `test-host/` 的 `npm run test:contract` 包含导入约束、TypeScript、构建及 106 项浏览器用例，全部通过。
- 本机隔离 PostgreSQL 仅开放私有 Unix 套接字，先跑 `app.migrate`，再用 unittest 运行 `test_store_postgres`、`test_observation_postgres`、`test_business_database`、`test_storage_startup`，35 项通过。迁移中的 JSON 文字参数解析问题已用 jsonb_build_object 修复。测试库已关闭并清理。
- 完整离线结果见 [08](issues/08-gateway-and-upgrade-verification.md#验证记录)。以上结果不代替网关、生产容量、升级回退或正式评审。

## Standards

开发自审对照 `dce2c2c`。以下是静态自审发现和随后本地改动，仍需独立复验。

1. R03、ADR 0019 的运行级读取复核有缺口。分页等待准入后、另一登录的 SSE 预取批次可能交付过期或已撤权文字。修复后发前共用 `thinking_status` 并检查连接及运行状态。
2. 来源证明曾只校验版本前缀。现绑定最终请求摘要、策略版本、会话、运行、回复与段号，快照、补读和分页按当前策略核验。
3. 判断性建议为到期段先停止接收，再检查批号。已调整顺序，避免下一片误报断序。

## Spec

1. P0　设计第 1 节要求按当前策略重验来源。原读取可能在权限等待期间继续返回旧页。补充了失效证明、变更策略和撤权对照，失效页无正文。
2. P0　设计第 1 节要求旧订阅不得迟发。原运行异常只关闭写队列。现同步封闭旧订阅上的该运行，预取批次清空文字，普通停止后独立授权的新查询可取先前提交的前缀。
3. P1　规格 A14 要求从清单和调用配对重证旧公开工具。现检查实际工具来源、许可、调用 ID、历史观察和完整结果。缺证时仍降级。
4. P2　规格要求超长运行到期后停止写入。现有段过期后不再检查后续批号或写入新片。

规范轴 3 项（含 1 条建议），最严重为撤权与读取之间的竞态。规格轴 4 项，最严重为 P0 的来源复核和旧订阅迟发。

---

## 请求修改 · 思考流的目标与交付范围

当前版本 `bfd8faf` 暂缓合入。请先在本 PR 补充修订后的设计和验收方案，再完成实现和回归。下列第一部分是本轮讨论后调整的产品要求，第二部分是现有实现的缺陷。具体技术方案请由作者提出并说明取舍。

### 一、调整后的要求

1. **后端统一控制思考模式。** 目标部署默认开启，采用均衡的默认思考强度。移除用户开关、偏好存储以及提问和重试时由客户端指定思考模式或强度的能力。请说明目标模型、模板与网关如何实现并验证这一默认值，包括不支持强度调节时的行为。
2. **内网正式环境支持原生流式展示。** 目标体验与 DeepSeek 网页端类似。通过 LiteLLM → vLLM 接入时，获准的业务调用收到首个独立推理增量就展示，随后连续追加。覆盖首问、连续追问、重新生成、工具调用前后及同一响应的多段思考。每段可独立折叠，工具进度、确认和正式回答保持分离。当前 [bootstrap.py L199](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/bootstrap.py#L199) 和 [model.py L104](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/agentscope/model.py#L104) 将原文预览限定在本机官方直连。请验证实际网关返回的 `reasoning_content` 或 `reasoning` 与正文分离。不能用额外提示词生成的四行 `[思路]` 代替原生增量。没有推理信号时不补造内容或耗时。
3. **按每次模型调用判断可见性。** 输入含隐藏工具结果、受限知识、私有业务数据或来源无法核实时，该段只显示真实状态和可得耗时，不展示或存入可回看的思考正文。工具返回和追问后重新判断。已有工具和确认的可见范围保持不变。撤权后停止交付并清除相应缓存。思考原文不得进入调试日志、复制的正式回答、跨轮模型输入或历史摘要。
4. **获准展示的思考正文需要持久化。** 默认保留 **30 天**，部署可配置。运行中刷新或断线重连，能完整恢复已持久化的部分并接续后续增量，保持顺序、去重、不重复执行模型或工具。过期后保留步骤状态与耗时，明确提示正文已过期。删除会话时清理关联内容。

   请给出容量估算和验证方法，说明长推理及高并发下的写入量、历史会话读取成本、异常中断与恢复、过期清理、读取授权和 SDK 私有副本如何处理。尤其关注 [store.py L337](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/db/store.py#L337) 当前会话快照读取全部事件的成本。存储介质、数据结构和写入策略由作者设计。

### 二、当前版本的阻塞问题与回归场景

请优先处理 R01–R04。其余按新设计逐项核对。若旧路径被移除，请给出替代行为和回归证据，无需为了修复旧逻辑保留已取消的功能。

| 编号 | 触发条件、实际影响与复验要求 |
|---|---|
| R01 | [outline.py L117](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/agentscope/outline.py#L117) 已审核工具本次只获 `Permit(scope_ref=...)`，返回后及追问仍请求并发布自由说明。请对照公共与受限授权，受限材料仍在输入时只保留状态和耗时。 |
| R02 | [model.py L67](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/agentscope/model.py#L67) 本地请求调试下，`authorize_data` 后通过 `update_prompt(data=...)` 注入的受限字段出现在标准输出。请验证私有上下文不进调试消息或日志。 |
| R03 | [useSession.ts L61](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/frontend-module/core/hooks/useSession.ts#L61) 第一轮断线期间撤权，另一页已发起第二轮。重连收到第一轮撤权状态后，本页仍可重新打开缓存原文。请覆盖第二轮进行中和已完成两种情况。 |
| R04 | [events.py L225](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/runtime/events.py#L225) 开始事件写入阻塞时执行器抛错，排空公开写入期间仍会发送待发预览。请覆盖失败和超时，确保停止交付后不再发送暂存原文。 |
| R05 | [runs.py L253](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/runtime/runs.py#L253) 旧摘要触发历史重建时，即使独立授权清单有效且无需重新授权，最后一轮结构化终稿、问题和正文也会一起丢失。请保留可复用的已交付结果并排除不可信摘要。 |
| R06 | [outline.py L86](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/agentscope/outline.py#L86) 已审核公开工具在合法省略 `kind` 的唯一匹配发现流程中，或在旧版关闭思考时调用后，后续追问失去说明资格。请验证可核实的公开工具历史不会阻断后续原生展示。 |
| R07 | [events.py L268](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/agentscope/events.py#L268) 同一响应中“推理 → 过渡正文 → 再次推理 → 最终正文”只显示第一段预览。请验证两段均能在对应正文前实时阅读，分别编号。 |
| R08 | [events.py L352](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/runtime/events.py#L352) 在订阅就绪后发起追问，延迟读取最新游标时，可能出现 `thinking.finished → answer.delta → thinking.preview`。请验证历史补读与实时推送同时到达时，同一思考段的增量先于结束事件和后续正文。 |
| R09 | [local_preview.py L106](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/backend/app/framework/runtime/local_preview.py#L106) 前一块占满 128 帧后，新块丢失开头，队列恢复后尾片以 `n=1` 无提示送出。请验证跨块超限不会把残缺内容当作完整前缀。 |
| R10 | [localPreview.ts L135](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/frontend-module/core/localPreview.ts#L135) 断线期间结束的运行仅靠快照恢复后仍占用活动配额。四轮各 1 MiB 后第五轮首片即被截断。请验证快照恢复后已结束的运行不会继续挤占新一轮的活动配额。 |
| R11 | [useSession.ts L175](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/frontend-module/core/hooks/useSession.ts#L175) 嵌入端仅开合历史列表就可能重建订阅，导致本轮后续预览中断。请在面板、抽屉和悬浮窗验证不切换会话时增量连续。 |
| R12 | [api.ts L211](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/frontend-module/core/api.ts#L211) 等待订阅就绪时切换开关会改变已点击的重试请求。移除用户选择后，请验证提问、重试和工具续接均遵循后端配置，旧偏好不再生效。 |
| R13 | [StepTrace.tsx L172](https://github.com/VictorW-peng/agent-service-template/blob/bfd8faf9c147eb2ef2ca190c32f243035c4e9486/frontend-module/components/StepTrace.tsx#L172) 预查时手动收起，首个思考块开始后会自动重开。预览与公开说明同块到达时内外标题也会冲突。请验证手动选择优先及活动阶段标题一致。 |

R14 为非阻塞的文档建议。请在修订设计时对齐规格、ADR 0031、现行文档与验收口径，区分已实现和已实测的部署能力。

### 三、复验与交付

- 本轮 Windows 离线复测 `test_public_outline.py`、`test_local_preview.py` 共 62 项通过。上表 R11、R13 来自静态路径检查，其他 11 项用受控模型、内存替身或前端状态模块复现，尚未在真实内网端点验证。
- 原规格仍未勾选 A03、A05、A10、A18、A19、A22、A23。请按新目标调整对应验收项，补充目标内网链路、工具续接、受限调用、刷新重连、容量与过期清理、升级回退等证据。缺少环境的项目请单列，模拟结果与真实联调分别记录。
- PR 描述中的全量 Python 测试有 9 项失败、7 项错误，作者已说明与在 macOS 运行 Linux 生命周期用例有关。请在支持的平台补齐拟合入版本的完整离线通过记录。修订后请按编号说明处理结果、对应提交和测试证据，再请求复审。
