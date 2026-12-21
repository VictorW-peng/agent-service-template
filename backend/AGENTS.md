# Agent 后端

本目录是完整服务根目录。业务代码和测试分别放在 `app/business/`、`tests/business/`，框架及其测试位于 `app/framework/`、`tests/framework/`。从本目录执行命令，配置、运行文件和依赖均放在目录内。

## 环境

运行配置只提交带注释的 `.env.example`。本机调试可复制为 `.env.local`，填写模型配置，保留示例中的 `AGENT_AUTH_MODE=development`。示例不参与加载。

进程变量 `APP_ENV` 选择 `local`（默认）、`test` 或 `production`，不要写入文件。只加载对应的 `.env.local`、`.env.test` 或 `.env.production`，同名进程变量优先。可完全通过进程注入。三个私有文件均不提交、不打包。`test` 和 `production` 禁用 `development`，仅允许 `AGENT_AUTH_MODE=required`（代码默认值），须接入正式鉴权。生产服务由部署平台托管。

## 验证与启停

需要 Python 3.13 和 uv。Linux 另需 Bash、flock、setsid、curl。安装使用锁定依赖，修改依赖后用 `install --refresh-lock` 刷新锁文件。验证在含测试的源码树内执行。

日常开发和修复先用 `uv run --locked pytest -q <测试文件或节点>` 验证受影响的行为。只改 Windows 或 Linux 脚本时，只在对应平台选例。共享配置或启停逻辑影响两端时，两端分别检查变化的场景。需要验证真实进程行为时再执行对应的启停命令。

下表的 `verify` 会运行本服务的完整离线测试，要求先停止脚本管理的服务。日常选例无需执行 `verify`，也无需为此停服。

| 操作 | Linux | Windows PowerShell |
| --- | --- | --- |
| 安装 | `bash install.sh` | `.\windows\install.ps1` |
| 服务全量离线验证 | `bash verify.sh` | `.\windows\verify.ps1` |
| 构建生产源码包 | `bash build.sh production` | `.\windows\build.ps1 production` |
| 启动 | `bash start.sh local` | `.\windows\start.ps1 local` |
| 重启 | `bash restart.sh local` | `.\windows\restart.ps1 local` |
| 停止 | `bash stop.sh` | `.\windows\stop.ps1` |
| 清理构建与检查缓存 | `bash clean.sh` | `.\windows\clean.ps1` |

启动和重启可将 `local` 换为 `test`。仅在本地开发临时调试时追加 `--show-model-requests`，请求可能包含敏感信息，会写入 `.runtime/` 下的日志。
