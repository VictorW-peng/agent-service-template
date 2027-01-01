# SDD开发流程

SDD 指规格驱动开发（Spec-Driven Development）。本模板结合 Matt Pocock 的 skills 套件、自定义 skills 和项目规则，用规格记录预期行为，用工单跟踪实现与验收。需求明确且用户直接要求实现的小改动，可以直接开发和验证。

## 两个对话如何协作

| 阶段 | 对话 | 操作与交付 |
| --- | --- | --- |
| 澄清与规格 | 设计 | `/grill-with-docs` 汇总行为、架构约束和范围后停下。用户调用 `/to-spec`，逐项核对结论并评审 `.scratch/<feature>/spec.md`。 |
| 设计与拆单 | 设计 | 复杂特性用 `/to-design <feature>`。完成必要的设计评审和 HTML 原型确认后，用 `/to-tickets` 拆单。检查每项关键约束都有设计依据、工单和验证方式。 |
| 实施与自审 | 实施 | 规格通过评审且用户明确要求开始后，按工单开发或调用 `/implement-spec <feature>`。用 `code-review` 自审，在工单记录验证版本、命令、结果与跳过原因。 |
| 评审与修复 | 设计 ↔ 实施 | 设计方用 `/sdd-review <feature>` 或直接要求审核该特性。实施方按 [`review.md` 的问题编号](agents/issue-tracker.md#本项目约定)修复并记录对应回归结果，设计方复验。历史验收缺口单列，注明待补场景和阶段。 |
| 合并与收尾 | 设计 | 正式评审通过后，在当前特性分支按[验证范围](contributing.md#验证范围)完成合入前验证，运行 `/doc-sync <feature>` 同步[现行文档](current/README.md)与原型、关闭规格并一并归档 `review.md`，再按[模板协作说明](contributing.md)通过同一个 PR 合入目标分支。多人并行修改共享文档时，也可在合入后另提纯文档收尾 PR。 |

`ready-for-agent` 只表示规格就绪。验收未执行或失败时保持未勾选并说明原因，全部通过或由用户明确取消后才把工单设为 `Status: done`。验收待完成时可补交证据，请设计方更新评审结论。

## 验证入口

工单实施、合并、评审复验和临时集成 PR 按[分级验证规则](contributing.md#验证范围)选[关联用例](../README.md#日常验证)。下面的命令按需选用。纯文档收尾只检查内容和引用。

评审时分别记录代码问题、当前验收项缺口和提 PR 前待办。修复只复验受影响的行为，沿用仍有效的专项证据。仅核对证据时无需重跑测试。尚未进入提 PR 阶段时，不因缺少最新全量记录要求每轮修复重跑。

仅在向 `main` 创建非纯文档 PR 前，PR 作者须确认拟提交代码版本已在本地通过[完整离线测试](../README.md#完整离线测试)。后续仅做文档同步、规格关闭与评审记录归档时，可复用覆盖该代码版本的结果。多个工单一起交付时由集成负责人验证组合版本。

| 验证内容 | 运行目录 | 命令 |
| --- | --- | --- |
| 后端快速单元组 | `backend/` | `uv run --locked pytest -q tests/framework/fast` |
| 后端集成测试示例 | `backend/` | `uv run --locked pytest -q tests/framework/test_tool_boundary.py` |
| 持久化与恢复，默认 SQLite | `backend/` | `uv run --locked python tests/check_restart.py` |
| 服务脚本与挂载升级 | `backend/` | `uv run --locked pytest -q scripts/tests` |
| 模板仓发版 | `backend/` | `uv run --locked pytest -q ../scripts/tests` |
| 前端类型检查与构建 | `test-host/` | `npm run build` |
| 前端契约测试 | `test-host/` | `npm run test:contract` |
| 浏览器交互回归 | `test-host/` | `npm run test:e2e` |

前端依赖、测试库、真实模型、镜像和 Compose 的准备与验证见[专项验收](../README.md#专项验收)。规格和工单要求的专项逐项验收，完整开发约定见[模板 AGENTS.md](../AGENTS.md)。
