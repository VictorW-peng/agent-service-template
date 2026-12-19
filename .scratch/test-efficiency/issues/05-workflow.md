# 05 · 开发与 PR 指引

Status: done

**交付行为**　按实测策略统一项目开发、协作和 PR 指引，给出本地命令与可复用的验证记录示例。

**Blocked by**　04 并行隔离与性能验收

**实施归属**　impl-05。共享接口与其他工单的职责见[设计 §1、§4–7](../design.md)及[分工](../design.md#8-工单分工)。

## 验收

- [x] A05 日常修复与评审复验只选关联用例。
- [x] A05 临时集成 PR 验证子任务，无逐单全量要求。
- [x] A05 向 `main` 创建非纯文档 PR 前由提交方确认本地全量通过。集成负责人验证组合版本，可复用覆盖拟提交版本的结果。
- [x] A05 纯文档 PR 含规格收尾，只查内容和引用。
- [x] A05 文档混有源码、测试、依赖或运行配置时按非纯文档处理，依据目标分支确定范围。
- [x] A02 选例、全量与单进程复现入口可用。
- [x] A04 专项独立启用，PR 示例区分已执行、条件跳过及未执行。

## 验证记录

2026-12-19，验证 `376d173`，基线 `e5cf8cd`。

- **A05**　按[规格](../spec.md#何时执行全量)逐行对照 `AGENTS.md`、README、业务开发、协作和 SDD 指引，五种场景均与[验证范围](../../../docs/contributing.md#验证范围)一致。PowerShell 核对五份文档变更行的 23 个本地链接及锚点均可达。`git diff --check e5cf8cd` 通过。
- **A02**　对照[实测记录](../evidence.md)，README 中的单例、快速组、模块、跨模块、收集、四进程全量和单进程命令均匹配。在 `backend/` 只读复用锁定环境的 `python -B -m pytest -p no:cacheprovider`，追加 `-q tests/framework/fast -k dependency_matrix`，1 项及 20 个子测试通过、16 项未选中。追加 `-q -n 0 ../scripts/tests/test_package_sources.py::PackageSources::test_reject_invalid_source_before_running_installer`，1 项及 3 个子测试通过。两次均无跳过。
- **A04**　对照两处 `conftest.py`、存储与镜像用例、`check_restart.py` 和 `frontend/package.json`，确认 pytest 隔离专项开关，unittest 专项、八个重启窗口和前端入口与实现一致。[PR 示例](../../../docs/contributing.md#pr-验证记录示例)与 `1db94d0` 实测相符，列明 441 项通过、7 项跳过及未执行原因。

本单仅改文档，未重跑离线全量、前端、重启、真实服务、镜像或 Compose。
