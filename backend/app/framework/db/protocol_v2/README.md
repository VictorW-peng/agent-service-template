# 单账号 PostgreSQL 14+ 变更审阅

适用于空的 UTF8 专库以及已登记的 v2 工程。先核准 [目标样例](agent-target.example.json)，首次省略 database_id。项目、环境、域、实际库、实例和路由必须一致。已有后端时复用其登录与登记。双方预建应用域时参考[对端预留样例](agent-reserved.example.json)。不得把其中的构造值当作部署批准。

1. Infra 提供每应用每环境一个登录、CONNECT、缺域时的库 CREATE 以及目标域 USAGE 和 CREATE。仅预建应用域可归本登录、当前库所有者或 pg_database_owner，元数据、受管对象及工具历史归本登录。禁止实例管理权限和无关授权。常驻登录有改表能力，validate 约束服务行为，无法隔离同库其他域。
2. 停止写入，备份整个库及绑定并验证还原。核对 [元数据 SQL](project-meta.sql)、[结构](structure.json) 和[域修订 SQL](review.sql)。核对迁移目标版本，框架为 [`0011_native_thinking`](../alembic/versions/0011_native_thinking.py)，轻量为 `light_0004`，SDK 以锁定依赖及审阅清单为准。独立业务修订另审，依赖变更也要新增修订。
3. SQL 只供审阅，不含完整登记及工具历史操作。用同版本服务执行 db-inspect 和明确的 db-migrate。整库锁 (1095782476, 1) 先于内部锁，最长等待 15 秒。DDL 可能排他锁表。未绑定先保证目标目录能原子写回。重启已绑定的 auto 实例仍检查并执行增量。测试与生产默认 validate。`disabled` 由外部维护结构，启动跳过内置修订检查，仍校验目标绑定、归属与权限。此模式禁止 `db-migrate`，显式 `db-validate` 仍检查内置修订。
4. 首次轻量部署依次执行 `db-migrate` → `admin-init` → `db-validate` → 启服。普通应用跳过 `admin-init`。首管初始化在库锁后取事务锁 (1095782476, 2)。校验登记、对象、工具版本和权限时须检查状态，缺首管时 `db-validate` 返回 `status=pending`、`next=admin-init`，退出码仍为 0。完成初始化并复验通过后再启服，核验登录、历史和业务。写回中断时按原批准重新 prepare。失败保持流量隔离，核查失败阶段、锁和实际目录，按已审恢复方案还原至独立重新核准的目标。禁止补版本、改权限、自动降级或接管旧库。
