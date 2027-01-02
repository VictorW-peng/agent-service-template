# 四数据源系统集成防腐层参考示例（`examples/equipment-integration/`）

四种适配器把 HTTP、异步 SDK、同步阻塞 SDK 和只读查询视图统一到 `EquipmentGateway`。Agent 本地工具与[入站 MCP](../../docs/adr/0030-embedded-mcp-service.md) 复用三个工具函数。普通 HTTP 路由直接调用网关，与工具共用[系统集成运行时](../../docs/adr/0029-system-integration-runtime.md)托管的资源实例。

> 本目录位于仓库根级 `examples/`，**不注册**到默认 `backend/app/business/agent.py`，也不随模板子树挂载、升级、源码发布包或容器上下文进入业务仓库。

## 目录结构与防腐层分层

```text
examples/equipment-integration/
├── integrations/                   # 系统集成防腐层（对大模型、MCP、Web 框架零感知）
│   ├── gateway.py                  # 领域 EquipmentGateway 协议与领域对象
│   ├── resources.py                # ResourceRegistry 注册必要/可选受控资源
│   ├── adapters/
│   │   ├── http.py                 # 适配器 1：托管 HttpClient（固定 Origin、对账头、直连守卫）
│   │   ├── async_sdk.py            # 适配器 2：异步 SDK + CallRunner.run_async + finish_with
│   │   ├── sync_sdk.py             # 适配器 3：同步阻塞 SDK + CallRunner.run_blocking（超时占槽保护）
│   │   └── query.py                # 适配器 4：受控只读分页视图 + QueryLimits.collect
│   └── mock/                       # 完全离线的模拟数据、慢阻塞 SDK 桩与 httpx.MockTransport
├── tools/                          # 工具与路由适配层（薄封装，复用同一套受控资源）
│   ├── schemas.py                  # 严格 Pydantic 结果模型（ResultMeta / ListResult）
│   ├── equipment_tools.py          # 只读直连工具 + 需人工确认且带上游回执核对的写入工具
│   └── routes.py                   # 普通 FastAPI APIRouter，经 resource_for 复用相同资源实例
├── application.py                  # 独立示范 BusinessApp 装配工厂
└── verify.py                       # 完全离线一键端到端校验脚本
```

### 核心设计原则

1. **导入边界**　示例业务代码仅通过 `app.extensions` 使用框架能力。验证器另导入默认业务实例和 `create_app`，用于装配和检查。
2. **源系统零感知**：四种适配器统一实现 `EquipmentGateway` 领域协议，外部 MES / FDC / PLC / 数仓视图无需了解大模型、Agent 或 MCP。
3. **跨层资源共用**：`BusinessApp.resources` 在应用启动时统一初始化资源、停机时逆序释放；Agent 工具通过 `current_resource` / `@direct_tool(resource="equipment.http")` 访问，普通业务路由通过 `resource_for(request, ...)` 访问，指向同一份连接池与适配器实例。
4. **安全与可靠性内建**：
4. **工具与回执**　`get_equipment_status`、`list_equipment_alarms` 和 `acknowledge_equipment_alarm` 同时注册为本地与入站工具。告警写操作使用 `WriteOperation`，获批后单次派发，结果不明时由 `AckAlarmReceipt.lookup` 核对。`EquipmentMCPReceiptProvider` 复用 HTTP 适配器，按 `(application_id, subject_kind, subject_id, operation_id)` 隔离回执。

## 离线一键验证

在模板仓（已安装后端锁定依赖）运行以下任一命令。验证器隔离私有配置文件与继承的桥接、轻量和旧数据库设置，显式选择 `DATABASE_TYPE=sqlite`。它只需本地回环模拟服务和临时工作区，无需真实模型、PostgreSQL 或厂内系统。在 `backend/` 下也可执行 `uv run --locked python ../examples/equipment-integration/verify.py`。

```powershell
# Windows PowerShell（仓库根目录）
.\backend\.venv\Scripts\python.exe -X utf8 examples\equipment-integration\verify.py
```

```bash
# Linux / macOS（仓库根目录）
./backend/.venv/bin/python -X utf8 examples/equipment-integration/verify.py
```

成功时输出 `ALL 8 EQUIPMENT INTEGRATION VERIFICATION CHECKS PASSED.`。以下编号对应 [verify.py](verify.py) 中的检查组。

| 场景 | 预期结果 | 断言位置 |
| --- | --- | --- |
| 四类数据源 | 返回合法 `ResultMeta` / `ListResult`，HTTP 对账头透传 | Check 1 |
| 跨厂区查询或写入 | `QUERY_SCOPE_DENIED` 记为 `denied` / `access_denied`，并校验路径转义 | Check 2 |
| 列表超限 | `truncate` 标注截断，`reject` 返回 `QUERY_LIMIT_EXCEEDED` 并记录 `limit_exceeded` | Check 3 |
| 慢阻塞 SDK | 超时后仍占槽，下一调用触发 `CONCURRENCY_EXCEEDED`，线程退出后恢复 | Check 4 |
| 告警确认与超时 | 批准后写入并返回回执，超时歧义时核对源端结果 | Check 5a、5b |
| 健康检查和 HTTP 路由 | 只公开资源状态，路由与 Agent 工具解析到同一实例 | Check 6 |
| 导入与默认装配 | 业务代码只依赖公开扩展面，默认应用未注册示例资源或工具 | Check 7a、7b |
| 入站 `/mcp` | 跨厂区访问返回 `ACCESS_DENIED`，确认写携带 `app/operation_id` 与 `app/confirmation`，重放返回 `CONFIRMATION_INVALID`，回执按归属隔离 | Check 8 |

## 迁移到真实业务项目

从对应版本的模板仓取回本示例。以下路径相对实际服务根目录（业务单仓通常为 `agent/`，独立后端仓为 `.`）。

1. 把 `integrations/` 和 `tools/` 放入 `app/business/`，导入路径改为 `app.business.integrations` 和 `app.business.tools`。用真实客户端替换模拟实现。将自定义变量登记在 `startup.json` 的 `business_inputs` 并同步 `.env.example`，真实凭据只通过私有配置或进程注入。
2. 将示例固定的 `DEFAULT_ALLOWED_SITES` 和 `MCP_USER_SITES` 换为业务授权查询。普通路由用 `principal_for(request)` 获取身份，进程内工具用 `current_tool_principal()`，入站工具从 `current_mcp_access_context()` 取委托主体和获准的 `result_scope`。分别校验厂区、对象和操作权限。
3. 参考 [application.py](application.py)，在 `app/business/agent.py` 的 `BusinessApp` 中装配 `resources`、`local_tools` 与 `router`。只需本地调用时保持 `AGENT_MCP_SERVICE_ENABLED=false`。
4. 如需对外共享，按[内置 MCP 接入指南](../../docs/business-agent.md#按需对外共享工具内置-mcp)配置 `exposed_mcp_tools`、委托、服务认证与允许的来源。暴露任何写工具时还须配置 `mcp_receipt_provider`，供框架注册只读 `get_operation_receipt`。禁止向浏览器代理 `/mcp`。
