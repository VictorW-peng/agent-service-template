# 05 跨入口验收与部署迁移

Status: done

负责人：跨入口验收工单实施者。

共享接口：使用 03 的浏览器入口及 04 的公开 API，复用同一测试数据库，按验收项记录结果。

Blocked by: 03、04

设计依据：[前后端设计](../design.md)的「测试设计、实施前准备与验证」。

从同一应用的浏览器、脚本和 Compose 验证 API 替换、上下文及恢复行为，迁移文档与客户端。

## 验收

- [x] 双向追问、并行会话、交错工具和断线恢复端到端验证。
- [x] 后端单测、前端构建、Playwright、镜像探针与 Compose 联调记录。
- [x] 核对镜像增量、重启后查询和部署配置，记录验收结果。

## 验证记录

- 在 `frontend/` 运行 `npm run test:e2e`，构建成功，Chromium 7 项通过。网页调用同源 HTTP、真实 Agent Service、文件 SQLite 与确定性模型；两种入口均从对方发起的会话继续提问。验证共享列表、复制直达链接、刷新与前进后退不增轮、会话删除、A 流式回答时在 B 提问并返回 A 恢复、活动冲突、截断重试、长回答追问。并发调用同名工具时，Jade 已返回、Amber 仍执行；刷新并放行后，各调用 ID 只显示各自的结果。
- 合入集成分支后，在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，86 项中 85 项通过，真实 PG 验收跳过；在 `frontend/` 运行 `npm run test:contract`，11 项通过，并复跑 `npm run test:e2e`，7 项通过。
- `python -B -m unittest discover -s scripts/tests` 运行 5 项，其中 4 项通过，Docker 发布验收未启用。生产镜像探针的两阶段脚本另用两个独立 Uvicorn 进程、同一测试文件库和默认零工具运行通过；验证受理、游标 SSE、按 ID 查询、重启恢复上下文及共享删除。
- 已在真实 PostgreSQL 上运行后端 93 项测试及 Chromium 7 项回归，全部通过。前端执行 `npm run test:e2e` 同时通过 TypeScript 检查和生产构建。远程库首轮有 6 项超过默认断言时限，调整 PG 测试等待时间后全量复跑通过。
- 评审修复后的集成提交 `ee99662` 已复验。后端 `uv run --locked python -m unittest discover -s tests` 共 93 项，92 项通过，1 项 PG 专用测试跳过。`uv run --locked python tests/check_restart.py` 的四个强制退出窗口均通过，分别连续重启两次。前端 `npm run test:e2e` 的 7 项和 `npm run test:contract` 的 11 项均通过，两条命令均完成生产构建。启用 WSL Docker 的轻量发布回归 `python -B -m unittest discover -s scripts/tests` 5 项通过。
- 真实配置的模型在文件 SQLite 的完整应用路径中完成两轮零工具问答。第二轮凭会话 ID 取回首轮随机标记，核对起始运行 ID 后删除会话。
- 用相同的 Python 3.13、Node 24 Alpine 基础镜像比较构建。基线 465,274,761 字节，最终功能镜像 689,147,083 字节，增加 213.5 MiB，包含 Agent Service 和 SQL 存储依赖。`docker compose config --quiet` 通过。实际 Compose 容器使用配置的 PostgreSQL 和真实模型，健康接口报告版本 0.1.0，工具列表为空。通过 Chromium 发送带随机标记的首问，执行 `docker compose restart app` 后核对原回答及上下文指针，再以 API 续问。响应包含原标记、起始运行 ID 正确，页面订阅同步收到回答，随后删除会话。

- [x] 复审补验：独立空库、旧库升级、双账号及 Compose 自动迁移和重启续问。

2026-12-12　集成代码 4af1ffb。在 backend/ 设置测试库连接后，uv run --locked python -m unittest discover -s tests 106 项全部通过；uv run --locked python tests/check_restart.py --postgres 的 accepted、partial、sdk-saved、committed 全部通过。在 frontend/ 执行 npm run test:contract、npm run test:e2e，生产构建成功，Chromium 契约 13 项、PostgreSQL 端到端 7 项通过。

双账号 Compose 从独立的 PG 15.20 空业务库直接执行 docker compose up -d --wait，未预先运行迁移命令。app_agent 在两个 schema 的 CREATE 均为假，未拥有 schema 或其中的表；两个版本表无 INSERT、UPDATE、DELETE，事件表无 UPDATE。暂时撤销 messages.INSERT 后服务拒绝启动并指明所缺权限，授权恢复后复验通过。页面首问调用真实模型，docker compose restart app 后 API 凭原会话续问取回随机标记，页面同步收到回答，删除成功。既有测试库的 owner 升级在另一个会话中复验，详见工单 01。
