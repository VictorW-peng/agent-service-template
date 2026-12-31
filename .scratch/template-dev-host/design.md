# 独立模板一键联调设计

规格：[spec.md](spec.md) · 实施工单：[01-template-dev-host.md](issues/01-template-dev-host.md)

## 模块划分与职责边界

- **仓根薄入口**：`dev.ps1`（Windows PowerShell 5.1/7）与 `dev.sh`（Linux Bash，LF，`0755`）。无参直接输出帮助并退出 0，不创建任何文件；检查辅助脚本存在且非符号链接/junction 后，调用本机 Python 3.13（`-I -B -X utf8`）执行 `scripts/template_dev.py`。
- **精简共享引擎**：`scripts/template_dev.py`（Python 3.13 标准库，无 ctypes/Job Object 复制）。
  - 仓库与环境护栏：要求 `backend/template.json` 与 `test-host/package.json` 存在且无 `project-manifest.json`；仅允许本机 `local`，拒绝非 `local` 的 `APP_ENV`、`APP_ENV_FILE` 与短任务凭据变量。
  - 后端委托与复用：`start` 先查询 `backend/service.* status`，已就绪的 `local` 实例直接复用，不重复触发 `start`；未运行时继承交互终端调用 `backend/service.* start local`（保持默认 PostgreSQL 引导与显式 SQLite 行为）；非 `local` 或异常状态直接报错而不误停已有服务。`update` / `restart` / `stop` / `status` 分别委托给 `backend/service.*` 对应命令，不解析也不复制 `backend/.env.local` 凭据。
  - 测试宿主配置与凭据隔离：读取并校验 `test-host/.env.local` 的 4 个非敏感键（`BROWSER_HOST_PORT`、`BROWSER_PORT`、`AGENT_PROXY_PREFIX`、`AGENT_API_PREFIX`，默认 `15001`、`15002`、`/api/agent`、`/api`）。缺失时先通过 Git 索引/忽略检查，再以 `O_CREAT | O_EXCL` 原子生成；已有文件保留原值。启动 `npm ci` 与单进程 `node vite.js` 时只构造最小白名单环境变量，不传递任何后端凭据；对 `vite` 强制 `NO_PROXY=127.0.0.1,localhost`。
  - 依赖按锁补齐：`start`/`restart` 在缺少 `test-host/node_modules/vite/bin/vite.js` 或已记录锁哈希变更时运行 `npm ci`；`update` 要求 `test-host` 未运行，按 `package-lock.json` 的 SHA-256 戳（`.runtime/dev-host/npm-lock.sha256`）补齐依赖且绝不启动服务。
  - 托管进程与安全停止：直接运行 `node test-host/node_modules/vite/bin/vite.js --host 127.0.0.1 --port <port> --strictPort`（无 `npm` 包装），状态按平台隔离于 `.runtime/dev-host/windows/` 与 `.runtime/dev-host/linux/`。
    - Windows：通过 `Win32_Process` 核验 PID、精确 `CreationDate`、可执行路径与命令行中的本仓 `vite.js` 与端口后，仅对该受管进程树执行 `taskkill /PID <pid> /T /F`。
    - Linux：以 `start_new_session=True` 启动并写入 `AGENT_TEMPLATE_DEV_HOST_ROOT` 与随机 `AGENT_TEMPLATE_DEV_HOST_TOKEN`，核验 `/proc/<pid>/stat` 启动时间、会话 ID 与 `/proc/<pid>/environ` 归属后再向进程组 `-pid` 发信号。
- **测试宿主与发布检查**：
  - 新增 `test-host/.env.example`，在 `test-host/vite.config.ts` 显式绑定 `host: "127.0.0.1"` 并校验 `BROWSER_PORT` 为 `1..65535` 整数。
  - `scripts/release_template.py` 放行 `test-host/.env.example`，继续阻断 `test-host/.env.local` 及其他私有文件；同步补充 `scripts/tests/test_release_template.py`。

## 验证策略

在 `.scratch/template-dev-host/test_template_dev.py` 中使用隔离临时 Git 仓库、替身 `backend/service.*`、替身 `npm` 与真实 `node` 运行的本地 HTTP 200 替身 `vite.js`（动态空闲端口）完成离线回归，重点覆盖就绪探测、已有 `local` 后端复用且启动失败不误停、代理端口配置与保留、凭据脱敏隔离、安全停止不误杀及锁文件更新；另运行 `scripts/tests/test_release_template.py` 与 `test-host` 导入/类型检查。
