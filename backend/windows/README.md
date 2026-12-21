# Windows 后端命令

在 Windows PowerShell 5.1 或 PowerShell 7 中使用 Python 3.13 和 uv，无需 WSL 或 Docker。先在服务根目录将 `.env.example` 复制为 `.env.local` 并填写模型配置。已有文件直接编辑。

```powershell
.\dev.ps1
.\dev.ps1 install
.\dev.ps1 start
.\dev.ps1 status
.\dev.ps1 logs
.\dev.ps1 test -q tests/framework/fast -k dependency_matrix
.\dev.ps1 restart
.\dev.ps1 stop
```

Windows 用 `.venv-windows`，与 Linux 的 `.venv` 分开。后台进程由独立作业对象管理，不注册系统服务。启动失败先查看 `.runtime/windows/` 下的 `service.log` 和 `worker.log`。身份不匹配时核实进程和原服务目录，不要直接删除记录。

同一环境可重复启动。修改 `SERVER_HOST`、`SERVER_PORT` 或 `AGENT_API_PREFIX` 后用 `.\dev.ps1 restart`，切换到测试环境用 `.\dev.ps1 restart test`。旧记录缺少监听信息时，重复启动也会提示重启。

[命令与停服要求](../AGENTS.md#验证与启停)适用于两端。旧入口仍接受 `.\windows\install.ps1 -RefreshLock` 和 `.\windows\start.ps1 local -ShowModelRequests`。Windows 只做开发和验证，正式发布在 Linux 执行。
