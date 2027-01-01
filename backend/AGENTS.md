# Agent 后端

本目录是自包含的后端服务根目录。业务代码与业务测试分别位于 `app/business/`、`tests/business/`，框架代码与框架测试位于 `app/framework/`、`tests/framework/`。所有开发、测试和部署命令均在本目录内执行，配置、运行记录与依赖环境都保存在目录内。

## 环境

`startup.json`（v2）声明全部框架和业务输入项，`.env.example` 仅保留已核对的公开默认值与注释，改动配置项时须同步更新声明、样例及对应测试。`APP_ENV` 由命令参数或进程环境指定（默认 `local`），禁止写入配置文件。`local` 与 `test` 默认分别读取 `.env.local`、`.env.test`，`production` 默认只读取进程变量与声明默认值；若进程显式指定 `APP_ENV_FILE`，则只读该文件且不可读即中止。同名进程变量优先，显式空值不回退默认值。所有私有环境文件、`.startup/` 目标绑定、证书与同步状态均不随制品交付。

后端默认使用 PostgreSQL，按[单账号 PostgreSQL 审阅规则](app/framework/db/protocol_v2/README.md)配置分字段和目标文件；仅在本机独立单进程调试时可显式选择 `DATABASE_TYPE=sqlite` 与 `AGENT_AUTH_MODE=development`。`test` 和 `production` 强制正式认证，默认执行只读结构校验（`validate`）。

## 验证与启停

以下操作在含测试的服务根目录执行，需准备 Python 3.13 与 `uv`（Linux 另需 Bash、`flock`、`setsid`、`curl`；Windows 原生使用 PowerShell）。双端各自在 `.venv/` 安装锁定依赖，仅在依赖变更后执行 `install --refresh-lock` 刷新锁文件。

统一通过 `service.sh` 或 `service.ps1` 执行开发命令。平台实现位于 `scripts/linux/` 和 `scripts/windows/`，Windows 脚本测试位于 `scripts/windows/tests/`，生产部署模板位于 `deploy/`。

| 操作 | Linux | Windows PowerShell |
| --- | --- | --- |
| 查看帮助 | `bash service.sh` | `.\service.ps1` |
| 独立检出生成三套配置并装依赖（不连库） | `bash service.sh setup local` | `.\service.ps1 setup local` |
| 同步本机缺项并保留手工配置 | `bash service.sh update local` | `.\service.ps1 update local` |
| 安装锁定依赖 | `bash service.sh install` | `.\service.ps1 install` |
| 离线预检 | `bash service.sh check local --json` | `.\service.ps1 check local -json` |
| 受控准备（含数据库核准与迁移） | `bash service.sh prepare local` | `.\service.ps1 prepare local` |
| 前台运行 | `bash service.sh run` | `.\service.ps1 run` |
| 后台启动 | `bash service.sh start` | `.\service.ps1 start` |
| 查看后台状态 | `bash service.sh status` | `.\service.ps1 status` |
| 跟随后台日志 | `bash service.sh logs` | `.\service.ps1 logs` |
| 重启后台服务 | `bash service.sh restart` | `.\service.ps1 restart` |
| 停止后台服务 | `bash service.sh stop` | `.\service.ps1 stop` |
| 按条件选跑测试 | `bash service.sh test -q -k dependency_matrix` | `.\service.ps1 test -q -k dependency_matrix` |
| 服务全量离线验证 | `bash service.sh verify` | `.\service.ps1 verify` |
| 清理检查缓存 | `bash service.sh clean` | `.\service.ps1 clean` |

`run`、`start` 和 `restart` 默认使用 `local`，可指定 `test`。仅在 `local` 且 `AGENT_AUTH_MODE=development` 时可追加 `--show-model-requests`。调试只输出运行代号、序号、阶段及计数。禁止在终端和后台日志输出请求正文、工具参数、模型响应和凭据。

- `run` 在当前终端前台输出日志，按 Ctrl+C 停服；切换前台前先用 `stop` 停掉已有后台实例。
- `start` / `restart` 实时打印启动日志并在健康检查通过后返回实际监听 PID、环境和健康地址。同环境与监听参数下重复 `start` 会复用健康进程；修改配置后须执行 `restart`（停旧前预检依赖锁、鉴权模式和监听参数）。
- `status` 核验后台进程归属和健康状态（就绪返回 0，无实例返回 3）。
- `logs` 输出后台日志末尾 100 行并持续跟随（Ctrl+C 仅退出查看）。Linux 日志位于 `.runtime/<项目名>.log`，Windows 位于 `.runtime/windows/service.log`（后台管理进程异常另见 `.runtime/windows/worker.log`）。
- 日常验证直接用 `test` 传入 pytest 路径或筛选条件（无需停服，未选中用例返回非零）。`install`、`verify` 与 `clean` 执行前先停服；`verify` 校验依赖锁并运行框架、业务及服务脚本测试，模板仓发版测试单独执行；`clean` 只清理缓存，保留 `dist/`、配置、依赖与运行记录。

## Linux 生产运行与发布

在业务源码目录或解压后的正式源码包中，使用非特权账号安装并运行服务。通过 `APP_ENV_FILE` 或进程环境变量提供正式认证策略、模型配置和 PostgreSQL 连接，并将 `AGENT_WORKSPACE_DIR` 指向版本目录外的持久工作区（确保运行账号可读写工作区及 `.runtime/`）：

```sh
bash service.sh install production
bash service.sh check production
bash service.sh start production
```

`install production` 只安装锁定的运行依赖，离线部署时追加 `--wheels /srv/wheels`。`run`、`start`、`restart` 的 `production` 模式均会在启动前自动预检；需要开机自启和自动拉起时，按 `deploy/source/agent.service.in` 配置 systemd 托管 `bash service.sh run production`。

正式制品在 Linux 业务仓从 Git 标签通过 `python scripts/release.py` 构建，可选 `--artifact source`（附带 `service.sh`）或 `--artifact image`（附带生产 Compose 目录和 `deploy.sh`）。
