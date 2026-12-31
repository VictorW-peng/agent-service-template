# 评审记录

## 评审摘要

- 当前轮次　1 / 3（无用户授权的追加轮次）
- 本次操作　首次评审
- 评审结论　正式评审通过（适用版本：`feat/project-environment` `c14f0cf..33ad78e`，HEAD `33ad78e`）
- 未解决阻塞项　0 项（待复验 0 项）
- 非阻塞建议　0 项
- 必要验收　4 / 4（`A1`–`A4` 均已具备隔离 Git 引擎回归、Windows 与 WSL 启动器模拟接线、离线往返与打包校验，以及平台临时 PostgreSQL 17.7 从无私有文件首次 `start local`、`status` ready、`stop` 实测通过证据；用户已明确聚焦独立模板 `setup` 与本机首次启动至服务 ready，明确排除扩展边界、登录权限、部署、跨版与全量测试等范围；失败项 0，待补证据缺口 0）
- 下一步　结束本特性正式评审。交回实施方或平台勾选 [spec.md](spec.md)（`A1`–`A4`）与 [01-setup.md](issues/01-setup.md) 验收复选框并按需执行特性收尾归档。

## 问题记录

| 编号 | 等级 | 状态 | 依据与触发条件 | 影响 | 验证方法 |
|---|---|---|---|---|---|
| 无 | - | - | 本轮在 `c14f0cf..33ad78e` 范围内逐项核对 [spec.md](spec.md) `A1`–`A4`、[design.md](design.md) 与 [01-setup.md](issues/01-setup.md)，未发现阻塞本需求的缺陷（P0/P1）或需单列的建议项（P2）。 | 无 | 见下方第 1 轮首次评审记录。 |

## 评审历史

### 第 1 轮 · 首次评审

