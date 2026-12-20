# 01: 后端自包含根目录与三环境配置契约

Status: done

Blocked by: None (can start immediately)

## What to build

让 Agent 后端成为不再依赖模板仓库根目录的自包含服务单元，并落地与 `mcp-service-template` / `app-service-platform` 对齐的三环境标准配置与加载优先级。开发者在后端目录内即可按 `local`、`test`、`production` 切换运行环境，并通过本机私有覆盖文件注入凭据；离线测试与自动化契约检查能防止敏感实值入库或开发身份误入测试/生产环境。

## 依据与交付接口

- **规格依据**：[用户故事 1、12、13](../spec.md#user-stories) · [实现决策 1、3](../spec.md#implementation-decisions) · [验收清单 MS01、MS04](../spec.md#验收清单)
- **设计依据**：[模块与接口 · 1 仓库目标结构与迁移对照](../design.md#1-仓库目标结构与迁移对照before--after) · [模块 A：三环境配置与路径模块](../design.md#模块-a三环境配置与路径模块backendappframeworkconfig) · [数据结构 · 1 & 4](../design.md#数据结构) · [测试设计 · 接缝 2](../design.md#测试设计)
- **向上下游交付**：向 02、03、05 交付扁平自包含的后端根定位、唯一版本真源的模板声明、纯标准库三环境校验与加载入口、监听地址端口与路由前缀解析函数，以及清除新增配置项的测试隔离夹具。本单暂不修改现有模板发布脚本的调用逻辑（留给 03），但须保证既有后端离线测试全部通过。

## Acceptance criteria

- [x] **MS01（后端自包含）· 根路径与模板声明**：模板版本声明迁入后端目录作为唯一真源，后端运行时与测试配置不再向父目录越界读取配置、清单或测试目录，既有后端导入依赖矩阵检查通过。
- [x] **MS04 · 三环境标准文件契约**：提交 `local`、`test`、`production` 三份标准环境文件，由自动化测试验证三份文件活动键集合完全一致、每个变量上方紧邻含用途/单位/敏感性的中文说明、所有敏感与凭据项值为空、环境标识与文件名一致，且 `test` 与 `production` 强制正式认证模式。
- [x] **MS04 · 加载优先级与安全边界**：运行时严格按「进程环境 > 本机环境覆盖文件 > 标准环境文件 > 代码默认」解析；非法环境名、环境声明冲突或在 `test`/`production` 中使用开发身份均在启动前明确失败；本机监听地址与端口支持通过标准配置生效并可由命令行参数覆盖。
- [x] **MS04 · 离线测试隔离**：后端测试运行期默认隔离工作区环境文件自动加载并清理新增模板环境变量，新增配置契约单元测试与现有全量后端离线测试全部通过。

## 验证记录

实施分支为 `codex/mds-01`，基线为 `e507f9b`。以下结果覆盖本工单同次提交的源码和测试。

- **MS01**　`git ls-files "*template.json"` 仅返回 `backend/template.json`。后端全量测试中的 `test_environment.py` 验证根路径与声明，`test_imports.py` 验证依赖矩阵，均通过。浏览器测试服务的站点移除归 02，根目录发布脚本改造归 03。
- **MS04 标准文件**　`test_environment.py` 验证三套配置并通过故意破坏键、注释、凭据值和身份配置的反例。另在 `backend/` 用 `uv run --locked python -S -` 导入并调用 `standard_files` 和 `load_environment`，确认三份文件各 39 个活动键，无需第三方依赖。用 `git check-ignore -v` 确认三份本机覆盖文件与 `.env.private` 均被忽略。
- **MS04 加载与启动**　`test_environment.py` 验证环境选择、覆盖顺序、认证限制、前缀和端口。启动覆盖用例 `test_process_settings_override_local_file` 及 CLI 用例 `test_local_debug_flag` 验证空配置、监听参数覆盖与调试开关，均通过。
- **MS04 测试隔离**　在进程注入无效值 `APP_ENV=staging`、`SERVER_HOST=bad host`、`SERVER_PORT=99999`、`AGENT_API_PREFIX=bad` 后，于 `backend/` 运行 `uv run --locked pytest -q -n 4 --dist worksteal --durations=15`，退出码 0，688 项和 381 个子测试通过。未启用 PostgreSQL 专项，条件跳过 7 项，另有 4 条 Nacos SDK 的 Pydantic 弃用警告。
- **未执行**　本单不涉及数据结构、模型接入、容器和前端变更，未运行独立重启、真实模型、镜像、Compose 和浏览器专项。
