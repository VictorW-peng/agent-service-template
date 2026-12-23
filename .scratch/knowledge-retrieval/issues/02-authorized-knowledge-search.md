# 02: 知识检索与权限控制

Status: done

Blocked by: 01 WeKnora 接入与绑定管理

## 交付目标

知识维护人员用一个已知问题试查，看到本人可读的限长片段、出处及各库结果。即使有管理权限，也无法检索授权范围外的资料。

## 分工与接口

02 实施者在试查入口跑通实际检索协议，向 03 提供可复用的逐库查询、来源核对和状态结果。按启用绑定、选库和本人阅读范围求交。保留 WeKnora 的检索顺序，模板不做跨库重排。管理试查不创建会话、运行或正式引用，不调用模型。由本单汇总 01 的管理和故障证据。

**规格依据**　[故事 3、5–7、15–17、19](../spec.md#user-stories) · [决策 1](../spec.md#1-服务和绑定) · [决策 3](../spec.md#3-当前访问范围) · [决策 4](../spec.md#4-必查知识库与回答交付) · [验收清单](../spec.md#验收清单)

**设计依据**　[部署与管理接口](../design.md#3-部署与管理接口) · [业务接口](../design.md#4-业务接口) · [本轮状态](../design.md#1-本轮状态) · [绑定、授权和 WeKnora Adapter](../design.md#1-绑定授权和-weknora-adapter)

## 验收

- [x] **A03 三项管理操作**　同一对身份分别调用连接检测、目录和试查，验证共用一项管理授权。试查仅接受问题和可选逻辑库，返回前再次核权。未发生配置变更或外部写操作。
- [x] **C01 文件范围**　记录双用户的 HTTP 实收请求。全库授权只传整库 ID，文件授权只传本人获准的文件 ID。检查数量与向量阈值。拒绝或混入越权、异库、来源不明内容时不扩大查询，不向调用人返回异常片段。
- [x] **C02 首次核验**　分别模拟缺少阅读策略、空文件集、明确拒绝和权限核验异常。对应库均无出站请求，权限不足与暂时无法核验有不同提示。
- [x] **D01 试查结果**　对同一问题返回命中、正常空结果、超时、上游认证或协议故障，结果可区分。命中项有文档与片段标识、名称和已提供的位置，遵守长度限制，缺失版本和页码不补造。
- [x] **A04 局部失效**　一个库失败时保留其他有效库的结果。用下一次请求验证，确认删除的绑定停止使用并提示失效。目录缺项、含义不明的 404、拒绝和超时均不推断删除。无明确删除信号时由部署方确认后停用。

## 验收记录

本单受测代码见 `947119a`。

2026-12-22，工单 02 在 `codex/kr-02` 合并最新 `codex/knowledge-retrieval` 后，从 Windows 工作树的 `backend/` 复用主仓后端 Python。下列命令通过 47 项、9 个子用例，只有既有 Nacos 依赖的 Pydantic 弃用警告。使用临时 SQLite 和模拟 HTTP，未连接真实服务。

```powershell
../../../../backend/.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -q --tb=short tests/framework/test_knowledge_search.py tests/framework/test_knowledge_management.py tests/framework/fast/test_imports.py::ImportPolicy::test_repository tests/framework/test_runs.py::RunTests::test_contract_and_missing_model
```

- **A03**　扩展 `test_management_needs_explicit_grant_even_when_off`，在同一 API 前缀下核对未登录、未授权和获准身份对三项操作的访问。试查用例核对空问题、超长问题、未知库、额外字段和查询参数均被拒绝。空列表不查询，停用库不出站。沿用 [01 的目录与管理证据](01-weknora-bindings.md#验收记录)，目录未改写绑定。
- **C01**　`test_trial_uses_only_the_callers_grant` 核对两人的 HTTP 实收请求和配置原文，整库 ID 和文件 ID 分开传递。混合来源用例只保留同库内可核验的片段，将异常库标为 `unavailable`。文件请求遇拒绝没有扩大范围。
- **C02**　`test_missing_or_unverifiable_grants_do_not_send_or_disclose_bindings` 核对无回调、空集、拒绝、非法授权和异常均不出站。无权和核验异常分别返回 `denied`、`access_unavailable`，隐藏库名。双库用例在最后一次检索后缩权和超时，先前命中的片段也未返回。
- **D01**　`test_search_errors_never_widen_scope_or_disable_a_binding` 区分正常空结果、超时和服务故障，包括认证、协议和重排异常。位置与截短用例检查数量、单段和总长，保留上游顺序、文档名或文件名、文档及片段 ID 和首个可用定位。按 [v0.9.1 检索结果](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/types/search.go)及[定位定义](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/types/source_locator.go)提取 `source_locators`，不透传摘录、原始元数据或哈希。该协议没有独立文档版本字段，版本留空。
- **A04**　`test_only_explicit_deletion_of_the_bound_id_stops_future_searches` 检查仅匹配库停止派发，其他库仍命中，连接检测显示失效。目录缺项、错误 ID、404、拒绝和超时没有停用绑定。普通对话故障隔离复用 [01 的连接故障用例](01-weknora-bindings.md#验收记录)。

**部署边界**　明确删除使用模拟的部署扩展信号。仅 HTTP 410、`success=false`、`error.code=KNOWLEDGE_BASE_DELETED` 和 `error.knowledge_base_id` 等于所查库 ID 同时满足才标记本进程失效。该信号未经实际部署验证，v0.9.1 未承诺提供。没有可信信号时由部署方确认后配置 `enabled=false` 并重启。

**交接 03**　`WeKnora.search(name, query, scope)` 接受已核准范围，返回 `LibraryResult(status, chunks, truncated)`。每项包含完整 `text` 和只读 `source`，用 `source.public()` 取得白名单字典。运行层据完整文本判断冲突后独立限制长度，按状态判断必查是否成功。复核可用 `runtime.access.covers_knowledge(current, used)`。共享的部署和 HTTP 测试辅助位于 `tests/support/knowledge.py`。
