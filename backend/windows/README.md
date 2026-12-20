# Windows 后端命令

使用 Windows PowerShell 5.1 或 PowerShell 7。安装 Python 3.13 与 uv 后，在服务根目录执行 `.\windows\install.ps1`，命令列表见 [AGENTS.md](../AGENTS.md)。Windows 使用独立的 `.venv-windows`，Linux 使用 `.venv`。

安装支持 `-RefreshLock`，本地调试支持 `-ShowModelRequests`。启停脚本不注册系统服务。后台进程由独立作业对象管理，进程记录和日志位于 `.runtime/windows/`。启动失败先检查 `service.log` 和 `worker.log`，再执行 `.\windows\stop.ps1` 处理记录。身份不匹配时请核实进程和原服务目录，不要直接删除记录。
