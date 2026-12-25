# 05: 设备集成示例 `/mcp` 暴露示范与发版交付纯净性收口

Status: done

Blocked by: 03: 入站写确认防重放、自动回执注册、同仓双实例自环回归与清理旧脚本, 04: 共享 Nacos SDK 加固、同仓统一暴露注册降级与契约快照脚本

## What to build

在根级四数据源设备巡检参考示例中完整演示“写一次进程内工具、按需开启内置 `/mcp` 服务间共享”的端到端范式，并完成特性二合入前的交付物纯净性、默认助手兼容与仓库清理总检：

1. **参考示例增量开启内置 `/mcp` 暴露**：在根级 `examples/equipment-integration/` 中补充 `mcp_receipt_provider`（直接复用同一设备 HTTP 适配器，按 `(application_id, subject_kind, subject_id, operation_id)` 隔离回执查询）并在示范 `BusinessApp` 中声明 `exposed_mcp_tools`（复用既有 `get_equipment_status`、`list_equipment_alarms` 与 `acknowledge_equipment_alarm` 三个 `@direct_tool` 函数，入站 `/mcp` 调用优先读取 `current_mcp_access_context()` 的授权厂区范围，进程内直连保持原行为不变）。
2. **示例离线闭环与交付一致性总检**：扩展 `examples/equipment-integration/verify.py`，在不依赖外部进程或兄弟仓库的前提下额外覆盖开启内置 `/mcp` 后的双用户厂区隔离查询、写确认与回执查询闭环；复核单后端容器镜像构建、Linux 源码部署包、模板挂载与子树升级测试，确保零新增第三方依赖、默认最小助手行为不变、发布产物不包含 `examples/` 与开发期 `scripts/mcp_contract_snapshot.py`，且仓库内已彻底清除旧 `scripts/joint_mcp/` 与失效引用。

## 规格与设计依据

- **规格依据**：[用户故事 10、21、24](../spec.md#user-stories) · [实现决策 8 参考示例扩展与清理](../spec.md#implementation-decisions) · [验收清单 EM08（清理复核）、EM09](../spec.md#验收清单)
- **设计依据**：[§3.2 示例与脚本改动落点](../design.md#32-既有框架数据库脚本与示例改动落点) · [§3 验收覆盖矩阵](../design.md#3-验收覆盖矩阵em01em09--用户故事-124)

### 交付边界说明

- 参考示例继续留在仓库根级 `examples/equipment-integration/`，不注册到默认 `backend/app/business/agent.py`，不被 `backend/app/` 或 `backend/tests/` 导入，不进入业务挂载与发版产物。
- 保持单后端镜像、单 `uv.lock`、单进程启停脚本不变，不新增任何第三方包依赖。

## 验收

本单承接 `EM09` 并完成全特性交付纯净性复核。

- [x] **参考示例同源 `/mcp` 暴露与回执闭环（EM09）**：`examples/equipment-integration/` 使用同一组 `@direct_tool` 函数同时支持进程内直连与内置 `/mcp` 暴露；运行 `examples/equipment-integration/verify.py` 离线全部通过，新增覆盖 `/mcp` 双用户厂区权限隔离、确认写告警、防重放与 `get_operation_receipt` 回执查询，且原有进程内 7 项校验保持全部通过。
  - 验证：`python -E -X utf8 examples/equipment-integration/verify.py`（`ALL 8 EQUIPMENT INTEGRATION VERIFICATION CHECKS PASSED`；原有 7 项进程内校验与导入边界校验全通过，新增 Check 8 验证真实 MCP 2.3.0 Streamable HTTP 暴露 4 个工具、`@direct_tool(resource=...)` 参数剥离、`alice`/`bob` 双用户厂区隔离（`ACCESS_DENIED`）、确认写告警与 `jti` 防重放（`CONFIRMATION_INVALID`）、`get_operation_receipt` 按 `(application_id, subject_kind, subject_id, operation_id)` 隔离查询以及入站 `log_tool_audit` / `t_mcp_confirmation_jti` 持久化）；另执行 `backend/scripts/mcp_contract_snapshot.py --app application:application` 写入并核对 4 工具快照通过。
- [x] **默认助手纯净与零新增依赖（EM09）**：核对默认 `backend/app/business/agent.py` 未注册示例工具且默认关闭 `/mcp`；`pyproject.toml` 与 `uv.lock` 零新增第三方包且 `uv lock --check --offline` 通过；`test_imports` 确认无任何 `app/` 或 `tests/` 对 `examples/` 的导入。
  - 验证：`uv lock --check --offline`（Resolved 144 packages in 1ms，`git diff main..HEAD -- backend/pyproject.toml backend/uv.lock` 为空）；`pytest -q tests/framework/fast/test_imports.py`（全通过，扩展 `test_default_business_application_registers_no_example_assets` 显式断言 `exposed_mcp_tools == ()`、`mcp_receipt_provider is None`、`mcp_delegation_verifier is None` 且 `.env.example` 保持 `AGENT_MCP_SERVICE_ENABLED=false`）。
- [x] **镜像、源码包与模板挂载纯净性（EM09）**：运行模板生命周期与发布测试（`test_lifecycle`、`test_release` 等），确认新框架模块与迁移完整纳入运行时交付物，同时 `examples/equipment-integration/` 与 `scripts/mcp_contract_snapshot.py` 均不进入业务挂载与运行时镜像/源码包。
  - 验证：`pytest -q tests/framework/fast/test_imports.py scripts/tests/test_release.py scripts/tests/test_lifecycle.py ../scripts/tests/test_release_template.py`（54 passed, 1 skipped [requires Docker], 103 subtests passed）与 `pytest -q scripts/tests/test_container.py`（3 passed）；新增 `test_release_includes_mcp_service_and_migration_and_excludes_snapshot_and_example` 验证 `app/framework/mcp_service/*.py` 与 `0010_embedded_mcp_service.py` 完整纳入 Linux 源码包与 Docker 构建上下文，同时 `scripts/mcp_contract_snapshot.py` 与 `examples/equipment-integration/` 均被排除；新增 `test_init_and_upgrade_include_mcp_service_and_migration_and_exclude_example` 验证模板挂载与升级纳入新框架模块与迁移且不引入 `examples/equipment-integration/`（注：`scripts/mcp_contract_snapshot.py` 作为开发/CI 脚本保留在模板 `backend/scripts/` 中供业务仓发版前比对契约，不进入任何运行时镜像或源码发布包）。
- [x] **旧跨仓资产彻底清理复核（EM08）**：确认 `scripts/joint_mcp/` 目录不存在且全仓代码/测试中无指向 `scripts/joint_mcp` 或兄弟仓虚拟环境的残留引用。
  - 验证：`Test-Path scripts/joint_mcp` 返回 `False`；`git grep -n "joint_mcp" -- . ':!.scratch'` 仅余历史架构决策记录 `docs/adr/0030-embedded-mcp-service.md:30`，全仓代码与测试零残留引用。
