# 设计与实施顺序

## 后端退出

按旧命令在 Windows 复现。直连和 Vite 代理都在打开 SSE 时停于 `Waiting for connections to close`，关闭订阅后才继续。Uvicorn 在 HTTP 连接结束后才进入 lifespan 清理，原来的订阅关闭发生得太晚。

由 `app.serve` 接管项目启动入口。在 Uvicorn 关闭连接之前执行 `Runs.begin_shutdown()`，结束订阅、取消任务，防止尚未完成的 HTTP 请求重新建立长连接或派发新任务。保留被取消的运行，交由 lifespan 中的 `Runs.close()` 等待清理并写入中断终态。若请求体未传完或客户端不读响应，HTTP 排空最多等待 2 秒，超时后由 Uvicorn 取消仍未结束的 HTTP 任务，再执行应用清理。运行中断不等待这 2 秒。重启恢复规则不变。

## 本地开发

先验证退出流程，再切换端口。`app.serve` 默认监听 15002，Vite 固定使用 15001 并代理 `/api`。开发脚本和 README 使用同一入口。端口冲突时 Vite 报错，避免静默切换。

## 双容器与发布

遵循 [ADR 0014](../../docs/adr/0014-frontend-backend-images.md)。`web` 的宿主端口由 `FRONTEND_PORT` 指定，`app` 使用 `BACKEND_PORT`，内部链路为 `web:80` 到 `app:8000`。原 `PORT` 迁到前端端口，原 `AGENT_IMAGE` 改为 `FRONTEND_IMAGE`、`BACKEND_IMAGE`。前端不读取后端凭据。

发布脚本核验两个角色后按需推送，阻止覆盖冲突的标签，失败时允许复用已核验的镜像。一个离线包包含同版本的两份镜像。回滚时同时恢复上一版镜像和 Compose 配置，保留后端工作卷。
