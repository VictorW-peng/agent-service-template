# Agent 后端

本目录是完整服务根目录。业务代码和测试分别放在 `app/business/`、`tests/business/`，框架及其测试位于 `app/framework/`、`tests/framework/`。从本目录执行命令，本地调试的配置、运行文件和依赖均放在目录内。

## 环境

运行配置只提交带注释的 `.env.example`。本机调试可复制为 `.env.local`，填写模型配置，保留示例中的 `AGENT_AUTH_MODE=development`。示例不参与加载。

进程变量 `APP_ENV` 选择 `local`（默认）、`test` 或 `production`，不要写入文件。只加载对应的 `.env.local`、`.env.test` 或 `.env.production`，同名进程变量优先。可完全通过进程注入。三个私有文件均不提交、不打包。`test` 和 `production` 禁用 `development`，仅允许 `AGENT_AUTH_MODE=required`（代码默认值），须接入正式鉴权。生产还须配置 PostgreSQL。

## 验证与启停

在含测试的服务源码根目录执行。需要 Python 3.13 和 uv。Linux 另需 Bash、flock、setsid、curl。Windows 原生使用 PowerShell。两端分别安装锁定依赖，修改依赖后才用 `install --refresh-lock` 更新锁。

开发命令统一从 `service.sh` 或 `service.ps1` 执行。平台实现分别放在 `scripts/linux/` 和 `scripts/windows/`，Windows 脚本测试放在 `scripts/windows/tests/`。生产部署模板放在 `deploy/`。

| 操作 | Linux | Windows PowerShell |
| --- | --- | --- |
| 查看帮助 | `bash service.sh` | `.\service.ps1` |
| 安装 | `bash service.sh install` | `.\service.ps1 install` |
| 前台运行 | `bash service.sh run` | `.\service.ps1 run` |
| 后台启动 | `bash service.sh start` | `.\service.ps1 start` |
| 状态 | `bash service.sh status` | `.\service.ps1 status` |
| 跟随后台日志 | `bash service.sh logs` | `.\service.ps1 logs` |
| 重启 | `bash service.sh restart` | `.\service.ps1 restart` |
| 停止 | `bash service.sh stop` | `.\service.ps1 stop` |
| 按名称选例 | `bash service.sh test -q -k dependency_matrix` | `.\service.ps1 test -q -k dependency_matrix` |
| 服务全量离线验证 | `bash service.sh verify` | `.\service.ps1 verify` |
| 清理检查缓存 | `bash service.sh clean` | `.\service.ps1 clean` |

`run`、`start` 和 `restart` 默认使用 `local`，可指定 `test`。仅在 `local` 且 `AGENT_AUTH_MODE=development` 时可追加 `--show-model-requests`。调试只输出运行代号、序号、阶段及计数。禁止在终端和后台日志输出请求正文、工具参数、模型响应和凭据。

`run` 在前台持续输出日志，按 Ctrl+C 停服。切换到前台前先用 `stop` 停掉已有后台服务。`status`、`logs` 和 `stop` 只管理后台实例。

`start` 和 `restart` 实时显示本次启动日志。就绪后显示实际监听端口的服务 PID、环境和健康地址，服务在后台运行，终端可继续使用。相同环境、监听地址和 API 前缀下重复启动仅显示当前状态。配置变更用 `restart`，重启前检查锁、鉴权模式和监听参数。

`status` 按后台启动记录检查进程归属与健康地址，显示同一服务 PID。已就绪返回 0，没有后台实例时返回 3。记录异常或进程未就绪时查看诊断，归属不明时保留记录并核对原服务目录。

`logs` 显示后台服务日志末尾 100 行并持续跟随，按 Ctrl+C 只退出查看。Linux 读取 `.runtime/<项目名>.log`，Windows 读取 `.runtime/windows/service.log`。Windows 后台管理进程的异常另见 `.runtime/windows/worker.log`。前台运行时直接查看 `run` 所在终端。

日常用 `test` 传入 pytest 路径、节点或筛选条件，无需停服，未选中用例返回非零。只改一个平台时只在该平台选例，共享逻辑影响两端时分别验证。`install`、`verify` 和 `clean` 前先停服。`verify` 检查锁并运行框架、业务和服务脚本测试，模板发布测试单独执行。`clean` 仅清理检查缓存，保留 `dist/`、配置、依赖和运行记录。

## Linux 生产运行与发布

在业务源码目录或解压后的正式源码包中，用非特权账号安装、启动服务。配置 `.env.production` 或注入等效环境变量，提供正式访问策略、模型配置和 PostgreSQL 连接。用 `AGENT_WORKSPACE_DIR` 指向已创建的版本目录外持久工作区，确保服务账号可读写该目录和 `.runtime/`。

```sh
bash service.sh install production
bash service.sh check production
bash service.sh start production
```

`install production` 只安装锁定的运行依赖。离线安装时追加 `--wheels /srv/wheels`，预置匹配目标平台的依赖与构建工具。`run production`、`start production` 和 `restart production` 启动前自动预检。`status`、`logs` 和 `stop` 管理直接后台启动的实例。需要开机自启、故障恢复时，可按 `deploy/source/agent.service.in` 配置 systemd，托管 `bash service.sh run production`，由 systemd 负责启停和日志。

正式打包在 Linux 的业务仓从 Git 标签执行 `python scripts/release.py`，选择 `--artifact source` 或 `--artifact image`。源码包自带 `service.sh`，镜像配套的生产 Compose 目录提供 `deploy.sh`。
