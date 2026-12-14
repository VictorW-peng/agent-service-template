# 设备巡检示例

在最小应用的独立副本中，将本目录的 `backend/` 和 `frontend/` 分别合并到仓库根目录下的同名目录。示例会覆盖 `backend/app/business/__init__.py` 和 `frontend/src/business/App.tsx`，已有定制请手工合并。

按根目录 README 启动应用。从 `/` 进入 `/equipment/A08`，页面从 `GET /api/business/devices` 读取模拟数据。导航中的完整对话指向 `/chat`，会话仍可通过 `/chat/{session_id}` 打开。

在已安装依赖的 `frontend/` 运行 `npm run test:e2e -- tests/business` 验证设备入口。默认的 `tests/chat.spec.ts` 使用最小应用的聊天首页，在未覆盖的模板上运行。
