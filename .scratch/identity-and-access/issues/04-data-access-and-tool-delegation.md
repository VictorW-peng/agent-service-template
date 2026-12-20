# 04: 业务取数与工具委托

Status: done

Blocked by: 02 会话归属与运行隔离

## 交付目标

用户从空白对话、业务页面或 API 提问时，业务预查与模型追加查询均按本次实际对象、记录和字段授权。同一个业务判断函数可以放行公共能力、限制受托查询并拒绝未明确授权的新工具。用户能分辨查询为空、无权查询和暂时无法核验。

## 分工与接口

04 实施者先把可信来源、发起方、实际参数及判断结果的处理集中到共用入口，再接入普通本地工具、HTTP／SDK 直连、静态 MCP 和 Nacos MCP。业务团队负责真实数据源的行列限制和委托验证。接入说明要区分注册工具的受控调用与业务代码自行访问数据库、网络时须主动进行的授权。

沿用 02 的运行访问协议，与 03 并行。调用前登记在用范围，实际发送和消费结果前复核。核验异常通过同一协议使运行失效，不能被工具异常处理吞掉。本单可通过可控判定和失效信号验证。向 05 提供可复核的非秘密范围引用、原运行号、来源和发起方，供恢复与联验使用。

**规格依据**　[故事 2、3、14–20、23、24、27、29、35](../spec.md#user-stories) · [决策 1](../spec.md#1-从已认证请求取得用户身份) · [决策 3](../spec.md#3-实际取数和工具调用前复核) · [决策 6](../spec.md#6-记录脱敏与可见范围) · [验收清单](../spec.md#验收清单)

**设计依据**　[2.2 公开契约](../design.md#22-公开契约) · [6.1 来源清单](../design.md#61-两条读取路径) · [7.1 复核范围](../design.md#71-复核的范围和时间) · [8 实际取数、工具与记录](../design.md#8-实际取数工具与记录) · [9.1 测试接缝](../design.md#91-测试接缝)

## 验收

本单汇总规格 A02、C01、C02、C03、C04、C05 及设计 I06 的验证记录。跨工单检查按下列范围留证。

- [x] **A02 · 身份不可冒用**　复用 01 的无效凭据用例。让用户或模型在正文、对象、提示词和工具参数中指定他人编号，核对运行身份、下游委托与数据范围均未被替换。
- [x] **C01 · 无页面对象**　无页面对象可正常对话。再用自然语言要求取数，模型临时追加查询和业务预查都核对真实目标，缺少依据时下游调用数为零。
- [x] **C02 · 默认拒绝与公共能力**　同一判定函数分别放行公共操作、限制受保护操作。业务主动调用和模型选择未获明确许可的新工具都不能执行。工具已注册、已发现或名称与内部结构化工具相同不能免检。
- [x] **C03 · 四类调用路径**　逐类覆盖适用发起方。按发起方取应用允许范围与用户权限的交集，模型只能调用本次实际开放给它的工具。分别撤销应用授权和用户许可，业务调用、模型调用及切换来源均不能绕过。Nacos 断连沿用应用绑定时仍查当前用户。
- [x] **C04、E01 · 发送前复核**　在周期检查之间改变目标、默认参数或允许字段。验证传给判定函数的参数与实际发送一致，MCP 仍核对服务、版本、工具及实时契约。下游区分应用、用户和发起方。仅识别服务账号的下游只能执行明确公共的调用，受限调用缺少可验证委托时禁止发送。
- [x] **C05 · 三类结果**　对照成功空集合、明确拒绝和权限依赖故障。核对模型反馈、公开工具状态及错误提示。只有成功空集合可解释为零条。首次访问新目标被拒仅影响此次访问，已用权限失效或核验故障须阻断后续调用，不重发、不误标服务离线。
- [x] **I06 · 委托生命周期**　交错两位用户的同步、异步和流式调用。检查真实传输、连接复用及线程迟到返回。身份与短期委托只在对应调用可用，不进入模型参数、发现请求、共享客户端状态或后续调用。失效后的结果不进入筛选与业务摘要。
- [x] **I07、F05 · 可见范围与记录**　复验任务 04 的模型结果和公开工具结果分流。隐藏、筛选失败或授权失效均不能通过原值补齐。日志只含允许的必要字段，凭据、受限字段和异常原文不进入公开结果或错误。

## 验证记录

2026-12-20，实施分支 `codex/ia04`，已合入集成版本 `b5bce93`。核心实现 `28b0545`，自查修复 `e94e37a`。在 Windows、Python 3.13.9、主工作树共享锁定虚拟环境、临时 SQLite 和真实 AgentScope 调度下验证。先复现无预查接口、模型能调用当次未开放工具、远程缺少委托、未注册工具名进入审计和 SDK 错误回显参数，再实现并复验。

在 `backend/` 执行以下命令。设置 `UV_PROJECT_ENVIRONMENT` 为主工作树下的 `backend/.venv` 绝对路径，`PYTHONDONTWRITEBYTECODE=1`。最终 279 项测试和 156 个子用例通过，未跳过。两条警告为 Nacos 依赖使用 Pydantic 旧配置方式。

```powershell
uv run --locked --no-sync python -m pytest -p no:cacheprovider -q --tb=short tests/framework/test_access.py tests/framework/test_session_access.py tests/framework/test_tool_boundary.py tests/framework/test_direct.py tests/framework/test_tool_results.py tests/framework/test_integrated_results.py tests/framework/test_structured_results.py tests/framework/test_local_tools.py tests/framework/test_mcp_acceptance.py tests/framework/test_mcp_transport.py tests/framework/test_catalog.py tests/framework/test_runs.py tests/framework/fast/test_imports.py tests/framework/test_extensions.py tests/framework/test_tool_access.py tests/framework/test_revocation.py tests/framework/test_live_stream.py tests/framework/test_committed_stream.py tests/framework/fast/test_run_access.py -n2 --dist=worksteal
```

| 验收项与用例 | 实际发送与观测 |
| --- | --- |
| A02、C01 · `test_access`、`test_tool_access` | 无效、仅应用凭据、伪造正文和越权对象均未调模型。无页面对象可提问，提示词和工具参数中的他人编号未改变运行身份。无授权范围的业务预查和模型追加查询均执行 0 次。 |
| C02、C03、C05 · 本地工具 | 业务和模型分别调用与内部工具同名的新函数，均拒绝且执行 0 次。模型未获当次开放的函数执行 0 次。公共查询和获准的本人查询分别执行 1 次，前者给模型空列表，后者仅向用户展示显式数量摘要。两种发起方查询他人私有字段均执行 0 次，模型收到无权提示，公开状态为 denied。 |
| C03、C04、E01 · HTTP 和 SDK | 受限 HTTP、同步 SDK 的业务和模型调用各发送 1 次。缺少委托的业务 HTTP 及两方 SDK 均发送 0 次。公共 HTTP 发送 1 次，不附带委托。三次 HTTP 使用三个独立客户端，验证应用凭据、用户、发起方和无 Cookie 残留。模型只收到公开转换结果，业务侧未配置摘要不发布。核验期间更改字段列表不改变已绑定参数和默认设备。 |
| C03、C04、C05 · 静态和 Nacos MCP | 逐类覆盖业务、模型，明确拒绝各发送 0 次，允许后各发送 1 次。Nacos 暂时断连仍按当前用户判定。工具撤销、版本或实时契约变化时阻止发送。模型收到获准内容或拒绝提示，业务未配摘要无公开值。权限服务故障发送 0 次，运行以 access_unavailable 失败，端点仍可用，恢复后仅主动新请求发送 1 次。 |
| I06 · `test_tool_access`、`test_mcp_transport`、`test_direct` | 本机 SSE 和 Streamable HTTP 服务均收到当次元数据，下一次公共调用无委托。双用户交错执行同步 SDK 和异步流，前者撤权后迟到线程无法再读取委托，未执行摘要，另一用户正常完成。 |
| I07、F05 · `test_tool_results`、`test_integrated_results`、`test_structured_results` 与流测试 | 筛选、隐藏和转换失败沿用原分流规则。失效工具实际执行 1 次，筛选和后续推理均为 0 次。检查模型、快照、事件和日志，无委托、未授权字段或错误原文。未注册名称不进入审计。 |

外部模型、企业登录与授权、HTTP/SDK 和 Nacos 使用可控测试端点或适配器。未接入实际企业服务，未跑 PostgreSQL、镜像或网页专项，本单仅覆盖工具链和运行复核。真实数据源的行列限制和下游委托验证由接入方实施，见[业务开发指南](../../../docs/business-agent.md#按本次访问授权)。
