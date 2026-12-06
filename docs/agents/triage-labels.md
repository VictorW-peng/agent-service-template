# 工单分类状态

每张实施工单在开头的 `Status:` 行使用以下状态之一。

| 状态 | 含义 |
| --- | --- |
| `needs-triage` | 等待维护者判断如何处理 |
| `needs-info` | 需要报告人补充信息 |
| `ready-for-agent` | 需求明确，可交给 Agent 独立实现 |
| `ready-for-human` | 需要人工实现 |
| `wontfix` | 已决定不处理 |
