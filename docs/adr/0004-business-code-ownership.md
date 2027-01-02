# 业务团队独立维护应用代码和业务数据迁移

> **状态　部分修订**　[0021](0021-split-delivery-and-subtree-mounting.md)、[0031](0031-project-startup.md) 界定轻量托管例外，[0032](0032-project-environment.md) 允许获授权后建域。见[升级指南](../business-agent.md#代码归属与升级保护)。

沿用 [ADR 0001](0001-independent-template-releases.md) 的独立仓库和模板基线。应用初始化后，前后端业务目录由业务团队维护，默认受升级保护。`startup.json` 的 `upgrade.light_managed` 逐项列出 19 个 `app/business/light/**` 受管文件。`light/ledger.py`、`light_extensions.py`、业务测试与渲染器仍由业务维护。模板维护者在扩展接口变化时提供迁移说明，由业务团队决定如何适配并验证。

模板自带的通用聊天助手与派生应用使用相同的业务入口。初始化时业务团队获得一份可直接定制的最小业务应用。其他业务 Agent 中有复用价值的示例放在 `examples/`，由业务团队按需选用。

会话、运行和会话事件属于模板。派生应用自行定义领域数据并独立维护迁移，避免双方从同一条迁移链的末尾各自追加修订，升级时产生多个迁移头。

需要保存领域数据时，在同一 PostgreSQL 数据库中增加独立的业务 schema，按业务域命名。业务迁移沿用模板的数据库连接、迁移锁、启动迁移和权限校验机制。管理员可预建获准空域并授权，也可授予应用登录建域权限，由受控迁移创建。普通助手使用 `agentscope` 和 `agent_app`，轻量应用另需 `light_app`。
