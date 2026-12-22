# 本地 Markdown 工单

从本项目根目录定位文件。每个需求使用一个 `.scratch/<feature-slug>/` 目录。

| 内容 | 相对路径或约定 |
| --- | --- |
| 需求规格 | `spec.md` |
| 实施工单 | `issues/01-<slug>.md` 起，每张工单一个文件，按两位数递增编号 |
| 分类状态 | 在工单开头写 `Status: needs-triage` 等[约定状态](triage-labels.md) |
| 讨论记录 | 讨论结论的归档位置见[本项目约定](#本项目约定) |

技能要求发布需求或工单时，在对应目录创建文件。读取工单时，按用户给出的路径或需求内编号查找。

使用 wayfinder 时，在需求目录的 `map.md` 维护待探索问题和已定决策，子工单以 `Type:` 记录类型，以 `Blocked by:` 记录依赖编号。按编号领取依赖已解决的待办，在探索工单中用 `Status: claimed` 标记领取，用 `Status: resolved` 标记完成，将答案写入 `## Answer` 并从地图链接回该工单。

## 本项目约定

- 将讨论结论写回 `spec.md` 或工单正文，已确认的设计调整同步到 `design.md` 对应章节。
- 正式评审用 `.scratch/<feature>/review.md`。设计方登记待修复问题。实施方按编号补充修复版本与验证结果，标为“待复验”。设计方复验后标为“已通过”或“重新打开”。
- 评审流转期间，两个对话轮流更新同一份 `review.md` 且不自动提交。特性收尾执行 `/doc-sync <feature>` 时，将本特性的 `review.md`（保留原文）与已关闭的 `spec.md` 一并提交归档。工作区不同时先核对记录路径和实现版本，缺失时提示同步。
- wayfinder 的研究分支和 `/prototype` 的原型分支仅在本地使用。
- 实施工单在分类阶段使用[工单分类状态](triage-labels.md)，满足[开发工作流](../../AGENTS.md#开发工作流)的验收条件后，在工单顶部写 `Status: done`。wayfinder 探索工单沿用上文的 `claimed` 和 `resolved`。
- `spec.md` 顶部的 `Status:` 记录整个特性的状态。完成验收、通过正式评审并执行 `/doc-sync <feature>` 后设为 `Status: done`，随特性 PR 一并合入归档。
