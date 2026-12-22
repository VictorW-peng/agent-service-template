# 08: 真实 MCP 跨端联调

Status: done

Blocked by: 04 MCP 审计与跨服务关联、获准服务具备 MCP-05 受保护调用和 MCP-06 关联能力

## 交付目标

Agent 与 MCP 接入人员能从一次真实调用在两端找到同一笔操作，区分重复请求、权限拒绝和回执超时，确认追踪字段没有改变授权或泄露受限信息。

## 分工与接口

08 实施者负责 JOINT-01.4 中任务 08 的关联与审计。先记录实际部署的 Agent 与 MCP 版本、工具原名、来源及服务版本，确认委托验证和调用观测已启用。父仓固定版本与本机源码均不能证明现场能力。用获准测试身份调用公开工具和受保护只读工具。

本单不依赖 07。D03 仅作对照。未部署或缺少获准服务时 J01 保持未勾选并说明缺口。J01 通过仅证明本单范围。平台整项还需两种身份、空集、部分数据、权限变化和错误输入的源端、MCP、模型与公开详情对照，另行验收。

**规格依据**　[故事 18、23、25、28、30](../spec.md#user-stories) · [决策 1](../spec.md#1-模板自动采集普通用户沿用原有入口) · [决策 4](../spec.md#4-独立工具审计与故障处理) · [决策 5](../spec.md#5-追溯实际使用的资源) · [决策 6](../spec.md#6-跨服务关联) · [真实 MCP 跨端联调](../spec.md#真实-mcp-跨端联调单列)

**设计依据**　[3.1 标识和可见范围](../design.md#31-标识和可见范围) · [6.3 MCP 单次调用契约](../design.md#63-mcp-单次调用契约) · [7 从既有入口验证行为](../design.md#7-从既有入口验证行为) · [8 内部约束与实施顺序](../design.md#8-内部约束与实施顺序)

## 验收

本单汇总 J01。记录双方实际版本、联调环境、请求对照、异常结果和未验证的服务端能力，注明与 JOINT-01.4 整体验收的范围差异。

- [x] **J01 · 真实请求关联**　从现有接口触发同名工具重复与并发调用，以 `run_id`、`invocation_id` 逐笔配对服务端 `request_id`。记录服务、版本、工具原名及接入来源。核对成功回执实际约定的元数据字段或别名和失败回执的 `app/tool_error`，缺失留空，不用 HTTP 请求号补值。
- [x] **J01 · 权限与隔离**　公开调用仅附追踪字段，受保护调用核对最终 `app/delegation` 被 MCP-05 正确识别。Agent 拦截时工具实收为零，MCP 收到后拒绝时有独立请求号。按两端记录分别核对本地授权、派发、返回错误分类及源端执行状态。追踪不授予权限，复用客户端无委托残留。
- [x] **J01 · 超时与脱敏**　对照两端记录和源端计数，区分无回执超时与收到标准超时错误。前者保留待核实状态，后者只记录实际返回的原因和执行证据，均不重放。核对日志、审计和用户输出，留存脱敏样例，不附凭据、原始参数、业务正文或完整回执。

## 验证记录

### 本地设备示例联合验收

2026-12-22，Windows，双方 Python 3.13.9。经用户授权，在本机回环地址启动独立的真实 MCP 服务。7 次运行产生 11 条 Agent 工具审计、10 次 MCP 实收、9 份 Agent 收到的回执和 7 次模拟设备源访问。[验收脚本](../../../scripts/joint_mcp/check.py)返回 `J01 PASS`。

| 参与端 | 实际版本和联调方式 |
| --- | --- |
| Agent | `8419188`，模板 `0.2.0`，MCP SDK `2.3.0`。鉴权模式 `required`，临时 SQLite，固定模型回复。通过 TestClient 调用 `POST /api/runs`，由业务回调执行 `run.call_mcp`。静态绑定 `equipment`，来源 `business / static`，Agent 绑定版本为空。 |
| MCP | `mcp-service-template` 的 `c79ff6f`，模板 `0.2.0`，MCP SDK `1.30.0`。从提交内容派生设备示例，软件版本 `1.0.0`，实际工具审计中服务为 `equipment`、定义版本为 `1.4`。经 Streamable HTTP 调用原有只读工具 `status`、`alarms`，临时注册只读 `public_info` 对照公开调用。 |
| 设备源 | 沿用示例 HTTP 模拟源，入口按调用号累计请求并记录关联标识。仅在此处控制完成次序和响应延迟。没有访问真实设备、外部模型、Nacos 或现有数据库。 |

下表保留标识前八位。比对使用完整标识，按 `run_id`、`invocation_id` 关联出站帧、Agent 审计、MCP 开始及结束事件和源端记录。表中请求号取自 MCP 端，最后一行 Agent 未收到该号。

| 场景 | 工具原名 | run_id | invocation_id | MCP request_id | Agent 结果 | MCP 状态 / 执行证据 | 源端次数 |
| --- | --- | --- | --- | --- | --- | --- | ---: |
| 串行 | `public_info` | `c62de9cd` | `2c0cc510` | `046eabcd` | success | success / completed | 0 |
| 串行 | `status` | `c62de9cd` | `7e1e33d7` | `4d128e9b` | success | success / completed | 1 |
| 串行 | `alarms` | `c62de9cd` | `d883a552` | `23a5f348` | success | success / completed | 1 |
| 串行 | `public_info` | `c62de9cd` | `bb467f46` | `a3317acd` | success | success / completed | 0 |
| 并发 | `alarms` | `1832441d` | `4214034f` | `8346de4f` | success | success / completed | 1 |
| 并发 | `alarms` | `1832441d` | `9a7f3a3f` | `0c5f39a7` | success | success / completed | 1 |
| 受限用户获准 | `alarms` | `3f86f097` | `c7a87029` | `41d80e0c` | success | success / completed | 1 |
| Agent 拒绝 | `alarms` | `c339f952` | `132d4d16` | — | not_executed | — | 0 |
| MCP 拒绝 | `alarms` | `e99b1303` | `95bd3e2a` | `d0371af7` | failed | rejected / not_sent | 0 |
| 依赖超时 | `alarms` | `b6776a47` | `580c623a` | `17e3ddd6` | failed | timeout / unknown | 1 |
| Agent 超时 | `alarms` | `1b10e441` | `f61e65f5` | `acbb4387` | unknown | success / completed | 1 |

**关联与复用。** 四次串行调用复用同一 HTTP 客户端。公开查询在受保护查询前后各一次，`params._meta` 的应用字段都只有 `app/run_id`、`app/invocation_id`。受保护调用逐次轮换委托，出站的 `app/delegation` 与最后一次授权一致，MCP 认证均通过。未见旧委托键、请求头携带委托或本次标识，握手及列举未带应用元数据。同名并发使用不同客户端，源端先收到 `4214034f`，后收到 `9a7f3a3f`，MCP 逆序完成。7 份成功回执的 `structuredContent.result_meta.request_id` 逐笔匹配。10 个服务端工具请求号互不重复，均与对应 HTTP 请求号不同。

**授权。** 两个临时身份使用相同的只读操作权限，设备范围不同。受限身份在范围内成功，在另一身份可读的设备上被 MCP 拒绝。追踪字段没有扩大权限。Agent 本地拦截为 `denied / not_sent / not_executed`，无 MCP 请求号。其余 10 次均为 `allowed / dispatched`。其中 MCP 拒绝的一笔有独立请求号，`_meta["app/tool_error"]` 返回 `ACCESS_DENIED / not_sent`，Agent 记录 `mcp_access_denied`。两种拒绝均未到达设备源。

**超时。** 模拟源延迟 3 秒，超过服务端 2 秒依赖时限，标准错误回执的请求号、`DEPENDENCY_TIMEOUT` 和 `unknown` 与服务端一致，Agent 记录 `failed / mcp_dependency_timeout / unknown`。另一次源端延迟 1.2 秒，Agent 先在 0.6 秒超时，记录 `unknown / timeout`，请求号和源端状态均为空。服务端随后完成，未用 HTTP 请求号或事后记录补值。两次各派发一次、访问源端一次，均未重放。

**脱敏。** 核对双端日志、审计、公开运行详情、会话历史、两次 SSE 补读及模型请求。未检出临时凭据、委托、设备参数标记或选定的回执正文标记。普通日志未检出原始用户编号，日志及审计未检出用户输入正文。受限审计能核对实际身份。每个调用号可在 Agent 日志定位，公开内容和模型请求中未检出调用号或 MCP 请求号。原始记录随临时实例清理。

**开发自审。** 对 `0c3a2a3...6f5176c` 的联调脚本做规范及规格检查。`bd85572` 复用后端配置清单隔离全局运行时限，将客户端短时限限制在单个场景，集中声明预期并补查日志中的用户编号和输入正文。注入 `RUN_TIMEOUT_SECONDS=1` 时，修改前回执核对失败，修改后 7 个场景均通过。

**复验。** 从 Agent 仓库根目录执行。后端使用已安装锁定依赖的环境。若已有 MCP 环境，直接给 `--mcp-python` 传入其解释器即可。本次用以下 PowerShell 命令在单独的终端准备隔离环境，依赖已在本机缓存。脚本读取 MCP 仓库当前 `HEAD`，复核版本时需核对该提交。

```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path $PWD '.codex-temp/j08/venv'
uv sync --project ../mcp-service-template --locked --offline --no-install-project --python 3.13 --no-dev
backend\.venv\Scripts\python.exe -B scripts/joint_mcp/check.py --mcp-root ../mcp-service-template --mcp-python .codex-temp/j08/venv/Scripts/python.exe
```

### 先前 Nacos 公开查询的部分证据

2026-12-22，当时仅完成 J01 的公开查询部分。Windows、Python 3.13.9，本机 Agent `8c1fb73`（模板 `0.2.0`），开发身份，独立临时 SQLite。仅连接当前 Nacos 中获准的 `langchain-docs`。Nacos 绑定和 Agent 审计的服务版本均为 `1.0.1`，实际 MCP 握手 `serverInfo.version` 为 `1.0.0`。保留两处版本，服务端构建版本及 MCP-05/06 是否启用仍待部署方核实。首次发现时 Nacos 订阅出现 gRPC 错误，未发出工具请求。目录就绪后仅发起以下一次运行。

#### 真实请求关联

通过 `with_model` 提供固定模型回复，从 `POST /api/runs`（202）触发业务回调 `run.call_mcp`。核实原名 `search_docs_by_lang_chain` 和 `readOnlyHint=true` 后，对同一公开文档查询先调用一次，再并发两次。对照 HTTP 出站帧、同次 MCP SDK 回执、日志及 `audit_rows`。下表按出站顺序列出标识前八位，配对使用完整标识。

| 调用 | run_id | invocation_id | HTTP 客户端 | Agent 授权 / 派发 / 回执 | request_id | upstream_state |
| --- | --- | --- | --- | --- | --- | --- |
| 首次 | `b4a6cae8` | `aac67f1a` | A | allowed / dispatched / success | NULL | NULL |
| 并发 1 | `b4a6cae8` | `bbd799de` | B | allowed / dispatched / success | NULL | NULL |
| 并发 2 | `b4a6cae8` | `193dfb5a` | A | allowed / dispatched / success | NULL | NULL |

三笔审计均为 `business / nacos`，服务、版本和原名与绑定一致。后两次请求均在对方返回前发出。成功响应均无可读取的 `structuredContent.result_meta` 对象，未声明受信别名，审计请求号留空，未用 HTTP 请求号填充。缺少可供配对的 MCP 侧记录。未收到失败回执，无法核对 `app/tool_error`。

#### 权限与隔离

三次 `tools/call` 的 `params._meta` 中，`app/` 下只有 `app/run_id`、`app/invocation_id`，无新旧委托键。请求头无这两项标识值，其他观测到的 MCP POST 帧无 `app/` 字段。客户端 A 复用时仍只传该次公开调用的追踪字段。当前授权仅覆盖公开查询，未调用反馈工具。缺少获准的受保护只读工具、委托验证记录及源端计数，未验证受保护转公开后的隔离、Agent 拒绝零实收、MCP 拒绝独立请求号及追踪不改变权限。

#### 超时与脱敏

三次派发均收到成功回执，观测到三次出站调用。首次目录订阅错误发生在派发前。未构造无回执超时或标准超时错误，缺少源端执行和重放计数。运行完成，公开工具列表为空。查询词及 30 个回执正文片段在 Agent 控制台日志、审计、公开运行与会话详情、事件回放和可控模型请求中均未检出。三个调用号均出现在日志中，公开内容未检出。配置值子串检查在日志和审计中有命中，未注入真实配置的离线对照在固定字段中也能复现。该检查无法独立证明凭据脱敏通过，服务端日志与审计也未获核对。

以上仅记录 JOINT-01.4 中任务 08 的真实联调进度。[04 的 D03](04-mcp-invocation-tracing.md#验证记录) 单独留证。平台整项仍需两种身份、空集、部分数据、权限变化和错误输入的源端、MCP、模型及公开详情对照。
