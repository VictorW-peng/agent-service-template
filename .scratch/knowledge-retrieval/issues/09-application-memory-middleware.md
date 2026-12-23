# 09: 长期记忆扩展入口

Status: done

Blocked by: None (can start immediately)

## 交付目标

业务团队可按应用选择是否注册长期记忆中间件。启用时中间件取得本次运行的可信应用和用户作用域。未注册时不发生任何长期记忆读写，已有会话仍可保存和恢复。

## 分工与接口

09 实施者只交付可选中间件工厂和作用域传递。使用记录调用的测试中间件独立验证，不依赖 WeKnora、具体记忆后端或其他工单。本单用受控请求验证临时输入隔离和开关独立性。03 与 09 中后合入的一方负责在两项功能共存时复验四种开关组合。首版不实现自动写回、跨会话召回或遗忘。

**规格依据**　[故事 1、26](../spec.md#user-stories) · [决策 6](../spec.md#6-长期记忆扩展) · [验收清单](../spec.md#验收清单)

**设计依据**　[业务接口](../design.md#4-业务接口) · [历史、原文与长期记忆](../design.md#5-历史原文与长期记忆) · [可观察行为](../design.md#2-可观察行为) · [内部约束与专项](../design.md#3-内部约束与专项)

## 验收

- [x] **A01、E02 默认关闭**　不注册工厂，连续对话并重启恢复。验证没有长期记忆读写，原有业务中间件和会话恢复照常工作。
- [x] **E02 作用域**　注册测试工厂，切换两个应用、两个用户和身份类型。每次运行绑定时只创建一次，中间件收到可信应用、身份类型和用户标识，不能被输入参数或 SDK 固定账号替代。
- [x] **E02 独立开关**　用受控检索输入交叉验证四种开关组合。没有知识服务时记忆可独立启停，存在检索输入时不创建未注册的记忆中间件，启用记忆不触发额外检索。
- [x] **E02 临时资料隔离**　检查中间件所见输入和记录，模型请求中的临时知识片段及未交付候选不进入记忆。保留普通中间件顺序，不改变工具授权和模型预算。

## 验收记录

本单受测代码见 `26aea9d`。

2026-12-22，`codex/kr-09` 在工作树的 `backend/` 复用主仓后端 Python，执行 `../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short tests/framework/test_memory.py --show-capture=no`。8 项通过，仅有 Nacos 依赖的 Pydantic 弃用警告。测试使用进程内 HTTP、模拟模型和临时 SQLite，未连接真实服务。

- **默认关闭**　`test_default_has_no_memory_and_preserves_business_middleware_and_sessions_after_restart` 核对默认未注册工厂，连续两轮问答后重开服务，快照保留两次回答，第三次提问沿用第二次运行的状态。业务中间件三次均执行，模型请求没有检索工具。
- **作用域**　`test_memory_binds_once_per_run_to_the_authenticated_owner_across_model_steps` 比对准入策略和工厂所见的应用，覆盖两个应用、Alice、Bob 和开发身份。每次运行绑定一次，两次模型调用共用该作用域。伪造身份字段返回 422，问题里的身份文本及 SDK 固定账号均未改变归属。`test_memory_factory_must_accept_the_owner_synchronously_at_startup` 另验证启动时拒绝异步或签名错误的工厂。
- **独立开关**　`test_independent_switches_keep_temporary_model_input_out_of_memory` 的四个组合分别核对查询次数、工厂调用次数和模型实收消息。仅启用受控检索时查询一次，仅注册工厂时才有记忆记录。
- **临时资料隔离**　同一组合用例在传递请求副本前后核对记忆中间件所见的 SDK 消息，临时片段和未选候选均未出现。业务中间件保持声明顺序，禁用工具仍生效。`test_memory_preserves_run_budget_after_discovery` 核对首次请求达到业务预算时没有后续推理。

本单先合入，临时输入由测试中间件在请求副本中提供。工单 03 接入自动检索后复用 `RecordingMemory` 复验四种组合。
