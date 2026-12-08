# SDD开发流程

SDD 指规格驱动开发（Spec-Driven Development）。本模板结合 Matt Pocock 的 skills 套件、自定义 skills 和项目规则，用规格记录预期行为，用工单跟踪实现与验收。需求明确且用户直接要求实现的小改动，可以直接开发和验证。

1. **澄清需求。** 用 `/grill-with-docs` 确认目标、边界和验收条件。讨论结束时汇总结论，等用户主动发起 `/to-spec`。
2. **确认规格。** `/to-spec` 将规格写入 `.scratch/<feature>/spec.md`，交给用户评审。`ready-for-agent` 表示规格已就绪。规格通过评审且用户明确要求开始后，才写实现代码。
3. **设计与分工。** 复杂特性用 `/to-design <feature>` 生成同目录的 `design.md`。需要拆分任务时，用 `/to-tickets` 生成本地工单，写清负责人、依赖和共享接口。需要设计评审时先评审再拆单；涉及 UI 行为时先用可打开的 HTML 原型确认。[本地工单格式](agents/issue-tracker.md)
4. **实现与验收。** 按工单开发，逐项记录验收方法和结果。失败或未执行的项保持未勾选并注明原因。验收项全部通过或由用户明确取消后，将工单设为 `Status: done`，按[项目协同流程](../../docs/contributing.md)提交并合并 PR。
5. **合并后收尾。** 验证合入结果，再运行 `/doc-sync <feature>` 更新受影响的模块文档，核对已有 UI 原型与实际页面。完成后将规格设为 `Status: done`，收尾改动也通过 PR 合入。[现行文档索引](current/README.md)

按改动范围选择验证命令，以下目录均相对于模板根目录。

| 验证内容 | 运行目录 | 命令 |
| --- | --- | --- |
| 后端单元测试 | `backend/` | `uv run --locked python -m unittest discover -s tests` |
| 前端类型检查与构建 | `frontend/` | `npm run build` |
| 浏览器交互回归 | `frontend/` | `npm run test:e2e` |

前端验证前先安装依赖。真实模型联调和 Compose 部署的验收步骤见[模板 README](../README.md)，完整开发约定见[模板 AGENTS.md](../AGENTS.md)。