- **比较基准与交付版本**：评审范围固定为 `c14f0cf..33ad78e`（基线 `c14f0cffa2b8c13748931e963bdde571195f5f90` 至交付提交 `33ad78e7f430e90ccf908795bbb490e545b46961`，共 2 个提交：`9f71416`、`33ad78e`，涉及 14 个文件变更；评审前工作区干净）。
- **检查范围与证据**：
  1. **干净 Git 检出生成三套私有文件（`A1`、`A2`）**：核对 `backend/scripts/setup_local.py` 仅使用 Python 3.13 标准库读取 `backend/startup.json`（v2 声明，排除 `first_admin` 作用域共 99 项），在写入前及落盘前双重执行 `git_guard`（校验 Git 工作区、拒绝已被索引跟踪 `tracked_private`、核实 `.env.local`、`.env.test`、`.env.production` 与 `.startup/setup-local.pending` 均被 `.gitignore` 忽略 `not_ignored`），暂存文件仅写入 `.startup/` 并拒绝符号链接、目录联接与硬链接（`st_nlink != 1`）。交互输入与随机生成的本地令牌仅写入 `.env.local`，`.env.test` 与 `.env.production` 敏感项与缺省项保持注释占位且默认 `DATABASE_MIGRATION_MODE=validate`，与运行时 `app.framework.config.environment.load_environment` 及 `startup_contract.parse_env` 解析规则完全兼容。
  2. **已有值与进程注入保护（`A2`）**：核对重复执行时 `.env.test`、`.env.production` 已存在即不改写；`.env.local` 无新增缺项时保持原字节（含注释、自定义键、显式空值、已生成令牌及原有 CRLF/LF 行尾）不变，交互补齐缺项时仅在末尾追加新键值。进程环境变量参与缺项判断但绝不写回任何 `.env.*` 文件；必填项在文件或进程中显式留空时直接报错阻断且不覆盖原值；非交互缺项仅输出键名且不回显敏感输入；`install` 子进程自动剥离声明的业务与框架配置键，双端入口对 `FIRST_ADMIN_FILE`、`FIRST_ADMIN_PASSWORD`、`DATABASE_MIGRATION_CREDENTIAL_FILE`、`AGENT_MIGRATION_INPUT` 一次性任务变量（含 Windows PowerShell 5.1 空值环境变量）均在进入前拦截拒绝。
  3. **`setup` 不连库（`A1`）**：核对 `service.ps1 setup [local]` 与 `service.sh setup [local]` 仅接受 `local` 且拒绝 `APP_ENV_FILE`，调用 `python -I -B -X utf8 scripts/setup_local.py setup` 仅执行 `configure(root)` 与 `service(root, "install")`，将 `.startup/setup-local.pending` 置为 `installed` 后即返回，全链路不导入应用数据库模块、不调用 `prepare`、不连接数据库。
  4. **首次启动自动衔接与失败续跑（`A3`）**：核对 `service.ps1`（`Invoke-LocalSetup launch`）与 `service.sh`（`prepare_start` 中 `needs_local_setup` + 子进程 `run_local_setup launch`）均在获取 `.runtime` 控制锁之前按需接入向导，避免子命令 `install` / `prepare` 自锁冲突。缺少任一 `.env.*` 或存在 `.startup/setup-local.pending` 时自动执行 `launch`：利用 `configure` 与 `installed` 两阶段标记区分依赖安装与 `prepare local`，`setup local` 后首次 `start`/`run` 或 `prepare local` 失败重试时不会重复执行 `install`；`prepare local` 成功后清理 `setup-local.pending` 并衔接常驻/前台启动，数据库目标交互核准与轻量首管仍交由原有受控 `prepare` 入口处理；三套文件齐全且无待办标记时直接跳过向导进入原启动路径。
  5. **已装配根向导与非本地/外部配置不冲突（`A4`）**：核对服务目录自身、父目录及祖父目录（`.`、`..`、`../..`）任一层存在 `project-manifest.json` 时，`run`/`start` 自动跳过独立向导，显式 `setup` 明确提示改用项目根目录 `dev start`。指定 `APP_ENV_FILE`、`test`/`production`、`restart`、`status`、`check`、`prepare`、非 Git 目录（如导出的源码包或生产部署目录）均不触发独立向导；`Dockerfile` 与 `release.py` 镜像构建上下文不引入开发向导依赖，未更改既有部署协议。
  6. **本地离线核验与平台实测证据**（本轮评审未读真实私有文件、未连真实库、未启服务）：
     - `git diff --check c14f0cf..33ad78e`：通过（零空白或格式错误）。
     - 独立离线复跑 `.scratch/template-local-setup/test_setup.py`（**4 passed**）与 Windows `backend/scripts/tests/test_local_setup_entry.py`（**3 passed**），覆盖三套文件生成、Git 保护、进程值不落盘、重入保留、缺项与链接阻断、控制锁前接入、失败续跑与 `project-manifest.json`/`APP_ENV_FILE`/其他动作旁路；结合平台已验证的 WSL 模拟接线通过结果，双端入口接线一致。
     - 独立离线执行 `setup_local.py` 生成结果与 `app.framework.config.environment.load_environment` / `startup_contract.parse_env` 往返加载探针，以及 `test_service.py::test_service_help_is_read_only`、`test_service.py::test_windows_rejects_production`、`test_imports.py`、`scripts/tests/test_container.py`、`scripts/tests/test_release.py`、`scripts/tests/test_release_template.py`（**45 passed, 1 skipped**），确认帮助输出、分层导入与构建发布边界无退化。
     - 平台已在临时 PostgreSQL 17.7 环境从无私有文件状态实测首次 `start local`、`status` ready 和 `stop` 全链路通过。
- **结论与依据**：**正式评审通过**（第 `1 / 3` 轮，适用版本 `c14f0cf..33ad78e` / HEAD `33ad78e`）。无阻塞项与改进建议，当前用户界定范围内的 `A1`–`A4` 验收证据齐全。
