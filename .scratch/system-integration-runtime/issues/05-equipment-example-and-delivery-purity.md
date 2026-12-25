# 05: 四数据源防腐层参考示例与模板挂载交付纯净性回归

Status: done

Blocked by: 03: 受控查询限额、结果元数据模型与直连工具守卫／审计融合, 04: 共享停机排空预算与双端启停脚本协同

## What to build

在模板仓根级交付面向业务团队的四数据源系统集成防腐层参考示例，并完成全特性的挂载纯净性与交付回归收口：

1. **四数据源防腐层参考示例（`examples/equipment-integration/`）**：构建不注册到默认业务应用的独立示范工程，展示 HTTP、异步 SDK、同步阻塞 SDK 与受控只读查询四种数据源适配器如何统一收敛在同一领域 `EquipmentGateway` 接口之后；通过 `ResourceRegistry`、`HttpClient`、`CallRunner`、`QueryLimits`、`ResultMeta`、`ListResult` 与 `WriteOperation` 实现进程内只读查询与确认写入工具，并示范普通业务路由（`APIRouter`）通过 `resource_for` 共用同一份资源与领域服务。
2. **离线一键校验与交付纯净性验证**：提供完全离线可运行的 `examples/equipment-integration/verify.py`，覆盖四种数据源切换、权限越界拒绝、查询超限裁剪/拒绝、慢阻塞超时隔离、写入确认回执闭环及业务路由资源共用；同步验证静态依赖禁令、模板初始化挂载、子树升级与发布打包均不包含参考示例且不破坏默认最小助手。

## 规格与设计依据

- **规格依据**：[用户故事 15、24](../spec.md#user-stories) · [实现决策 8 参考示例](../spec.md#implementation-decisions) · [验收清单 SI09](../spec.md#验收清单)
- **设计依据**：[§3.4 参考示例目录结构](../design.md#34-参考示例目录结构examplesequipment-integration) · [§3 验收覆盖矩阵](../design.md#3-验收覆盖矩阵si01si09--用户故事-124)

### 交付边界说明

- 参考示例必须位于仓库根级 `examples/equipment-integration/`，严禁放入 `backend/app/` 或注册到默认 `backend/app/business/agent.py`。
- 禁止任何 `backend/app/` 或 `backend/tests/` 代码反向导入 `examples/`。
- 特性二（`embedded-mcp-service`）后续将在此示例基础上增量补充开启内置 `/mcp` 暴露的示范，本单聚焦进程内系统集成与业务路由共用闭环。

## 验收

本单承接 `SI09`，并作为特性一合并前的集成纯净性总检。

- [x] **四数据源防腐层与跨层共用示范（SI09）**：参考示例清晰分层展示领域 Gateway、HTTP / 异步 SDK / 同步阻塞 SDK / 受控只读查询四类适配器、`ResourceRegistry` 注册、进程内读/写确认工具与普通业务路由共用资源，代码全部仅从 `app.extensions` 导入框架能力。
- [x] **独立离线校验闭环（SI09）**：运行 `examples/equipment-integration/verify.py` 离线通过，覆盖四种数据源模式切换、归属越权拒绝（`ACCESS_DENIED`）、查询超限裁剪与拒绝（`ListResult` 截断事实与 `LIMIT_EXCEEDED`）、慢阻塞 SDK 超时隔离、写操作确认与源端回执核对以及业务路由访问。
- [x] **默认助手与静态边界纯净性（SI09）**：验证默认业务应用未注册示例工具与资源；`test_imports` 确认全仓无 `app/` 或 `tests/` 对 `examples/` 的导入。
- [x] **模板挂载、升级与发版交付纯净性（SI09）**：运行模板生命周期与发布脚本测试（`test_lifecycle`、`test_release` 等），确认业务挂载、子树升级、源码部署包与容器上下文均不包含 `examples/equipment-integration/` 且全量新框架文件完整纳入交付物。

## 验证记录

- 集成分支：`feat/system-integration-runtime`（实现提交 `9bacfd0`，合入 `a1ed94f`，代码评审修复 `c972318` 补齐 SDK 写适配器越权校验、HTTP 路径参数 URL 转义及 `lookup_receipt` `build_result_meta` 复用）
- 关联测试：
  - `.\backend\.venv\Scripts\python.exe -X utf8 examples\equipment-integration\verify.py` → `ALL 7 EQUIPMENT INTEGRATION VERIFICATION CHECKS PASSED.`（exit 0，最终版本 `5b85c7d` 复验通过）
  - `.\.venv\Scripts\python.exe -E -X utf8 -m pytest -q tests/framework/fast/test_imports.py scripts/tests/test_lifecycle.py scripts/tests/test_release.py tests/business/` → 45 passed, 1 skipped (Docker), 76 subtests passed（`../scripts/tests/` 7 passed）
