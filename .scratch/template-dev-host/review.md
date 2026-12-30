# 模板联调入口复核

2026-12-30。Neon Extra High 独立复核结果为代码评审通过，Linux 全链路验收待完成。

## 问题与修复

对 `abff772` 的复核确认了后端复用和凭据隔离，发现 Linux 主进程退出时可能漏停同组子进程。第三轮增量复核 `2ed6dbd..5c170e2`，确认发出信号前复查进程组成员及其归属，仅在确认进程组已退出后删除记录。进程刚退出导致暂时无法确认归属时可能需要重新执行停止命令，脚本保留记录。无待修阻塞项。

## 实测

- Windows 在独立 Git 副本使用本机 PostgreSQL 17.7 专库。后端 `01030fa` 和仓根 `abff772` 首次更新没有启动服务，首次启动后 `status` 就绪，重复启动复用两端 PID，Chromium 可显示缺少模型时的提示。随后正常停止。最终 `5c170e2` 副本复用该测试库，再次运行 `dev.ps1 start` 和 `status`，首页、后端 `/api/health`、代理 `/api/agent/app` 均返回 HTTP 200，`stop` 后 `status` 返回 3，Git 工作区干净。
- `5c170e2` 在 Windows 通过 7 项联调入口测试，在 WSL CentOS 10 通过同组 7 项和 4 项真实 Linux 进程组测试，覆盖主进程先退、同组子进程拒绝退出、无关 PID 和归属不明。WSL 缺少原生 Python 3.13 和 Node，仅验证脚本、委托与进程组。未实测真实模型、外部数据库和正式部署。
- PR 前按 Windows Python 3.13.9 离线锁在隔离的短路径 Git 副本运行。后端 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15` 在 `2ed6dbd` 通过 1934 项及 529 子项，46 项跳过，主要依赖 Linux、Docker、符号链接权限或专用数据库。仓根 `uv run --locked pytest -q ../scripts/tests` 在 `2ed6dbd` 和 `5c170e2` 均通过 13 项。两版之间只有仓根联调助手和进程组专项测试变化，`backend/` 无差异，沿用同一后端结果。两组均显式指定临时目录与缓存目录，不影响测试选择。
