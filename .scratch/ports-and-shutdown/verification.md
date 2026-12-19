# 验收记录

2026-12-19 在 Windows 工作区验证。初始基线为 `69a003b`，后续工作区另有独立的 MCP 修复 `92d6796`。本次验证对象为未提交的端口、退出和双镜像改动。工具为 Python 3.13、uv 0.9.26、Node.js 24.18.0、npm 11.11.0、WSL Docker Engine 29.9.3 与 Compose 5.7.1。

## 退出与端口

- [x] 在 `backend/` 单独运行 `uv run --locked python -m unittest discover -s tests`，共 283 项，277 项通过，6 项因未配置 PostgreSQL 测试库跳过。首次验证发现入口依赖不符合约定、慢读测试内存 SQLite 写入竞争，已分别改用启动装配接口和明确的批次提交边界。并行验证时有一个 1 秒归档超时用例失败，单独运行 `uv run --locked python -m unittest discover -s tests -p test_archive.py` 的 13 项和最后的全量测试都通过，未更改归档时限。
- [x] 在 `backend/` 用 `uv run --locked uvicorn app.main:app --port 8000 --workers 1` 和原 Vite 配置复现。无会话时正常退出，有 SSE 时直连和代理都停在 `Waiting for connections to close`。4 秒后测试客户端主动断开，后端才完成清理。
- [x] 改用 `uv run --locked python -m app.serve`，在独立 Windows 控制台发送一次 Ctrl+C。保持前端和订阅客户端运行到后端退出。离线模型、SQLite、同一工作区连续复测，直连、经 Vite、生成中和无会话分别用时约 1.26、1.17、1.26、1.43 秒。每次可复用端口，重启后两次已完成回答保持原状，中断的回答保留已保存正文。
- [x] 从根目录运行 `python scripts/dev.py frontend --start` 和 `python scripts/dev.py backend --start`。前端在隔离副本安装依赖，默认打开 15001，能经代理访问 15002。复测 `npm run dev` 配合后端脚本，生成中及空闲时 Ctrl+C 均正常清理，脚本退出码为 0。
- [x] `backend/` 运行 `uv run --locked python -m unittest discover -s tests -k test_shutdown -k test_imports -k test_live_stream -k test_committed_stream`，29 项通过。进程测试覆盖空闲 SSE、只发半个请求体的客户端。后者触发 Uvicorn 的 2 秒 HTTP 清理超时，随后进入应用清理。
- [x] `backend/` 运行 `uv run --locked python tests/check_restart.py`，SQLite 的 5 个强制退出窗口通过。
- [x] `frontend/` 运行 `npm run test:e2e`，包含构建、类型检查和浏览器回归，33 项通过。构建提示部分产物大于 500 kB。

## 部署和交付

- [x] 用 `docker build --target frontend` 和 `docker build --target backend` 分别构建。在本次 Linux 环境中，Docker 列出的前端镜像约 103 MB、后端约 689 MB。前端新增 Nginx 及单独的健康检查，离线包压缩后体积与镜像显示值不同。
- [x] 使用临时配置核对 `docker compose config --format json`。默认端口为 15001、15002，文件覆盖为 15101、15102，环境变量覆盖为 15201、15202。测试未改动仓库根目录的实际 `.env`。
- [x] 在独立 Compose 项目执行 `docker compose up --wait --no-build --pull never -d`，核对网页、会话深链接、静态资源及缺失路径、同源 API 和后端直连。检查前端环境没有模型密钥。执行 `docker compose stop app` 后网页仍可打开，重新启动后 API 恢复。使用两组带有不同版本标记的本地测试镜像演练成对更新和回滚，核对页面标记及 API 版本。
- [x] 从根目录运行 `python -m unittest discover -s scripts/tests`，设置 `AGENT_DOCKER_WSL=1`、`RUN_IMAGE_RELEASE_TEST=1`、`RUN_FULL_IMAGE_RELEASE_TEST=sqlite`，未设置 `TEST_IMAGE_REGISTRY`。10 项通过。再次用 `-k test_real_image_delivery` 验证最终入口。真实构建两份同版镜像，单包导出、移除测试镜像、重新加载、离线启动，通过前端完成 SSE 及后端重启后的历史追问。远端推送冲突和半途失败使用模拟仓库测试。
- [x] `git diff --check` 通过。

## 开发自审

### 工程规范

- [x] 先前缺失的工单和验收记录已补全。[复现](issues/01-reproduce.md)、[后端退出](issues/02-shutdown.md)、[本地端口](issues/03-ports.md)、[Compose](issues/04-compose.md) 和 [发布](issues/05-delivery.md) 分别记录验收依据。
- [x] 发布集成测试只解析一次数据库模式，再传给部署检查。完整镜像与轻量测试镜像均通过本地导出和加载。

### 规格符合性

- [x] 对未发完请求体的客户端，单靠关闭 SSE 仍可能无限等待。为 HTTP 排空设置 2 秒上限，并通过真实进程测试验证仍会执行 lifespan 清理。单独的模型运行在收到停机请求时立即取消。

规范自审发现 2 项，主要缺口为实施追踪。规格自审发现 1 项，涉及停滞连接。以上均已处理。

## 未覆盖环境

- [ ] PostgreSQL 专用测试未运行，当前未指定已授权且已迁移的测试库。测试使用隔离的 SQLite 数据，未验证生产库迁移与回滚。
- [ ] 真实模型联调和外部镜像仓库推送未执行，使用本地模型替身与本地镜像验证。
