# 05 跨入口验收与部署迁移

Status: needs-info

负责人：跨入口验收工单实施者。

共享接口：使用 03 的浏览器入口及 04 的公开 API，复用同一测试数据库，按验收项记录结果。

Blocked by: 03、04

设计依据：[前后端设计](../design.md)的「测试设计、实施前准备与验证」。

从同一应用的浏览器、脚本和 Compose 验证 API 替换、上下文及恢复行为，迁移文档与客户端。

## 验收

- [x] 双向追问、并行会话、交错工具和断线恢复端到端验证。
- [ ] 后端单测、前端构建、Playwright、镜像探针与 Compose 联调记录。
- [ ] 核对镜像增量、重启后查询和部署配置，记录验收结果。

## 验证记录

- 在 `frontend/` 运行 `npm run test:e2e`，构建成功，Chromium 7 项通过。网页调用同源 HTTP、真实 Agent Service、文件 SQLite 与确定性模型；两种入口均从对方发起的会话继续提问。验证共享列表、复制直达链接、刷新与前进后退不增轮、会话删除、A 流式回答时在 B 提问并返回 A 恢复、活动冲突、截断重试、长回答追问。并发调用同名工具时，Jade 已返回、Amber 仍执行；刷新并放行后，各调用 ID 只显示各自的结果。
- 合入集成分支后，在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，86 项中 85 项通过，真实 PG 验收跳过；在 `frontend/` 运行 `npm run test:contract`，11 项通过，并复跑 `npm run test:e2e`，7 项通过。
- `python -B -m unittest discover -s scripts/tests` 运行 5 项，其中 4 项通过，Docker 发布验收未启用。生产镜像探针的两阶段脚本另用两个独立 Uvicorn 进程、同一测试文件库和默认零工具运行通过；验证受理、游标 SSE、按 ID 查询、重启恢复上下文及共享删除。
- PostgreSQL 实测待可用的 TLS 测试连接。可达实例未协商所需 TLS，目前没有明文连接授权。使用已迁移的独立测试库时，在 `frontend/` 设置 `BROWSER_TEST_POSTGRESQL_URL` 后运行 `npm run test:e2e`；完整发布验收需要 `RUN_IMAGE_RELEASE_TEST=1`、`RUN_FULL_IMAGE_RELEASE_TEST=1` 与容器可达的 `IMAGE_TEST_POSTGRESQL_URL`。生产部署保持外置 PG，文件库仅用于测试。
- 同条件镜像基线为 465274761 字节，功能镜像初测 689141803 字节。最终镜像与真实 PostgreSQL Compose 重启联调由集成验收复核。
