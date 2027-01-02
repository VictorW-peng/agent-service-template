# Windows 后端命令

在 Windows PowerShell 5.1 或 PowerShell 7 中使用 Python 3.13 和 uv，无需 WSL 或 Docker。以下命令都在服务根目录执行。

## 首次安装

```powershell
.\service.ps1
.\service.ps1 setup local
```

拉取代码后可用 `.\service.ps1 update local` 补齐三套配置的缺项，保留已有值。依赖已按锁安装时跳过重装，需要更换依赖时先停止服务。日常 `start local` 和 `run local` 也会补齐缺项。

独立 Git 检出可用 `setup`（默认 `local`）生成三套私有环境文件并安装依赖，供 IDE 使用。确保 `python` 指向 3.13，按提示填写本地缺项。此命令不连接数据库，不启动服务。仅安装依赖时用 `.\service.ps1 install`。后续命令直接调用 `.venv\Scripts\python.exe`，无需手动激活。

也可直接执行 `run` 或 `start`。缺少任一环境文件或上次初始化待继续时，会先初始化并按需运行 `prepare local`。失败后修正配置，再执行原命令。已装配项目使用项目根入口。指定 `APP_ENV_FILE` 时不使用 `setup`。迁移和运行均使用同一应用数据库账号。一次性首管文件仅提供给 `admin-init`，用后撤除。

## 前台调试

若有后台实例，先执行 `.\service.ps1 stop`。然后在当前终端运行服务。

```powershell
.\service.ps1 run
```

日志持续显示在当前终端。另开一个终端调用 API，调试结束后回到原终端按 Ctrl+C 停服。

## 后台运行

```powershell
.\service.ps1 start
.\service.ps1 status
.\service.ps1 logs
```

`start` 和 `restart` 启动新进程时，终端实时显示本次启动日志。就绪后返回命令行，服务继续在后台运行。`start` 和 `status` 显示实际监听端口的 Python 进程 PID。`logs` 显示 `.runtime/windows/service.log` 的最近 100 行并持续跟随。按 Ctrl+C 只退出查看，停止后台服务用 `.\service.ps1 stop`。

同一环境和监听配置下重复启动只显示当前状态。修改 `SERVER_HOST`、`SERVER_PORT` 或 `AGENT_API_PREFIX` 后用 `.\service.ps1 restart`，切换到测试环境用 `.\service.ps1 restart test`。

后台进程由独立作业对象管理，不注册系统服务。启动失败先查看 `.runtime/windows/` 下的 `service.log` 和 `worker.log`。身份不匹配时核实进程和原服务目录，不要直接删除记录。

## 验证与清理

运行期间可以在另一个终端选跑测试，例如 `.\service.ps1 test -q tests/framework/fast -k dependency_matrix`。停服后可用 `.\service.ps1 verify` 执行服务内全量测试，或用 `.\service.ps1 clean` 清理检查缓存，保留 `dist/`。完整命令见[验证与启停](../../AGENTS.md#验证与启停)。Windows 仅支持 `local` 和 `test`。生产运行和正式打包在 Linux 执行。
