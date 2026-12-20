# Agent 后端

本目录是完整服务根目录。业务代码和测试分别放在 `app/business/`、`tests/business/`，框架及其测试位于 `app/framework/`、`tests/framework/`。从本目录执行命令，配置、运行文件和依赖均放在目录内。

## 环境

保留 `.env.local`、`.env.test`、`.env.production` 三份同键模板。凭据写到忽略提交的 `.env.<环境>.local` 或注入进程环境，进程变量优先。本地默认 `local`，`test` 和 `production` 必须在业务应用接入正式鉴权。生产服务由部署平台托管。

## 验证与启停

需要 Python 3.13 和 uv。Linux 另需 Bash、flock、setsid、curl。安装使用锁定依赖，修改依赖后用 `install --refresh-lock` 刷新锁文件。验证在含测试的源码树内执行。

| 操作 | Linux | Windows PowerShell |
| --- | --- | --- |
| 安装 | `bash install.sh` | `.\windows\install.ps1` |
| 离线验证 | `bash verify.sh` | `.\windows\verify.ps1` |
| 构建生产源码包 | `bash build.sh production` | `.\windows\build.ps1 production` |
| 启动 | `bash start.sh local` | `.\windows\start.ps1 local` |
| 重启 | `bash restart.sh local` | `.\windows\restart.ps1 local` |
| 停止 | `bash stop.sh` | `.\windows\stop.ps1` |
| 清理构建与检查缓存 | `bash clean.sh` | `.\windows\clean.ps1` |

启动和重启可将 `local` 换为 `test`。仅在本地开发临时调试时追加 `--show-model-requests`，请求可能包含敏感信息，会写入 `.runtime/` 下的日志。
