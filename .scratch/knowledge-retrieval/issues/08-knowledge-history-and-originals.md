# 08: 历史隔离与原文访问

Status: done

Blocked by: 05 正文引用与持久化

## 交付目标

会话本人可以回看和解释当时的回答与出处。打开原文时重新核验当前权限，核实最新规程时重新检索。未交付片段不会随历史进入后续对话。

## 分工与接口

08 实施者基于 05 保存的正文、公开引用和私有来源定位信息，实现按运行与编号打开原文及安全恢复。用自动检索和普通正文验证完整路径，可独立于 06、07 推进。原文解析由业务方按需接入，助手界面交互留给任务 10。

**规格依据**　[故事 13、15、21、23–25](../spec.md#user-stories) · [决策 3](../spec.md#3-当前访问范围) · [决策 5](../spec.md#5-知识引用和后续对话) · [验收清单](../spec.md#验收清单)

**设计依据**　[业务接口](../design.md#4-业务接口) · [对外交付](../design.md#2-对外交付) · [落库与迁移](../design.md#3-落库与迁移) · [历史、原文与长期记忆](../design.md#5-历史原文与长期记忆) · [可观察行为](../design.md#2-可观察行为)

## 验收

- [x] **C03 当前授权**　让本人、另一用户分别访问同一已交付引用。本人获准时只返回仍需身份验证的受信入口。撤权后或核验异常时拒绝访问，不能用历史编号、客户端文档 ID 或旧链接绕过当前权限。
- [x] **C03 来源变化**　覆盖缺少原文入口、无位置数据、停用绑定、同名库换绑和实例切换。缺少可信入口时仍可显示已公开出处，不跳到其他文档，不补造页码或暴露服务凭据。
- [x] **E01 恢复与隔离**　用不同标记区分公开回答、仅本轮片段和越权资料。经压缩、卸载、回读、重启和历史重建后，已交付内容和带原运行归属的出处可解释，未交付标记不出现在工具历史及后续模型请求中。同轮普通业务工具仍遵守原可见规则。
- [x] **E01 权限与更新**　撤销文档权限后，仍有应用和 Agent 准入的本人可以回看旧答复，不能重取原文。撤销准入后不能查看历史。更新规程并要求核实当前条款时，捕获重新授权和检索，旧出处不能满足本轮依据要求。
- [x] **E01 重试**　从原问题执行前的成功起点重试，按当前权限重新查询并独立编号。旧候选、临时授权和未交付片段均不复用，失败、停止或中断不更新起点。

## 验收记录

本单受测代码见 `9005173`。

2026-12-23，`codex/kr-08` 合入工单 04 后基于 `f926e9b` 实施。在工作树 `backend/` 使用主仓虚拟环境、临时 SQLite 和真实 AgentScope 执行循环，模型与 WeKnora 在 HTTP 边界模拟，原文解析使用测试业务回调。以下 12 项均通过。

```powershell
../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short --show-capture=no --disable-warnings tests/framework/test_knowledge_history.py tests/framework/test_knowledge_management.py::test_management_needs_explicit_grant_even_when_off tests/framework/test_knowledge_delivery.py::test_restart_uses_delivery_even_without_citations_or_short_term_events tests/framework/test_store.py::StoreTests::test_old_retry_has_original_checkpoint_and_owns_new_head_only_after_success tests/framework/fast/test_imports.py::ImportPolicy::test_repository
```

- **C03 当前授权**　`test_knowledge_history.py` 的 `test_original_requires_current_document_access_and_run_owner` 以两名用户检查同一引用。本人无管理权仍可取得禁止缓存的入口，跨用户及未交付编号返回 404，附加文档 ID 返回 422。撤权后返回 403，核验超时返回 503。`test_revocation_during_original_resolution_discards_the_entry` 确认解析期间撤权也不会交付地址。
- **C03 来源变化**　同模块 `test_original_cannot_follow_a_changed_library_or_instance` 重启并停用绑定、同名换绑、切换实例或关闭检索，旧出处仍可见，原文入口返回 404。另核对无回调、缺位置、有效页码、带定位参数的地址，以及拒绝服务密钥、签名、令牌和非 HTTP(S) 地址。错误回调声明阻止启动。管理接口原有前缀和权限回归通过。真实站点复核旧地址的登录和文档权限由接入方负责，未连接真实文档服务。
- **E01 恢复与隔离**　`test_restart_and_authorization_rebuild_explain_only_delivered_sources` 在重启及撤销业务对象权限后分别捕获追问。两条路径都保留交付答复、原运行编号和公开出处，均无临时片段、未引用标题、越权标记或私有来源。`test_compression_and_readback_keep_only_public_knowledge_and_regular_tools` 在同一回复中调用知识和普通工具，压缩后实际回读交付正文及出处。普通工具仍可见，知识调用无回读入口，临时标记未进入摘要或下轮。回归 05 的短期增量缺失后重启用例及框架依赖方向。
- **E01 权限与更新**　双用户用例确认撤销文档权限后仍能回看，撤销 Agent 准入则无法查看。`test_current_checks_and_retry_use_fresh_grants_evidence_and_numbering` 更新获准文件后核实现行条款，实收请求仅带新文件 ID，历史 2 号无法成为本轮依据。
- **E01 重试**　同一用例再次变更授权，重试从原问题之前的起点重新检索，只交付本次 1 号引用。`test_old_retry_has_original_checkpoint_and_owns_new_head_only_after_success` 核对失败重试不改变起点。停止竞态和中断恢复复用 [05 交付事务测试](05-answer-citations.md#验收记录)，本工单未改变成功提交和恢复逻辑。
