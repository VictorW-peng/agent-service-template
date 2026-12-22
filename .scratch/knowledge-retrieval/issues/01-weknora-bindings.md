# 01: WeKnora 接入与绑定管理

Status: done

Blocked by: None (can start immediately)

## 交付目标

部署人员用同一份业务声明切换环境，按逻辑名称启停单个 WeKnora 实例中的不同知识库。获准人员可以检查连接、认证和可读目录。未配置知识服务的应用仍能正常对话。

## 分工与接口

01 实施者负责本地配置校验、连接生命周期、绑定解析和前两项管理操作。向 02 提供同一项管理授权、本人阅读范围、服务端连接和逐库绑定状态。只有部署配置决定绑定。沿用服务的环境选择、API 前缀与可信身份，提供不含凭据值的配置说明。模板只负责外部接入，不引入原生知识库、索引、入库或管理页面。

**规格依据**　[故事 1–5、7](../spec.md#user-stories) · [决策 1](../spec.md#1-服务和绑定) · [决策 3](../spec.md#3-当前访问范围) · [验收清单](../spec.md#验收清单)

**设计依据**　[接口选择与目录](../design.md#2-接口选择与目录) · [部署与管理接口](../design.md#3-部署与管理接口) · [业务接口](../design.md#4-业务接口) · [绑定、授权和 WeKnora Adapter](../design.md#1-绑定授权和-weknora-adapter)

## 验收

- [x] **A01 关闭与兼容**　不配置知识端点、凭据和记忆中间件，启动后连续提问并恢复历史。普通流式对话可用，未发出知识请求，模型看不到检索工具。
- [x] **A02 环境和启停**　以同一业务声明切换两套部署配置，覆盖单库、多库、部分停用和全部停用。连接检测与目录反映当前映射。缺少密钥、重名、格式错误或越界配置在显式启用时阻止启动，错误信息不含密钥。
- [x] **A03 管理与阅读范围**　分别以获准和未获准身份检测连接、查询目录。未显式授权时拒绝管理操作。目录只返回本人可读项，能看到获准但未绑定的库，列表查询前后绑定不变。响应不暴露凭据或未过滤的总数。
- [x] **A04 连接故障**　模拟服务不可达和凭据被上游拒绝。启动不依赖远端在线，普通对话仍可用。诊断能区分连接、认证和管理权限问题，未改写绑定或切换本地知识源。

## 验收记录

本单受测代码见 `395f6ef`。

2026-12-22，`codex/kr-01` 合入工单 09 后，在 Windows 工作树的 `backend/` 复用主仓后端 Python 执行下列关联测试。44 项、46 个子用例通过，仅有 Nacos 依赖的 Pydantic 弃用警告。测试使用临时 SQLite 和模拟 HTTP，未连接真实服务。

```powershell
../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short tests/framework/test_knowledge_management.py tests/framework/fast/test_environment.py::test_listener_rejects_invalid_knowledge_before_restart tests/framework/fast/test_environment.py::test_example_is_safe_to_copy_for_local_development tests/framework/fast/test_imports.py tests/framework/test_access.py::AccessTests::test_policy_declarations_checked_at_startup tests/framework/test_memory.py::test_default_has_no_memory_and_preserves_business_middleware_and_sessions_after_restart
```

- **A01**　`test_unconfigured_chat_preserves_stream_and_followup` 核对两轮模型请求、SSE 增量和会话快照，未调用知识服务或暴露检索工具。工单 09 的默认关闭用例同时核对了重启恢复。
- **A02**　`test_directory_follows_deployment_and_personal_scope_without_binding_changes` 用同一应用切换两份环境配置，核对请求地址、映射和部分停用。`test_all_disabled_still_checks_connection_and_current_read_access` 在上游空目录时仍显示本人可见的停用提示。启动反例覆盖密钥缺失、重复键与库 ID、非法地址、越界参数及目录外路径。Windows 的 `scripts.listener` 预检拒绝无效路径，不回显配置值。
- **A03**　`test_management_needs_explicit_grant_even_when_off` 和目录用例通过自定义前缀、开发身份与两名用户核对 401、403、无参数限制和管理授权。检查已绑定与未绑定可读项、额外字段过滤、配置原文不变。非法或失败的阅读核验返回 503。
- **A04**　`test_connection_failures_do_not_block_chat_or_change_bindings` 确认启动不探测上游，连接失败后仍可对话。连接失败、超时和上游拒绝凭据返回不同状态。含义不明的 404 和异常响应均保留绑定，恢复后目录仍显示启用。

工单 02 继续复用 `manage(request)`、`Access.knowledge_scope` 与 `request.app.state.knowledge`，核对试查、明确删除信号和其他有效绑定。

**A02 Linux 补验**　2026-12-22 在 395f6ef 的 backend 目录使用 WSL CentOS 10、Python 3.13.11 及锁定版本的配置加载依赖。通过 `python -B -m pytest -p no:cacheprovider -q tests/framework/fast/test_environment.py::test_listener_rejects_invalid_knowledge_before_restart`。另用隔离进程调用 `python -B -m scripts.listener`，关闭和合法启用均输出三行监听参数，缺密钥、数量越界均退出且未泄露测试密钥。该项验证启动预检，没有启动真实外部服务。
