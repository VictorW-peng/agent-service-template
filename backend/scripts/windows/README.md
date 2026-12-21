# Windows 后端命令

在 Windows PowerShell 5.1 或 PowerShell 7 中使用 Python 3.13 和 uv，无需 WSL 或 Docker。先在服务根目录将 `.env.example` 复制为 `.env.local` 并填写模型配置。已有文件直接编辑。

```powershell
.\dev.ps1
.\dev.ps1 install
.\dev.ps1 run    # 前台运行，按 Ctrl+C 停服
.\dev.ps1 start
.\dev.ps1 status
.\dev.ps1 logs   # 跟随最近 100 行及后续日志，按 Ctrl+C 退出查看
.\dev.ps1 test -q tests/framework/fast -k dependency_matrix
.\dev.ps1 restart
.\dev.ps1 stop
.\dev.ps1 build test
```

`install` 在服务根目录创建或复用 `.venv`，后续命令直接调用 `.venv\Scripts\python.exe`，无需手动激活。后台进程由独立作业对象管理，不注册系统服务。启动失败先查看 `.runtime/windows/` 下的 `service.log` 和 `worker.log`。身份不匹配时核实进程和原服务目录，不要直接删除记录。

日常前台调试用 `.\dev.ps1 run`，终端持续显示服务输出。若有后台实例，先执行 `.\dev.ps1 stop`。

`start` 和 `restart` 启动新进程时，终端实时显示本次启动日志。就绪后返回命令行，服务继续在后台运行。`start` 和 `status` 显示实际监听端口的 Python 进程 PID。`logs` 持续读取 `.runtime/windows/service.log`，退出查看不影响服务。停止后台服务用 `.\dev.ps1 stop`。

同一环境和监听配置下重复启动只显示当前状态。修改 `SERVER_HOST`、`SERVER_PORT` 或 `AGENT_API_PREFIX` 后用 `.\dev.ps1 restart`，切换到测试环境用 `.\dev.ps1 restart test`。旧记录缺少监听信息时，重复启动也会提示重启。

[命令与停服要求](../../AGENTS.md#验证与启停)适用于两端。Windows 只做开发和验证，正式发布在 Linux 执行。
