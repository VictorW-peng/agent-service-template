# SDK 集成验收

Status: ready-for-agent

Blocked by: 无

负责人：集成。按[规格](../spec.md)和[设计](../design.md)测试设计核对部署说明、回归和现场证据。

- [x] 锁文件、部署迁移说明与后端全量回归。
  - 2026-12-09 在 `backend/` 执行 `uv lock --check` 通过，`uv run --locked python -B -m unittest discover -s tests` 全部 60 项通过。核对了 [README](../../../README.md#sdk-连接与迁移)、环境变量模板和 SDK 适配器的地址、上下文、gRPC 端口、认证迁移和端点凭据限制。另用 `uv run --locked python -B -` 复用 `CatalogTests` 替身，将恢复间隔设为 10 毫秒，健康空闲 80 毫秒后配置读取与服务查询仍各一次。同一订阅收到下线通知后旧调用被拦截，恢复通知后新调用成功，全程只读一次配置。
- [ ] Python 3.13 容器安装、启动、重启与连接。
- [ ] 真实配置发布、回调与两条调用路径。
- [ ] 真实同版本登记变更、升级与回滚。
