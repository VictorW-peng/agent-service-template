Status: done

# 独立模板一键联调入口

基线 `f13cc6e`，分支 `feat/project-environment`。模板仓根目录新增 `dev.ps1` 与 `dev.sh`（仅留在模板仓，不随业务派生交付），统一协调 `backend` 与 `test-host` 的本机回环联调。独立 Git 检出 `local` 默认仍为 PostgreSQL，仓根入口继续通过 `backend/service.*` 引导 PostgreSQL 准备与目标核准；显式选择 `DATABASE_TYPE=sqlite` 才无需外部数据库。`backend/` 侧 `update local`、整合实启与 PR 验证由协调者负责；本规格覆盖仓根 `dev.*`、根 `scripts/` 辅助、`test-host` 配置与相关说明。

## 验收标准

- [x] A1　仓根 `dev.ps1`（Windows）与 `dev.sh`（Linux）提供 `update`、`start`、`status`、`stop`、`restart` 及无参只读帮助，仅限独立模板仓本机 `local`（可选 `local` 及 `start`/`restart` 的 `--show-model-requests`），拒绝非 `local`、`APP_ENV_FILE`、短任务凭据与已装配项目。
- [x] A2　`dev start` 委托 `backend/service.* start local` 并在后台托管 `test-host`（仅监听 `127.0.0.1`），首次或锁文件变更时按 `test-host/package-lock.json` 执行 `npm ci`，重复执行复用已就绪受管实例，配置端口/前缀变更时提示 `restart`。`dev update` 映射 `backend/service.* update local` 并按锁补齐 `test-host` 依赖与默认端口配置，绝不启动服务。
- [x] A3　`test-host/.env.example` 提供本机端口与前缀示例；缺省 `test-host/.env.local` 在通过 Git 忽略/未跟踪校验后自动按默认 `15001`/`15002`（或当前受管本机后端端口与前缀）生成；已有 `test-host/.env.local` 保留原值不改写，不复制也不向 `npm`/`vite` 传递任何后端凭据。
- [x] A4　`dev status` 只读返回两端状态（均就绪 0、均停止 3、部分/异常/陈旧/不匹配 1）；`dev stop` 核验进程归属后安全停止受管 `test-host` 与 `backend`，不终止其他服务，归属不匹配或超时保留记录；单跑 `backend/service.* start local` 仍不受影响。
- [x] A5　业务派生无侵入（仅挂载 `backend/` 与 `frontend-module/`），模板发布检查放行公开 `test-host/.env.example` 并继续拒绝 `test-host/.env.local` 等私有文件。

见 [设计](design.md) 与 [实施工单](issues/01-template-dev-host.md)。

独立模板已通过本机基本对话验收。详见[复核记录](review.md#本机开发范围复核)，原生 Linux 双端联调另验。
