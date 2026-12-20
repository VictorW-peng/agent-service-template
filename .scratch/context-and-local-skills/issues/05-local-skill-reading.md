# 05: Skill 挂载与按需阅读

Status: done

Blocked by: 04 卸载与受控回读

## 交付目标

部署人员通过宿主机启用清单维护整包。模型先看到名称和用途，选用后读取主说明，按需查阅包内资料。运行中更新包不会混用新旧说明，下一次追问和重试重新选择。

## 分工与接口

本单实施者复用 04 的内部工具与事件隔离，负责只读目录接入、有效项索引、运行副本、按需查看、文本分页及业务工具的二进制资源读取。沿用 AgentScope 的本地加载与按名查看能力，业务中间件只能缩小权限。

按设计第 5 节准备本地测试包即可验收，无需制包命令或脚本执行器。向 06 交付本次固定包、每次推理的已选集合、路径校验和资源访问。向 07 交付只读挂载约定与切换时序。

**规格依据**　[用户故事 20–28](../spec.md#user-stories) · [决策 1](../spec.md#1-沿用任务-04-的运行与数据边界) · [决策 5](../spec.md#5-本地-skill-的启用更新和读取) · [验收清单](../spec.md#验收清单)

**设计依据**　[5.1 现场布局](../design.md#51-现场布局) · [5.2 固定一套文件](../design.md#52-固定一套文件) · [6.3 摘要请求与异常](../design.md#63-摘要请求与异常) · [7.1 受信工具和可见性](../design.md#71-受信工具和可见性) · [7.2 资源寻址](../design.md#72-资源寻址) · [8.2 部署和回退](../design.md#82-部署和回退)

## 验收

本单负责 C01、C02、C03、C04、C06 的最终验收记录。先验证 C05 的说明和资料切换，07 补齐脚本、依赖与真实挂载后完成 C05。

- [x] **C01 默认与异常。** 无目录或无有效包时，默认助手仅凭模型配置完成对话，不提供空阅读入口。混入未启用、缺失、重复名、错误声明或损坏的包，错误可定位且不影响其他有效项。清单整体无效时不自动放行。
- [x] **C02 按需读取。** 在两份包中放入独有标记。初始请求仅见获准名称、用途和入口，按名选一份只得到该份主说明，再指定相对引用才出现所需文本页。未选正文、资源和宿主机路径均不入模。
- [x] **C03 资源与授权。** 拒绝未选、停用、跨包、绝对路径、越界和链接访问。非法引用不返回真实路径。二进制模板只交给获准的业务工具或后续脚本，不作为模型文本。说明无法授予新工具权限。
- [x] **C04 阅读隔离。** 读资料后触发摘要与卸载，核对公开列表、实时事件、补读和历史均无内部阅读过程。追问和重试不携带旧正文、读取调用或可绕过选用的引用，已交付回答可查询。
- [x] **C06 多能力共存。** 同次选择多包并调用普通业务工具，完成结构化终稿，再继续追问。核对同名保护、实际下发集合、业务收窄、内部输出工具及任务四公开结果均保持原义。
- [x] **运行中换包。** 暂停在读取主说明之后，替换、停用或删除原包。旧运行仍能按页查看旧资源，新运行只使用新清单。复制中源发生变化时不拼接不一致的内容，结束与取消后清理本次副本。

## 验证记录

在 Windows、Python 3.13.9、AgentScope 2.0.12 下从 `backend/` 验证。通过 `UV_PROJECT_ENVIRONMENT` 复用主工作树的锁定虚拟环境，设置 `PYTHONDONTWRITEBYTECODE=1`、`PYTEST_ADDOPTS=-p no:cacheprovider`。运行真实 SDK 和 SQLite，通过 HTTP MockTransport 控制模型响应。测试启动前清除开发机的 `AGENT_SKILLS_DIR`，每例独立配置临时目录。

- `496b960` 已合并集成分支 `602310f`。执行 `uv run --locked pytest -q tests/framework/test_local_skills.py tests/framework/test_context_readback.py tests/framework/test_agent_service.py tests/framework/test_tool_boundary.py tests/framework/fast/test_imports.py ../scripts/tests/package_skill_test.py --tb=short`，69 项和 32 个子测试通过，退出码 0。制包脚本的 `test_external_link_rejected_before_docker` 因 Windows 未授予创建符号链接权限而跳过（WinError 1314）。
- `1c4e1ab` 仅补充运行侧目录链接用例。执行 `uv run --locked pytest -q tests/framework/test_local_skills.py::test_directory_link_excludes_only_its_package tests/framework/fast/test_imports.py::ImportPolicy::test_repository`，2 项通过，退出码 0。运行侧已覆盖 Windows 目录联接和硬链接，未用该结果代替制包脚本的符号链接用例。

| 验收项 | `tests/framework/test_local_skills.py` 的通过证据 |
| --- | --- |
| C01 | `test_index_only_lists_valid_explicit_packages` 通过无配置、无清单、混合清单和重复 JSON 键四次对话核对实际工具、索引和可定位日志。只有有效版本的名称及用途入模。 |
| C02 | `test_only_requested_pages_from_selected_version_enter_model` 核对双包首轮索引、选择后正文、UTF-8 BOM 文件按码点分页及续读位置。`test_long_main_and_continuation_fit_tool_and_remaining_window` 核对主说明与续页共用单工具和总输入限额。 |
| C03 | `test_same_batch_selection_paths_and_narrowed_tools_cannot_grant_access` 检查未选、同批新选、未启用、跨包、绝对路径、反斜杠、盘符、隐藏配置、脚本与依赖、二进制、重复键和硬链接。越权访问统一不可用，说明要求的受限业务工具未执行。目录联接只排除相关项。`test_script_resolution_requires_selected_enabled_python_under_scripts` 只解析获准脚本位置，未启动脚本。 |
| C04 | `test_summary_and_public_history_exclude_reads_and_retry_reselects` 在资料返回后触发摘要和历史卸载，核对摘要、引用目录、实时 SSE、补读、运行及会话查询、公开工具、追问和重试。旧正文及阅读过程未带入，已交付回答仍可查询，重试重新读取当前清单。 |
| C06 | `test_only_business_tools_receive_selected_assets_and_results_stay_public` 选择两包，通过业务工具取模板字节，核对模型与公开投影、结构化交付、追问及运行结束后访问失效。`test_reserve_enabled_skill_names_and_reject_writable_workspace_overlap` 与同批调用用例核对本地和静态 MCP 重名保护、工作区隔离及业务收窄。 |
| 运行中换包 | 读完旧说明后改写资源并停用原包，原运行返回旧页，追问只见新清单。复制期间新增文件只排除相关包，切换清单则整份关闭。正常退出、归档回调失败、复制期间取消均清理本次副本。恢复时只回收本应用内有归属标记且未持锁的残留副本。 |

C05 的脚本、随包依赖与实际只读挂载由 07 联验。本单仅做后端离线关联验证，未启用真实模型、PostgreSQL、容器、前端、独立重启或全量离线专项。
