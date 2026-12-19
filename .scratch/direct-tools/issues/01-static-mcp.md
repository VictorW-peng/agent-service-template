# 01: 静态 MCP 接入与 Nacos 并存

Status: done

Blocked by: None (can start immediately)

实施负责人为 `mcp`（`codex/direct-tools-01`）。与 02 共用应用生命周期、`RunToolkit`、`TemplateAgent._handle_error_tool_call` 和 `Invocation`。本单负责静态 MCP 分支，集成时统一预检入口。

## 交付目标

部署人员用一份独立 JSON 文件接入固定地址的 MCP 服务。业务代码通过 `run.call_mcp` 按服务名和工具原名调用，模型只能选择显式开放的工具。已有应用可继续单用 Nacos，也可同时使用两个来源的不同服务。

先提取已有的名单、地址和凭据校验供两种来源复用。沿用现有工具目录、发现与恢复任务、MCP 传输和调用记录。在现有 AgentScope 适配处处理静态 MCP 的预检错误，不增加第二条发送路径。

**规格依据**　[用户故事 1–8、15、16](../spec.md#user-stories) · [验收 01–06 及 09、11 的 MCP 部分](../spec.md#验收清单)

**设计依据**　[静态配置](../design.md#静态配置) · [进程内状态](../design.md#进程内状态) · [关键流程 1、2、5](../design.md#关键流程) · [实施与回退顺序](../design.md#实施与回退顺序)

## 验收

- [x] **01 无 Nacos 接入**　提供静态示例和启用、只读挂载、重启说明。用 `AGENT_STATIC_MCP_FILE` 从默认启动入口加载，验证相对路径按项目根目录解析。无 Nacos 时分别用 Streamable HTTP 和 SSE 调用成功。改文件仅重启后生效。关闭两种来源后默认助手与普通本地工具可用。
- [x] **02 配置与凭据**　用不可读文件、重复键、错误字段、通配符、越权名单、缺失的 `MCP_*` 引用和不匹配的 `credentialOrigin` 启动。均在发现前报错，能定位配置项，目标零请求，输出无凭据值。
- [x] **03 两层授权**　比较 `modelTools` 省略、空数组和显式子集时的应用工具清单、模型请求和实际执行。前两种仅业务可用。模型伪造调用、名单外新增工具均零执行。验证本地同名优先、多个远端同名时模型不可选，业务仍按服务名区分。
- [x] **04 契约与恢复**　让端点离线再恢复，确认只重试发现与核验，其他工具可用。分页重名、定义不可校验的工具不能调用。发送前复核目标、权限、输入定义和实参。模型选中后若定义变化，阻止旧调用并停用该工具。恢复本进程首次核验通过的定义后可重新启用，接受新定义须重启并重新核验。
- [x] **05 来源并存**　不同服务均可调用。Nacos 初始断连不影响静态服务，重连发现同名服务立即停用双方。再次断连、撤权或旧发现任务迟到均不能恢复冲突项或切换来源。修正后重启可用，关闭应用无遗留发现任务。
- [x] **06 Nacos 兼容**　回归精确版本、版本简写、全部工具选项、默认授权继承和热更新。全量刷新不删除静态服务，发送前撤权零执行，已发出调用允许完成。
- [x] **09 失败处理**　模拟未授权、非法参数（含 SDK 预检）、下游失败及超时，提示可区分且不泄露原文。拒绝和非法参数均零执行。发送后无回执记为 `unknown`，恢复和补读不重放。
- [x] **11 调用记录**　按 `run_id`、`invocation_id` 对照下游次数和脱敏日志。每次调用各一条开始和结束记录，工具名、发起方、来源 `mcp` 和状态正确，不含凭据或私有标记。静态服务不伪造登记版本。

### 离线验证记录

2026-12-18，集成分支 `codex/direct-tools`，实现版本 `c4d0711`。以下各项均使用 `backend/` 下的 `uv run --locked python -m unittest discover -s tests`，本特性验收无跳过。另以 `uv run --locked python -` 运行两次离线验收脚本。一次从静态文件经默认入口调用本机 Streamable HTTP 与 SSE 测试端点，各收到一次请求。另一次用交付的 JSON 和 Python 示例、MockTransport 及可控模型在同一轮执行四个工具，两次缺参调用均被拦截，回放未重放，客户端已关闭。未连接外部服务。

全套共 274 项，267 项通过，6 项因未设置 `STORE_TEST_POSTGRESQL_URL` 跳过，1 项报错。`test_stalled_network_resets_only_the_slow_live_reader` 出现 SQLite 嵌套事务错误。在未修改的 `main`（`a16acd5`）用同一虚拟环境设置 `PYTHONPATH=tests` 后运行 `python -B -m unittest framework.test_live_stream`，7 项中同一项报相同错误。未修改存储和事件模块。

- 01　`test_static_access` 通过默认入口解析根目录相对路径，两种传输均可调用，改文件只在重启后生效。`test_mcp_transport` 验证两种本机传输，默认助手及普通函数回归通过。
- 02　`test_static_config` 覆盖文件、重复键、字段、工具名单、端口及凭据配置错误，启动报错且未连接端点，错误信息无密钥。
- 03　`test_static_access` 对照三种模型名单、应用清单、模型请求和执行次数。伪造与名单外调用未执行。`test_catalog` 验证同名优先级和按服务调用。
- 04　`test_static_contract`、`test_static_drift` 验证离线恢复、同名与无效定义、发送前漂移拦截，其他工具继续使用。恢复原定义可重用，新定义重启后才接受。另用示例模拟分页重名，重复工具无法调用。
- 05　`test_static_conflict` 验证首次断连、共存、重连冲突、迟到发现、撤权与再次断连，冲突项持续停用，关闭无残留任务。
- 06　`test_nacos`、`test_catalog`、`test_mcp_acceptance` 回归精确版本、简写、全部授权、继承、热更新与同名规则。发送前撤权拦截，已发送调用可完成。
- 09-MCP　`test_static_preflight`、`test_configured_timeout_after_send_returns_tool_error_without_replay` 和传输超时回归验证拒绝零执行、错误脱敏、超时与明确失败可区分，发送后无回执记为 unknown，恢复和补读无重放。
- 11-MCP　`test_static_access` 核对同一运行内每个调用标识各有一条开始和结束记录，来源 mcp、版本占位、发起方及状态正确。
