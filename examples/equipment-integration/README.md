# 四数据源系统集成防腐层参考示例（`examples/equipment-integration/`）

本示例展示如何基于模板的[系统集成运行时底座](../../docs/adr/0029-system-integration-runtime.md)与[内置 MCP Service 暴露端](../../docs/adr/0030-embedded-mcp-service.md)，将 **HTTP 接口**、**异步 SDK**、**同步阻塞 SDK** 与 **受控只读查询视图** 四类厂内源系统统一收敛在单一领域防腐层（`EquipmentGateway`）之后，并由 **Agent 进程内工具**、**内置 `/mcp` 服务间暴露** 与 **普通业务路由（`business.router`）** 共用同一套受控外部资源和同一组工具函数。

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

1. **单一公共导入面**：所有示例代码仅从 `app.extensions` 导入框架能力，绝不导入 `app.framework.*`。
2. **源系统零感知**：四种适配器统一实现 `EquipmentGateway` 领域协议，外部 MES / FDC / PLC / 数仓视图无需了解大模型、Agent 或 MCP。
3. **跨层资源共用**：`BusinessApp.resources` 在应用启动时统一初始化资源、停机时逆序释放；Agent 工具通过 `current_resource` / `@direct_tool(resource="equipment.http")` 访问，普通业务路由通过 `resource_for(request, ...)` 访问，指向同一份连接池与适配器实例。
4. **安全与可靠性内建**：
   - 厂区归属越界直接抛出 `DependencyError(QUERY_SCOPE_DENIED, NOT_SENT)`，自动写入审计 `authorization=denied, reason=access_denied`；
   - 列表查询经 `QueryLimits` 统一校验条数与游标，`truncate` 输出 `ListResult` 截断事实，`reject` 拒绝为 `QUERY_LIMIT_EXCEEDED`；
   - 慢阻塞 SDK 经 `CallRunner.run_blocking` 隔离，超时后返回 `DEPENDENCY_TIMEOUT(unknown)` 并提示“执行结果未知，请勿自动重试”，后台晚结束线程在真正退出前持续占用并发名额以防线程雪崩；
   - 告警确认写操作使用 `@direct_tool(resource="equipment.http", operation=WriteOperation(...))`，先读后写、人工确认批准后单次派发，发生超时歧义时经 `AckAlarmReceipt.lookup` 自动向源端回执接口核对并恢复结果。
5. **同源内置 `/mcp` 暴露与回执隔离**：
   - `BusinessApp.exposed_mcp_tools` 直接复用上述同一组三个 `@direct_tool` 函数（`get_equipment_status`、`list_equipment_alarms`、`acknowledge_equipment_alarm`），默认 `AGENT_MCP_SERVICE_ENABLED=false` 时零影响，按需开启后在同一进程 `/mcp` 路径对外提供服务间共享；
   - 工具内部通过 `current_mcp_access_context()` 自动识别入站 `/mcp` 调用并应用委托员工的授权厂区范围（进程内直连保持原行为不变）；
   - `BusinessApp.mcp_receipt_provider`（`EquipmentMCPReceiptProvider`）直接复用同一 `HttpEquipmentAdapter`，按 `(application_id, subject_kind, subject_id, operation_id)` 严格隔离回执查询，并由框架自动注册只读 `get_operation_receipt` 工具。

## 离线一键验证

无需配置真实大模型 Key、PostgreSQL 或外部厂内系统，在仓库根目录直接运行：

```powershell
# Windows PowerShell（仓库根目录）
.\backend\.venv\Scripts\python.exe -X utf8 examples\equipment-integration\verify.py
```

```bash
# Linux / macOS（仓库根目录）
./backend/.venv/bin/python -X utf8 examples/equipment-integration/verify.py
```

脚本会离线启动本地回环模拟 OpenAI SSE 服务与临时 SQLite 工作区，依次验证：

1. 四种数据源模式（`http` / `async_sdk` / `sync_sdk` / `query`）经统一 `EquipmentGateway` 与工具契约返回合法 `ResultMeta` / `ListResult` 及对账头透传；
2. 厂区归属越权拒绝（`QUERY_SCOPE_DENIED` → 审计 `denied` / `access_denied` 与脱敏反馈）；
3. `QueryLimits` 裁剪模式（`ListResult` 截断事实）与拒绝模式（`QUERY_LIMIT_EXCEEDED` → `limit_exceeded`）；
4. 慢阻塞 SDK 超时隔离（`DEPENDENCY_TIMEOUT` + 晚结束线程持续占槽触发 `CONCURRENCY_EXCEEDED` + 线程退出后自动恢复）；
5. 写入确认闭环与超时歧义后的源端回执自动核对（`WriteOperation` + `lookup_receipt`）；
6. `/api/health` 非敏感资源状态与普通业务路由（`business.router`）和 Agent 工具共用完全相同的受控资源实例；
7. 静态导入边界（零 `app.framework.*`）与默认 `backend/app/business/agent.py` 纯净性；
8. 开启 `AGENT_MCP_SERVICE_ENABLED=true` 后的同源 `/mcp` 暴露闭环：双用户厂区隔离查询（`ACCESS_DENIED`）、带 `app/operation_id` + `app/confirmation` 的确认写告警、确认凭证 `jti` 防重放（`CONFIRMATION_INVALID`）以及 `get_operation_receipt` 按 `(application_id, subject_kind, subject_id, operation_id)` 归属隔离查询。

## 迁移到真实业务项目

在已挂载模板的业务仓库中，`backend/app/business/` 受模板升级保护，按如下步骤落地真实系统集成：

1. 将本示例的 `integrations/` 复制为 `backend/app/business/integrations/`，把 `mock/` 替换为真实厂内地址、凭据与厂商 SDK 客户端（凭据从环境变量读取，绝不硬编码）。
2. 将 `tools/` 复制为 `backend/app/business/tools/`，将示例中的 `from integrations...` / `from tools...` 调整为 `from app.business.integrations...` / `from app.business.tools...`，并将 `DEFAULT_ALLOWED_SITES` 替换为从 `current_tool_principal()` / `principal_for(request)` 解析的真实业务权限范围。
3. 在 `backend/app/business/agent.py` 的 `BusinessApp(...)` 中接入 `resources=...`、`local_tools=(...)` 与 `router=...`。
