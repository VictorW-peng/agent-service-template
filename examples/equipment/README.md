# 设备巡检示例

在最小应用的独立副本中，将本目录的 `backend/` 和 `frontend/` 分别合并到仓库根目录下的同名目录。示例会覆盖 `backend/app/business/__init__.py` 和 `frontend/src/business/App.tsx`，已有定制请手工合并。

按根目录 README 启动应用。从 `/` 进入 `/equipment/A08`，页面从 `GET /api/business/devices` 读取模拟数据。导航中的完整对话指向 `/chat`，会话仍可通过 `/chat/{session_id}` 打开。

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
