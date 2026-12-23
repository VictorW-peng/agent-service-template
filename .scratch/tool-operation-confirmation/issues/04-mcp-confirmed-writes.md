# 04: MCP 写入确认与跨端联调

Status: done

Blocked by: 03 写入查重、回执核实与审计恢复

## 交付目标

用户同意确认报警后，MCP 服务能核验本人批准的具体操作。重复提交决定或丢失响应后重试，模拟设备只发生一次有效写入。用户拒绝或请求到期时设备不被修改。

## 分工与接口

把静态与 Nacos 两类 MCP 绑定接入前序工单的策略、派发许可和操作核实流程。人工等待在建立传输前完成，实际发送前复核当前授权和绑定。对接 MCP-05 的标准签发器及企业替换入口，保留只读接入行为。通过真实服务完成 JOINT-01.5，复用[任务 08 的联调方法](../../run-observability/issues/08-mcp-joint-verification.md)。

**规格依据**　[故事 22、25～26、31～36、38、40](../spec.md#user-stories) · [决策 1、5～8](../spec.md#implementation-decisions) · [验收清单](../spec.md#验收清单)

**设计依据**　[§4.2 可信绑定](../design.md#42-配置与结果规则的优先级) · [§6 发送时机](../design.md#6-各渠道的交接点) · [§11.2 回执](../design.md#112-工具返回和待核实结果) · [§12 MCP-05](../design.md#12-mcp-05-跨端协议) · [§14 联调证据](../design.md#14-验收入口与证据) · [§16 内部检查](../design.md#16-内部约束与故障注入)

## 验收

本单汇总 D05、J01、I06。复验前序工单在 MCP 写入路径上的禁用、确认、停止、写入限制和回执核实行为。

- [x] **A03、D05 可信绑定**　两种来源均核对操作标识、源端去重、独立回执权限及必要的确认凭证。契约或签发配置缺失时仅禁用相应工具。模型与业务入口均不能依靠远端提示或服务账号放行。已获准只读工具仍可用。
- [x] **D05、I06 凭证与追踪**　分别使用标准与替换签发器。核对单次用户委托、运行号、调用号、操作号与可得的服务请求号。需确认的写入只在同意并复核通过后签发，签发失败不派发。凭证、密钥和原始参数不进入公开内容、审计或日志。
- [x] **D05、I06 接收方核验**　覆盖主体、应用、受众、工具、操作号、参数不匹配以及凭证过期或重复使用。按接收方 SDK 转换前的参数区分省略字段、显式默认值和空值。拒绝时无新增写入。回执查询另验当前主体、归属与权限，拒用错配回执。
- [x] **J01 确认与停止**　从 Agent API 经真实 MCP 服务调用可计数模拟设备的 `acknowledge_alarm`。覆盖同意、拒绝、重复决定、改参、撤权、派发前后停止和超时。有效同意且复核通过只写一次，拒绝、过期及派发前停止零写入，在途结果以源端事实为准。
- [x] **J01 丢回执与重试**　让源端完成后丢失响应，经 `get_operation_receipt` 核实。重试沿用操作标识，实际写入仍为一次。未核实时停止后续写入。区分 Agent 未派发、MCP 收到后拒绝和源端已完成。

## 验证记录

Windows，Agent 模板 0.2.0（07a9d84，联调脚本 ef73fbc），相邻 MCP 模板 main f9eaec3。两端各用 backend/.venv，固定模型、Agent TestClient、临时 SQLite、静态 streamable_http、127.0.0.1 临时 MCP 进程。临时设备示例为测试应用复制示例授权，计数放在模拟设备实际写入处。Nacos 用离线注册中心验证，无真实 Nacos、模型或生产设备。

- A03、D05、I06　在 backend 执行 `.\service.ps1 test -q` 指定关联用例。test_mcp_confirmation_signer、test_policy_bindings、test_mcp_transport 及 test_tool_policies、test_generation、fast/test_environment 的相关选例共 80 例及 4 子例通过。验证静态与 Nacos 绑定、单项停用、授权与输入契约变更、签发及脱敏。test_mcp_receipts 23 例通过，覆盖独立授权、无委托、查无、错配及重试。
- D05、I06　test_mcp_operations 14 例与 test_mcp_receipts 23 例合跑通过。企业替换签发异常、空值、非串、签发后撤权和实际操作号不匹配均未派发，明确 completed、not_sent 和 rejected 没有重发。
- 只读与接入回归　test_catalog 48 例、test_mcp_acceptance 39 例及 50 子项通过。test_integrated_results、test_integrated_observation_budget、test_history_access、test_tool_results、test_tool_access 以 mcp、archive、revoked_inflight、hidden_prequery 选例共 17 例通过。去掉下方命令的 `--writes` 运行原只读联调，11 条调用记录通过，含并发逆序、两端拒绝与超时。
- I06　在根目录将下方命令替换为 `check_grants.py` 且去掉 `--writes`。实际接收端 SDK 转换前校验，原参数、空对象、显式默认值、显式空值各成功一次。主体、应用、服务账号、权限、数组类型与顺序、过期、受众、工具、操作、签发方、默认或空值与省略、重复消费合计 14 次拒绝，均 not_sent，未新增写入。

```powershell
backend\.venv\Scripts\python.exe -B scripts/joint_mcp/check.py --mcp-root ../mcp-service-template --mcp-python ../mcp-service-template/backend/.venv/Scripts/python.exe --writes
```

J01 通过。下表只列标识前 8 位，脚本按完整标识逐条核对 Agent 审计、MCP 收发与设备计数。W 为 acknowledge_alarm，R 为 get_operation_receipt。两项均只开放业务调用。W 在审批前和批准后复核用户权限并使用独立委托，R 重新鉴权。每项有 MCP 请求号的调用均实收一次。未发送项没有对应请求。

| 场景 | 运行 | 确认 | 调用 | 操作 | MCP 请求 | 派发和源端事实 | 新增写入 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| W 拒绝 | 063dcf42 | 38174255 | 979a7036 | 7cb6768d | — | 未派发 | 0 |
| W 到期 | 06b8b05e | 9107bc1f | e8e1ebe9 | 2a85b9b9 | — | 未派发，迟到同意 409 | 0 |
| W 撤权 | d494d559 | 61c1c7e1 | 94f395ac | bda5ab39 | — | 失效，未派发 | 0 |
| W 派发前停止 | 3849b8fe | ae777efd | 028bc542 | 34190ea6 | — | 失效，未派发 | 0 |
| W 同意，MCP 拒绝 | 833c25c9 | 5d2098d4 | 2e6cf32f | 3e274111 | 17dc2beb | u2 无权，not_sent | 0 |
| W 改参 422 后原样同意两次 | 1d18fc85 | ae57e8cc | 87b46dab | ee0c32ac | 86f38f21 | completed | 1 |
| W 同意，丢响应 | 08d55995 | 424a0954 | 5cfdec25 | 995d808a | c6322688 | unknown | 1 |
| R 核实 | 08d55995 | — | f023b17c | 995d808a | 5b2810fb | completed | 0 |
| W 重试 | 07f01987 | — | 6103c111 | 995d808a | — | 未重发 | 0 |
| R 重试核实 | 07f01987 | — | 9294bc26 | 995d808a | 03eb3f2b | completed | 0 |
| W 同意，交接后停止 | a86066d2 | 49ec9b99 | fee250e5 | 794483cc | 4cca0ef7 | 设备已写，停止不撤销 | 1 |
| W 同意，丢响应 | 6edea2a5 | 697d9011 | c37a311b | ed1f6b74 | 964fe52b | unknown | 1 |
| R 无查询权限 | 6edea2a5 | — | 4098be7f | ed1f6b74 | — | 拒绝，未派发 | 0 |
| W 后续写入 | 6edea2a5 | — | 0fa4ce5a | — | — | write_blocked，未派发 | 0 |

跨平台配置补验通过。沿用 [02](02-run-confirmation-and-dispatch.md#验证记录) 的 Linux 环境与同一次加载，`MCP_DELEGATION_SECRET` 已列入 CONFIG_KEYS，示例值为空且标记敏感，临时 .env.test 中的随机密钥可加载，进程中显式空值仍优先。实际签发及接收端验签见上述 Windows 测试。

开发自审补验。`be37582` 的 `test_mcp_operations.py` 和 `test_mcp_acceptance.py` 中 `test_selected_tool_obeys_model_then_business_revocation`、`test_unreadable_policy_never_dispatches` 共 17 项通过。Nacos 写入在动态注册检查前入队，后发的直写不能越过已拒绝的操作。

自审修复后重新运行 J01 写入端到端脚本通过。14 条审计逐条对齐，4 笔独立设备操作各写一次。丢响应的操作 `0b7d9bde` 先经请求 `4c39b2b8` 核实，重试时仅发送查询 `17ab90d2`，两次均确认 completed。
