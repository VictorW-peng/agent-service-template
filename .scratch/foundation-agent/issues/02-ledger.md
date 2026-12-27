# 02 受权查询在用工装

Status: done

Blocked by: 无仓内前置。按[应用仓共用样例](../../../../app-project-templates/.scratch/foundation-agent/design.md#传输与共用样例)使用模拟客户端，最终由 05 组合 01。

## 交付目标

实现[规格 A2](../spec.md#testing-decisions)与[运行和工具](../design.md#运行和工具)中的首问。业务示例可独立移除，禁止复制 Java 示例记录或从页面解析台账。

## 分工与接口

台账负责人独占 `backend/app/business/tooling.py` 与 `backend/tests/business/test_foundation_ledger.py`。向 05 交付模块顶层无参函数 `list_in_use_tooling`、`ReadOnly` 策略和本轮答复约束。按[访问映射](../design.md#访问映射)注册为模型可调用的本地工具，名称、来源和发起方须与样例一致。仅在调用内从 `current_tool_principal()`、`current_delegation()`、`current_tool_call()` 取成员、原登录引用和关联号，携固定范围经 01 的受信客户端查 Java，身份不进模型参数。

## 验收

- [x] 用“目前有哪些工装正在使用”及带问号的输入执行。确定性模型替身经工具发现调用一次，核对 Java 查询次数。修改在用项名称和数量后重问或重试，答案与当次授权集合完全一致。注入模型虚构名称，预览、最终文本和历史均无虚构条目。
- [x] 成功空列表才回答暂无。缺少引用、权限拒绝或派发前撤权均无查询。Java 再次拒绝、超时或返回非法结果时不显示数据、不回填旧答案，明确区分拒绝和暂不可查。
- [x] 核对[调用审计](../../../docs/business-agent.md#核对工具调用和业务回执)中的成员、发起方、工具、授权、派发和结果，以运行号及调用号关联模拟 Java 请求。不得记录令牌、登录引用或完整原始响应。
- [x] 普通对话不预取台账。让管理员要求修改角色、开通成员或改写工装，工具清单无相应能力，业务写调用数为零。

## 验证记录

2026-12-27，Windows，`main` 工作树。仅在 `backend/` 选跑本单，沿用 `support.runs.with_model` 的内存 HTTP 和隔离临时 SQLite。未连接真实 Java、数据库服务或模型。

- 先执行 `.\service.ps1 test -q tests/business/test_foundation_ledger.py -p no:cacheprovider --tb=short`，因缺少 `app.business.tooling` 收集失败。实现后 12 项通过。
- 自审后补充模型流关闭、控制台输出检查和管理操作的能力发现。用上述命令追加 `--show-capture=no`，11 项通过，管理用例因错误假定搜索写操作必无匹配而失败。实际 `update_tooling` 可模糊命中只读查询。仅修正该用例，按实际可调用清单和派发记录判断，追加 `-k ordinary --show-capture=no` 复验 1 项通过。累计 12 项通过，既有 Nacos 依赖报告 1 条 Pydantic 弃用警告。
- `test_model_query_filters_preview_saved_answer_and_reused_history` 对照应用仓 v1 的 `decide` 工具来源、模型发起方、空参数及 `tooling/in-use` 成员 42、原登录引用、运行号、调用号与首条样例。两轮各查询一次，返回由一项变为另两项。实时 SSE 预览和正文、详情、历史及后续模型上下文均无虚构项。核对两条受限调用审计和控制台日志，未见凭据、引用或原始名单进入日志与审计。
- `test_only_verified_empty_means_empty` 覆盖空集、缺引用、首次拒绝、源端拒绝、超时、非法响应、未调用及伪造参数。按 01 接口用 `PermissionError` 和 `RuntimeError` 模拟客户端分类后的错误。仅成功空集返回暂无，其他情况不沿用上一轮名单。
- `test_revoke_after_audit_before_dispatch` 在预写审计时撤权，零查询。`test_late_revoked_query_cannot_contaminate_concurrent_run` 暂停首个查询、让另一个运行完成，再撤权释放首个查询，迟到结果未进入模型、正文或补读事件。
- `test_ordinary_chat_and_admin_requests_have_no_write_tools_or_prefetch` 验证问候及三类管理或改写请求。公开清单仅有查询函数，业务派发和写入均为零。

## 交接 05

在启用组合时从 `app.business.tooling` 导入 `bind_tooling` 和 `list_in_use_tooling`，在同一个 `BusinessApp` 上设置 `access=build_access(client)`、`local_tools=(list_in_use_tooling,)`、`bind=bind_tooling(client)`。只读策略与结果投影已随函数声明。客户端由 01 提供，负责固定外部应用与范围、校验响应。工具只读当前调用上下文。

首问按“目前有哪些工装正在使用”及中英文问号形式匹配。模型获得数量，名单仅由通过结果复核的名称生成。中间件在 SDK 发出正文、保存历史前保留工具调用并替换首问正文。其他对话沿用原流程。交付时再次复核由 03 的通用运行层负责。实际入口组合、跨仓联调和真实模型改述留待 05 与平台专项。
