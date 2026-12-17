# 集成分支开发自审

对照 `main` 的 `e3527ac` 与候选 `0d13624`，执行 `git diff main...HEAD`、`git log main..HEAD --oneline`。两路独立检查均只读。此记录用于开发自审，正式设计复验另按项目流程进行。

## Standards

1. `runtime/runs.py` 中仅判断超时回调是否已执行，可能漏掉事件循环被阻塞后才返回的归档步骤。取消后改抛业务异常也会绕过超时分类。对照 README 的时限表和业务开发指南中必要步骤的约束。
2. `hooks/useSession.ts` 重连时保留旧视图，若快照读取持续失败，用户仍可复制失效的预览。对照 README 订阅与恢复的要求。
3. `db/store.py` 两处提取运行关联并映射为公开编号，建议复用批量查询。
4. `runtime/events.py` 直接操作写任务、末段和订阅进度，建议让各自的对象管理生命周期。

前两项是行为问题，后两项是可维护性建议。影响最大的是到期的运行仍可能推进追问起点。

## Spec

1. 规格的分阶段超时要求到期后结束执行。等待 `after_saved` 期间直接取消子任务，钩子若捕获取消，仍可能通过 `Attempt.check_active` 发起新的业务调用。超时也可能被改报为业务失败。
2. 规格验收 10 和设计的数据库一致性检查要求在 PostgreSQL 对照提交后断连、重复提交、删除和分页读取的交错。首次自审时只有 SQLite 完整覆盖这些时序。
3. 工单 07 要求正常与慢写条件都覆盖密集输出。原来 1 ms 间隔只跑一次单窗口，重复矩阵只有 20 ms 间隔。

共 3 项，影响最大的是超时后仍可发起业务操作。未发现超出本次范围的功能。

## 修复与验证

| 问题 | 修复 | 验证 |
| --- | --- | --- |
| Standards 1、Spec 1 | `edd145d` 在正常和异常返回时核对单调时钟，优先处理关闭与已受理的停止。取消归档前撤销运行访问权，结束后回收任务。 | `test_runtime.py` 7 项、`test_archive.py` 12 项通过。同步阻塞、吞掉取消或改抛业务异常均不能推进成功起点，取消处理程序不能再发起业务调用。 |
| Standards 2 | `cfe32ce` 在失联、重置和终态校准请求失败时撤下未确认的末段，保护已校准的终稿。 | `npm run test:contract` 21 项通过，含快照持续失败时不保留旧预览。 |
| Standards 3、4、Spec 2 | `4b3206e` 复用运行关联查询，把任务和订阅进度操作移回所属对象。增加跨连接丢回执、同一来源重交和翻页中删除测试。 | `test_*stream.py` 20 项、`test_store.py` 18 项、专用 PostgreSQL 上 `test_store_postgres.py` 4 项通过。 |
| Spec 3 | `d0822d4` 将 1 ms 间隔纳入完整对照。 | 基线 32 项通过，最终对照见[联合验收记录](README.md)。 |

以上后端定向命令为 `uv run --locked python -m unittest discover -s tests -p <文件模式>`，PostgreSQL 用例设置 `STORE_TEST_POSTGRESQL_URL`。另复现初测的宿主滚动问题。延迟挂载时初始滚动值为 0，结束时为 459。`d0822d4` 在宿主入口可见后才记录初始位置，保留末尾位置断言。延迟挂载对照 3/3，设置 `BROWSER_TEST_POSTGRESQL_URL` 后执行 `npx playwright test embedded.spec.ts reading.spec.ts -g "streams, stops|shows the first text"` 6/6。
