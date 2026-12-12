# 06 复审缺陷与权限收窄

Status: done

依据[设计](../design.md)的受理、终态、工具配对、共享删除及部署角色约定。集成代码为 9361e49、3b591d1。

- [x] 真实事务提交后注入连接断开，HTTP 创建和重试返回 503，确认落库的运行转为 interrupted。模型调用次数未增加，同会话可继续发送。独立 PG 15.20 复测提交确认丢失与续问受理。
- [x] 在终态写入注入 asyncpg 的 53300，恢复后仅一个终态事件，模型仅调用一次。
- [x] 两条回复共用 call_1 时，无回复标识的片段独立显示。Chromium 验证实时、重连和刷新后的三份输出。
- [x] 双账号空库与旧授权升级实测通过。运行账号无 agents、credentials 的删除权限，未启用的 SDK 表无读写权限。正式部署示例均使用 ssl=require，驱动默认值仍为 prefer。
- [x] SDK 2.0.12 自带删除会一次清空该会话消息。应用先按会话和消息主键分批清理超额部分，交给 SDK 的余量最多 1,000 条。PG 的 2,500 条测试消息预清理两批，分别为 1,000、500 条，实测剩余 1,000 条。SQLite 回归同时验证另一会话同号消息保留。

在 backend/ 运行 `uv run --locked python -m unittest discover -s tests`，启用 PG 后 109 项全部通过。`uv run --locked python tests/check_restart.py --postgres` 四个窗口通过。frontend/ 的 `npm run test:contract` 13 项通过，`npm run test:e2e` 在 SQLite、双账号 PG 上各 7 项通过，均完成生产构建。SQLite 清理任务告警本次未复现。真实模型与 Compose 沿用工单 05 的历史记录。
