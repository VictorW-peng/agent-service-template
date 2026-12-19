# 14: 连续重试复用已创建的工单

Status: done

Blocked by: [10 按当前设备提问，按原设备重试](10-business-context.md)、[13 归档完成后再确认运行成功](13-required-steps.md)

## 交付目标

设备分析流程在维修工单已经创建后仍可能失败。业务团队能识别同一提问的后续尝试，重试时复用已创建的工单，用户另行提交相同问题仍是一次新的业务请求。

**负责人**　Codex 14

**共享接口**　设备示例使用原始运行标识、车间、设备和操作类型向可控工单端查重，另记每次尝试的运行标识。业务端负责事务、查重和补偿。模板不撤销已提交的外部操作。

**规格与验收**　[用户故事 20、23、24](../spec.md#user-stories) · [验收清单](../spec.md#验收清单) · [对应项 18、19](../design.md#验收对应表)

**设计章节**　[运行与原始运行](../design.md#2-运行与原始运行) · [首问、追问和重试](../design.md#1-首问追问和重试) · [从流式回答到业务成功](../design.md#2-从流式回答到业务成功)

## 验收

- [x] **连续失败后重试**　让工单端成功创建工单，随后两次归档失败、第三次归档成功。每次失败后重试刚结束的运行，比较三个运行的直接来源、原始运行和业务端记录。三次尝试独立，原始运行相同，仅创建一张工单。
  - **结果**　HTTP 连续两次归档超时后第三次成功，三次运行标识不同、直接来源依次为空和前两轮，原始运行与返回工单号均相同。获准 PostgreSQL 测试库独立临时 schema 实测升级、三轮报修及重复第三轮，1 张工单、3 条回执，降级后回滚并确认 schema 已清除。
- [x] **确认丢失**　令工单写入成功但响应丢失。用户重试时先按原业务键核对并复用已有结果。核对不会因服务恢复或终态重试再次无条件写入。
  - **结果**　在事务提交后注入响应超时，HTTP 仅显示固定未确认文案。重试对工单表仅执行一次按原键查询。终态提交断连重试和关闭恢复测试均确认 after_saved 仅执行一次。
- [x] **对象与权限**　切到 B09 后重试 A08 的操作，确认仍复用 A08 的工单。撤销 A08 访问权后再次重试，不查询或写入该业务对象。
  - **结果**　同会话切换 B09 再重试，查询键仍是原始运行、W01、A08、repair，未重建工单。撤销 A08 后重试返回 403，工单表无访问。
- [x] **区分新请求**　手动提交相同文字，核对产生新的原始运行和独立查重键。对照业务结果说明哪些已完成的操作会保留，以及无法确认时的核对或补偿方式。
  - **结果**　同一会话手动再发相同问题，原始运行和工单号均变化。设备示例已移除，可在仓库根目录运行 `git show cff3dbc:examples/equipment/orders.md` 查阅当时的工单核对与补偿说明。

以下为当时在 `backend/` 运行的命令，4 项通过。该命令通过模块搜索路径加载设备示例，仅适用于保留该示例的历史版本。示例入口与正式归档的装配由工单 16 验证。

```powershell
uv run --locked python -c "import sys,unittest;sys.path.insert(0,'../examples/equipment/backend');sys.path[:0]=['tests','../examples/equipment/backend/tests/business'];unittest.main(module=None,argv=['','test_orders','test_runs.RunTests.test_terminal_connection_loss_retries_commit_without_replaying_model','test_runs.RunTests.test_shutdown_cancels_finalization_during_database_outage'])"
```
