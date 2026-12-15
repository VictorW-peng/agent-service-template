# 设备巡检示例

## 从最小应用启用

先按[发布指南](../../docs/releases/README.md)初始化独立业务仓库并提交应用清单。保留该提交作为默认零工具应用的对照。在新分支的仓库根目录执行以下 PowerShell 命令，合并示例的五个业务目录。会覆盖最小应用的后端入口和前端首页，已有定制请逐文件合并。

```powershell
Copy-Item examples/equipment/backend,examples/equipment/frontend -Destination . -Recurse -Force
git status --short
```

按[首次部署准备](../../docs/first-deployment.md)配置 PostgreSQL。在同一应用库内由管理员额外准备业务域。以下使用正式环境的角色名，单账号开发环境只需执行 `CREATE SCHEMA equipment AUTHORIZATION agent_dev;`。

```sql
CREATE SCHEMA equipment AUTHORIZATION agent_migrate;
GRANT USAGE ON SCHEMA equipment TO app_agent;
```

按[根目录说明](../../README.md)配置模型、数据库和 Nacos。按下文绑定设备工具后启动应用。首次启动自动迁移，亦可在 `backend/` 运行 `uv run --locked python -m app.migrate`。业务迁移头应为 `equipment.alembic_version` 中的 `0002_reports`。工单、回执和报告表的运行权限为 SELECT、INSERT。

后续修订放入 `backend/app/business/db/versions/`。在派生应用的 `backend/` 执行 `uv run --locked python -m unittest discover -s tests/business -p test_migrations.py`，验证已有工单和回执在升级、回退以及再次升级后保持不变。回退到 `0001_orders` 会删除报告表，正式回退前请备份报告。

## 使用设备页

从 `/` 进入 `/equipment/A08`，页面从 `GET /api/business/devices` 读取模拟数据。导航中的完整对话指向 `/chat`，会话仍可通过 `/chat/{session_id}` 打开。

设备页默认内嵌对话。点“打开助手”切到侧边栏，收起后再打开可恢复原运行。用页面内的 A08、B09 按钮切换设备，按需选择会话策略。

- “按设备关联”用车间和设备编号找回会话。
- “全局会话”沿用同一历史，新问题携带当前设备，重试仍指向原问题的设备。
- “每次新建”进入另一设备时换键，首次发送才创建会话。

三种策略都可通过“选择共享会话”改选历史。关联只保存在当前应用实例内，刷新后可从共享历史找回会话。策略不改变访问权限。

在已安装依赖的 `frontend/` 运行 `npm run test:e2e -- tests/business` 验证设备入口。默认的 `tests/chat.spec.ts` 使用最小应用的聊天首页，在未覆盖的模板上运行。

## 设备工具约定

部署时将 `equipment` 绑定到登记的精确版本。业务预查和模型查告警分别使用以下范围。

```json
{
  "equipment": {
    "version": "1.2",
    "tools": ["status", "alarms"],
    "modelTools": ["alarms"]
  }
}
```

两项工具都只接收 `workshop_id` 和 `device_id` 两个字符串。服务端须在读取时检查当前设备权限。告警工具返回的内容会交给模型并公开展示。

状态工具需要在 MCP 的 `structuredContent` 中提供非空字符串 `status`。该字段和设备标识会交给模型。其他字段和文本块只供内部使用。若服务端把普通字典转成了文本，预查会失败。可以显式返回结构化结果。

```python
from mcp.types import CallToolResult


def status(workshop_id: str, device_id: str) -> CallToolResult:
    # 从已授权的设备读取状态后，仅在 status 中放入允许模型使用的内容。
    return CallToolResult(content=[], structured_content={"status": "主轴过热"})
```

复制示例后，在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_precheck.py` 可离线验证预查、重试与告警权限。

## 验证交付

在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -k business.test_`，用本地替身验证设备查询、归档和报修。按[发布指南](../../docs/releases/README.md#发布应用)提交业务目录和应用版本、打标签并构建镜像。部署时设置 `AGENT_IMAGE`，执行 `docker compose up --no-build --pull never -d`。

1. 将 `GET /api/health` 的 `app`、`version`、`template_version` 与 `application.json` 的名称、版本和基线版本比对。打开 A08 页面，确认同源加载 `/business/equipment.svg`。后端提示词来自 `backend/app/business/prompt.md`。
2. 选择“全局会话”，打开助手，发送“请查询告警并分析它为什么报警”。收起再打开，确认继续同一轮。以 `POST /api/runs` 返回的 `run_id` 查询 `GET /api/runs/{run_id}`，核对业务预查的公开字段 `state` 和模型选择的 `alarms`。设备页的模拟温度独立于 MCP 返回值。
3. 等待 `completed`，查询 `GET /api/business/reports/{run_id}`。核对会话、设备、回答和空的 `order_id`。继续整句发送“请报修”或“报修”（不加标点），报告应包含工单编号。切到 B09，重试刚才的报修，确认新报告仍属于 A08，运行编号变化，工单编号相同。手动新问会另建工单，参见[工单核对](orders.md)。
4. 重启应用，复查报告和 `GET /api/sessions/{session_id}`。HTTP 续问时随 `input` 和 `session_id` 传入 `"context":{"workshop_id":"W01","device_id":"A08"}`。省略设备上下文只做普通聊天，无报告或工单，查询该轮报告返回 404。

示例只模拟 W01 的 A08、B09 共享访问，所有可访问部署的用户均可操作这两台模拟设备。接入实际设备前，请替换为基于可信身份的授权检查。删除会话不会删除报告或工单。
