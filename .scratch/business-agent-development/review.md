# 业务 Agent 开发评审

2026-12-15，集成分支 `codex/business-agent-development`，目标分支 `main`。首轮比较 `git diff main...0f4723e`，修复提交 `e21be15`。验收依据见[规格](spec.md)和[各工单](issues/)。

## Standards

| 发现 | 处理 |
| --- | --- |
| 功能清单仍按旧的回复与调用标识说明配对。规划也保留了部分已交付范围，与贡献指南和 ADR 0001 的同步要求不符。 | 已更新 [已有功能清单](../../docs/feature-catalog.md)和[规划清单](https://github.com/VictorW-peng/agent-service-template/blob/b07ad2c564c988cd1acb3d92e35b6d4409edf19f/docs/planned-features.md)。 |
| 初审时 16 仍标记为待认领，不符合协作记录要求。 | [工单 16](issues/16-equipment-delivery.md) 已记录负责人及部署验收。 |
| 可维护性建议。两个组件依赖中文错误文案判断会话已删除。 | 由 useSession 单独提供删除状态，完整页和嵌入页复用，修改提示语不会改变分支。 |
| 可维护性建议。SDK 适配器与工具目录分散维护调用身份和审计。 | 在 RunTools 中集中管理活动调用及结果状态。独立迁移命令也改由 bootstrap 加载应用声明。 |

## Spec

| 发现 | 复现与修复 |
| --- | --- |
| 同一回复的后续推理复用工具调用 ID 时，SDK 把它当作已有结果，第二次请求未执行。 | 真实 SDK 测试两次请求不同参数，原先只返回第一份结果。现在仅为同回复新推理中复用的标识分配独立 SDK ID。同一流的分段沿用同一标识。核对实际收件、模型历史、HTTP、SSE 及审计。 |
| 严格上下文模型使用字段别名时，请求通过授权，但执行和重试无法按持久化字段名恢复。 | 首问和重试共用 ContextPolicy.restore，按 JSON 和模型字段名还原。外部请求仍按原业务声明严格校验。 |

规范评审共 2 项明确问题、2 项可维护性建议，主要影响是功能边界说明过时。规格评审共 2 项，主要影响是重复标识可能丢失一次工具调用。上述事项均已处理。

## 交付复测

| 工作目录 | 实际执行 | 结果 |
| --- | --- | --- |
| 仓库根 | `python -m unittest discover -s scripts/tests`，启用 RUN_IMAGE_RELEASE_TEST 和 AGENT_DOCKER_WSL | 退出码 0，包含本地镜像交付测试。 |
| backend | `uv run --locked python -m unittest discover -s tests`，启用 STORE_TEST_POSTGRESQL_URL | 修复后 149 项通过，无跳过。 |
| backend | `uv run --locked python tests/check_restart.py --postgres` | 受理、生成中、SDK 已保存、终态已提交四个时点通过。工具事件调整后又复验生成中退出。 |
| frontend | `npm run build`、`npm run test:contract`、`npm run test:e2e` | 类型与构建通过，13 项契约通过，8 项 PostgreSQL 端到端通过。Vite 提示主要 JS 包超过 500 kB。 |
| 设备应用副本 | `uv run --offline --locked python -m unittest discover -s tests -p "test_*.py" -k business.test_` 和 `npm run test:e2e -- tests/business` | 9 项业务后端和 13 项设备浏览器用例通过。SQLite 测试服务曾提示异步连接关闭任务未结束。 |
| 评审修复后的独立应用 | `python scripts/release.py app v1.0.0 --registry localhost --output <临时目录>`、`docker compose up -d --no-build --pull never --wait` | 本地标签、单镜像与离线导出通过。smoke-equipmentfinal 健康接口返回应用 1.0.0、基线 0.1.0。设备 A08 在 B09 页面重试，两个运行和报告复用同一工单。重建容器后可查两次运行和原报告，真实模型网页首问与 HTTP 续问成功。 |

真实模型测试使用完整聊天页。受控设备测试在同一镜像挂载测试入口，用注册中心替身和本地模型控制时序，连接 Streamable HTTP MCPServer 及 PostgreSQL 15。没有发布真实 Nacos 绑定。数据库实测为单账号，迁移和运行分角色的授权 SQL 另做离线测试。测试库保留模板迁移 0003_run_context，临时 equipment 域已清理。未发布镜像、推送分支或合入 main。

所有验收复选框已勾选。按仓库流程，合入目标分支、复验并执行 doc-sync 后再将规格设为 done。

## 针对 48c97cf 的复审修复

| 范围 | 处理及验证 |
| --- | --- |
| 迁移权限 | 迁移前记录受管域的关系 OID。现有 PostgreSQL 测试库使用单账号在事务内撤销表 INSERT 和序列 USAGE，改名后直接检查 ACL，旧对象仍被撤权，旧名重建的新对象按声明获权。未创建额外角色。 |
| 设备迁移 | 统一使用 `business/db/versions/`。SQLite 和 PostgreSQL 均实际执行 Alembic 0001 → 0002 → 0001 → 0002，检查一张工单及两张回执保持不变。回退删除报告表，已在示例说明中注明。 |
| 原生工具权限 | `test_tool_boundary.py` 覆盖构造时开启压缩、运行时注册和模型声明注入。名单外工具无法执行，拒绝审计与模型收到的结果一致。业务 MCP 调用和审计共用一次目标解析。 |
| 最终正文 | `test_archive.py` 覆盖空串、纯空白及工具前有说明但最终回答为空。运行失败，跳过归档，成功头保持不变。 |
| 流式工具调用 | `test_stream_calls.py` 验证同一响应复用 ID、参数交错、审计和回放。SDK 合并前按 index 区分调用，同一 index 的身份冲突直接失败。 |
| 业务错误 | PostgreSQL 实测 65 字符错误码回退为 `business_error`，保留有效公开提示，终态落库后可重试。另检查 64 字符边界及无效文案。 |
| 业务引用 | `test_business_context.py` 验证首问和重试各自复用授权实例。无法原样恢复的引用在新请求返回 422，历史重试返回 409。运行来源和上下文由 `AcceptedRun` 一起传入。 |

在 `backend/` 设置 `STORE_TEST_POSTGRESQL_URL` 后执行 `uv run --locked python -m unittest discover -s tests`，159 项全部通过。随后新增的工具前置说明用例通过 `PYTHONPATH=tests uv run --locked python -m unittest test_archive.ArchiveTests.test_tool_preamble_does_not_count_as_a_final_answer` 单独验证。设备迁移用例在派生业务配置下独立执行。

保留已有合并提交 `6fee99c`、`b1b420c` 的历史。最终合入时可按仓库提交格式进行 Squash。

## 分层实现合入前复验

2026-12-15。合入前的评审修复覆盖取消和停止的终态、侧栏重开后的重试状态、工具参数预检、导入别名和动态路径。对应回归见工单 19–22。此前记录中的“全部勾选”只覆盖当时的 01–16。

本次使用隔离的 PostgreSQL 15.20、独立角色和 WSL Docker。用本地测试标签从已提交的源码制作无示例模板，执行 `python scripts/template.py init verify-chat-53be 1.0.0`，在派生副本提交应用清单并打本地版本标签。未使用现有应用库，未发布镜像。

| 工作目录 | 实际执行 | 结果 |
| --- | --- | --- |
| backend | `uv run --locked python -m unittest discover -s tests` | 离线 185 项通过、3 项跳过。设置 `STORE_TEST_POSTGRESQL_URL` 后 188 项全部通过。 |
| backend | `uv run --locked python tests/check_restart.py` 及追加 `--postgres` | 两种数据库均通过受理、回答中、SDK 已保存、终态已提交四个强制退出窗口。 |
| frontend | `npm run test:contract`、`npm run test:e2e`，均含 `npm run build` | 类型和构建通过，13 项契约及 16 项浏览器回归通过。 |
| 仓库根目录 | 启用 `RUN_IMAGE_RELEASE_TEST=1` 和 `AGENT_DOCKER_WSL=1`，执行 `python -m unittest discover -s scripts/tests` | 9 项通过，覆盖本地初始化、升级、镜像导出和重新加载。 |
| 模板及派生应用 | `python -m app.migrate`、`app.main:app`、Playwright 和 HTTP | 空库、旧库、重复迁移、分角色和失败回滚见工单 18。旧链接、连续重试、SDK 消息、事件游标和追问起点保持一致。 |
| 派生应用 | `python scripts/release.py app v1.0.0 --registry localhost --output <临时目录>`、`docker compose run --rm --no-deps app .venv/bin/python -m app.migrate`、`docker compose up -d --no-build --pull never --wait`、`docker compose restart app` | 提示词、站点和修订齐全。真实模型网页首问、HTTP 续问、重启后原链接再次追问，三次测试标记一致。 |

首次复验期间 WSL 空闲退出，临时数据库连接中断。重建隔离库后保持 WSL 会话，重新执行受影响的测试。脚本回归首次配置了不存在的本机镜像仓库，改为仅本地导出，另复验了 Windows 临时目录清理。

## 合入与文档同步

2026-12-15，[实现 PR #8](https://github.com/VictorW-peng/agent-service-template/pull/8) 已 Squash 合入 main。`git diff --exit-code codex/business-agent-development main` 确认两棵文件树一致。合入后在 main 复验默认应用的网页、健康信息、空工具和双 schema。设置隔离库的 `BROWSER_TEST_POSTGRESQL_URL` 后在 frontend 执行 `npm run test:e2e`，构建及 16 项浏览器回归全部通过。

按 doc-sync 同步[现行文档索引](../../docs/current/README.md)、运行规则、HTTP 契约与网页对话。Playwright 直接打开两份 HTML，验证完整页直达、工具调用信息、流式状态、侧栏焦点、收起重开、原对象重试、停止确认及窄屏布局。工具授权、升级保护与术语在实现 PR 中已同步，未发现需要修改的决策。
